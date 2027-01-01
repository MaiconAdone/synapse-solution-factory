"""Association rules (config/ml_policy.json#unsupervised.association)."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
import sys
from itertools import combinations
from pathlib import Path

import pytest

from scripts.synapse_lib.data_layers.store import DatasetStore
from scripts.synapse_lib.ml_workflow import MlError, MlProject
from scripts.synapse_lib.ml_workflow.association import associate, frequent_itemsets, measure, mine, rule_id
from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError

ROOT = Path(__file__).resolve().parents[1]
HEADER = ["pedido_id", "produto", "quantidade"]
OTHERS = ["arroz", "feijao", "leite", "sabao", "suco", "queijo"]


def basket_rows(size: int = 800, seed: int = 4, linked: bool = True) -> list[list]:
    """cafe brings filtro in ~80% of the orders (linked) or at random."""
    rng = random.Random(seed)
    rows = []
    for order in range(size):
        items = {item for item in OTHERS if rng.random() < 0.3} or {"leite"}
        coffee = rng.random() < 0.3
        if coffee:
            items.add("cafe")
        if rng.random() < ((0.8 if coffee else 0.05) if linked else 0.3):
            items.add("filtro")
        rows += [[f"P{order}", item, rng.randint(1, 3)] for item in sorted(items)]
    return rows


def project(tmp_path: Path, rows: list[list], header: list[str] | None = None) -> Path:
    work = tmp_path / "proj"
    shutil.copytree(ROOT / "config", work / "config", ignore=shutil.ignore_patterns("data_sources.json", "data_targets.json", "data_models"))
    DatasetStore(work).write_rows("curated", "itens_pedido", header or HEADER, rows)
    return work


def approve(ml: MlProject, record: dict, **rules: str) -> dict:
    spec = ml.spec()
    spec["approved_rules"] = rules or {next(r["id"] for r in record["rules"] if (r["antecedent"], r["consequent"]) == (["cafe"], "filtro")): "oferecer filtro no carrinho"}
    ml.spec_path.write_text(json.dumps(spec), encoding="utf-8")
    return ml.confirm("Dono")


def test_apriori_matches_brute_force():
    rng = random.Random(1)
    baskets = {str(i): {x for x in "abcdef" if rng.random() < 0.5} for i in range(60)}
    expected = {}
    for size in range(1, 5):
        for key in combinations("abcdef", size):
            count = sum(set(key) <= items for items in baskets.values())
            if count >= 5:
                expected[key] = count
    assert frequent_itemsets(baskets, 5, 4, 1000) == expected
    with pytest.raises(UnsupervisedError, match="frequent itemsets"):
        frequent_itemsets(baskets, 5, 4, 10)


def test_metrics_and_redundant_rules():
    baskets = {str(i): items for i, items in enumerate([{"a", "b"}] * 30 + [{"a", "b", "c"}] * 30 + [{"d"}] * 40)}
    assert measure(baskets, ["a"], "b") == {"support": 0.6, "confidence": 1.0, "lift": 1.6667, "transactions": 60}
    assert measure(baskets, ["z"], "b")["confidence"] == 0.0
    config = json.loads((ROOT / "config/ml_policy.json").read_text(encoding="utf-8-sig"))["unsupervised"]["association"]
    rules = {(tuple(r["antecedent"]), r["consequent"]) for r in mine(baskets, config)}
    assert (("a",), "b") in rules and (("a", "c"), "b") not in rules  # c adds nothing to a -> b
    assert rule_id(["x", "y"], "z") == rule_id(["y", "x"], "z") != rule_id(["x", "z"], "y")


def test_flow_from_init_to_analytics_and_monitor(tmp_path):
    work = project(tmp_path, basket_rows())
    ml = MlProject(work)
    draft = ml.init("itens_pedido", "", task="associacao")
    assert (draft["transaction_column"], draft["item_column"]) == ("pedido_id", "produto")
    record = ml.train()
    assert record["passed"], record["reasons"]
    assert record["chosen"]["metrics"]["rules"] > record["baseline"]["metrics"]["rules"]
    assert record["rules"][0]["holdout"]["lift"] >= 1.2 and record["split"]["test"] > 0
    with pytest.raises(MlError, match="approved_rules"):
        ml.confirm("Dono")
    with pytest.raises(MlError, match="not in the current evaluation"):
        approve(ml, record, r_00000000="x")
    with pytest.raises(MlError, match="action"):
        approve(ml, record, **{record["rules"][0]["id"]: " "})
    approve(ml, record)
    approved = ml.approval()["owner_decisions"]["approved_rules"]
    spec = ml.spec()  # editing the choice after the approval must not change what is exported
    spec["approved_rules"] = {r["id"]: "nao aprovado" for r in record["rules"]}
    ml.spec_path.write_text(json.dumps(spec), encoding="utf-8")
    exported = ml.export()
    header, rows, manifest = DatasetStore(work).read("curated", exported["dataset"])
    assert exported["dataset"] == "itens_pedido_rules" and len(rows) == len(approved) == 1
    assert dict(zip(header, rows[0], strict=True))["rule"] == "cafe -> filtro"
    assert manifest["parents"][0]["dataset"] == "itens_pedido"
    card = ml.card().read_text(encoding="utf-8")
    assert "cafe -> filtro" in card and "oferecer filtro" in card and "nao aprovado" not in card

    from scripts.synapse_lib.analytics import AnalyticsProject

    assert exported["analytics"]["added_kpis"] == ["itens_pedido_rules_regras", "itens_pedido_rules_maior_lift"]
    analytics = AnalyticsProject(work)
    result = analytics.run()
    assert analytics.validate_specs() == [] and result["design_issues"] == [] and all(k["reconciled"] for k in result["all_kpis"])

    assert "drift" not in ml.monitor()
    store = DatasetStore(work)
    store.write_rows("curated", "lote_igual", HEADER, basket_rows(seed=9))
    store.write_rows("curated", "lote_mudou", HEADER, basket_rows(seed=9, linked=False))
    assert ml.monitor("lote_igual")["drift"] is False
    changed = ml.monitor("lote_mudou")
    assert changed["drift"] and changed["broken_rules"][0]["rule"] == "cafe -> filtro"


def test_random_baskets_rarely_produce_rules():
    config = json.loads((ROOT / "config/ml_policy.json").read_text(encoding="utf-8-sig"))["unsupervised"]["association"]
    passed = sum(not associate([(t, i) for t, i, _ in basket_rows(800, seed, linked=False)], config, 42, 0.25)["reasons"] for seed in range(20))
    assert passed <= 2  # without the significance test, 8 of 12 samples passed


def test_random_baskets_fail_the_gate(tmp_path):
    ml = MlProject(project(tmp_path, basket_rows(linked=False)))
    ml.init("itens_pedido", "", task="association")
    assert not ml.train()["passed"]


def test_sensitive_items_stay_out_of_the_rules(tmp_path):
    rows = basket_rows()
    rows += [[order, item, 1] for order in [f"P{i}" for i in range(0, 800, 4)] for item in ("teste de gravidez", "acido folico", "embalagem")]
    ml = MlProject(project(tmp_path, rows))
    assert ml.init("itens_pedido", "", task="association")["excluded_items"] == ["teste de gravidez"]  # "embalagem" is not "age"
    assert "gravidez" not in json.dumps(ml.train())


def test_columns_are_asked_when_ambiguous_and_small_data_is_refused(tmp_path):
    rows = [[f"P{i // 2}", f"V{i // 4}", "a" if i % 2 else "b"] for i in range(100)]
    ml = MlProject(project(tmp_path, rows, ["pedido_id", "venda_id", "produto"]))
    with pytest.raises(UnsupervisedError, match="--transaction"):
        ml.init("itens_pedido", "", task="association")
    with pytest.raises(UnsupervisedError, match="different columns"):
        ml.init("itens_pedido", "", task="association", transaction="produto", item="produto")
    with pytest.raises(MlError, match="no target"):
        ml.init("itens_pedido", "produto", task="association")
    ml.init("itens_pedido", "", task="association", transaction="pedido_id")
    with pytest.raises(UnsupervisedError, match="transactions"):
        ml.train()


def test_brief_leads_the_crew_to_association(tmp_path):
    from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer
    from scripts.synapse_lib.crews import ml as crew_ml
    from scripts.synapse_lib.crews.coordinator import Coordinator
    from scripts.synapse_lib.crews.policy import load_policy

    brief = "descobrir produtos comprados juntos para venda cruzada"
    adr = BusinessSolutionAnalyzer(ROOT).analyze(project_goal=brief, business_problem=brief, requested_universe="ml")
    assert adr["ml_task"]["task"] == "association" and "choose_useful_rules_after_train" in adr["ml_task"]["pending_user_decisions"]
    work = project(tmp_path, basket_rows())
    (work / "config/business_solution_analysis.json").write_text(json.dumps({"ml_task": adr["ml_task"]}), encoding="utf-8")
    plan = Coordinator(ROOT, load_policy(ROOT), use_llm=False).plan("ml", work, {})
    framer = next(s for s in plan["steps"] if s["specialist"] == "ml-problem-framer")
    assert framer["status"] == "ready" and framer["command"].endswith("--dataset itens_pedido --task association")
    ml = MlProject(work)
    ml.init("itens_pedido", "", task="association")
    record = ml.train()
    ws = crew_ml.Workspace(work, {})
    texts = {kind: json.dumps(crew_ml.analyse(kind, ws), ensure_ascii=False) for kind in crew_ml.ANALYSES}
    assert "pedido_id" in texts["framing"] and "excluded_items" in texts["features"] and "maior lift" in texts["training"]
    assert "approved_rules" in texts["approval"]
    approve(ml, record)
    ml.card()
    ml.monitor()
    assert not ws.evidence("delivered")
    ml.export()  # the crew publishes the approved rules
    assert "monitor --dataset" in crew_ml.analyse("review", ws)["decisions"][2]


def test_cli_detects_columns(tmp_path):
    work = project(tmp_path, basket_rows())
    shutil.copytree(ROOT / "scripts", work / "scripts", ignore=shutil.ignore_patterns("__pycache__", "crews"))
    result = subprocess.run([sys.executable, "scripts/synapse_ml.py", "init", "--dataset", "itens_pedido", "--task", "association"],
                            cwd=work, capture_output=True, text=True, check=False)
    assert result.returncode == 0 and '"item_column": "produto"' in result.stdout, result.stdout + result.stderr
