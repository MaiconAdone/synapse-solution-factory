"""Unsupervised ML: clustering and anomaly detection (config/ml_policy.json#unsupervised)."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.synapse_lib.data_layers.store import DatasetStore
from scripts.synapse_lib.ml_workflow import MlError, MlProject
from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError, cramers_v

ROOT = Path(__file__).resolve().parents[1]
CENTERS = [(20, 200, 2), (60, 900, 8), (35, 500, 15)]


def segment_rows(size: int = 300, seed: int = 5, sensitive_from_segment: bool = False) -> tuple[list[str], list[list]]:
    rng = random.Random(seed)
    rows = []
    for i in range(size):
        g = i % 3
        idade, gasto, visitas = (c + rng.gauss(0, s) for c, s in zip(CENTERS[g], (3, 40, 1.2), strict=False))
        sexo = ("F" if g == 0 else "M") if sensitive_from_segment else rng.choice(["F", "M"])
        rows.append([i, sexo, round(idade, 2), round(gasto, 2), round(visitas, 2)])
    return ["cliente_id", "sexo", "recencia", "gasto", "visitas"], rows


def noise_rows(size: int = 300, seed: int = 7) -> tuple[list[str], list[list]]:
    rng = random.Random(seed)
    return ["id", "a", "b", "c"], [[i, rng.random(), rng.random(), rng.random()] for i in range(size)]


def anomaly_rows(size: int = 500, seed: int = 11, planted: int = 10, joint: bool = False) -> tuple[list[str], list[list]]:
    """Planted anomalies: extreme in one column, or (joint) normal per column but breaking the valor ~ itens relation."""
    rng = random.Random(seed)
    rows = []
    for i in range(size):
        bad = i < planted
        if joint:
            itens = rng.uniform(1, 10)
            valor = (110 - 10 * itens if bad else 10 * itens) + rng.gauss(0, 1)
        else:
            valor = rng.gauss(5000 if bad else 100, 10)
            itens = rng.gauss(80 if bad else 5, 1)
        rows.append([i, round(valor, 2), round(itens, 2), round(rng.gauss(10, 2), 2), "sim" if bad else "nao"])
    rng.shuffle(rows)
    return ["transacao_id", "valor", "itens", "minutos", "fraude"], rows


def project(tmp_path: Path, header: list[str], rows: list[list], dataset: str = "clientes") -> Path:
    work = tmp_path / "proj"
    shutil.copytree(ROOT / "config", work / "config", ignore=shutil.ignore_patterns("data_sources.json", "data_targets.json", "data_models"))
    DatasetStore(work).write_rows("curated", dataset, header, rows)
    return work


def edit_spec(ml: MlProject, **changes) -> None:
    spec = ml.spec()
    spec.update(changes)
    ml.spec_path.write_text(json.dumps(spec), encoding="utf-8")


def test_policy_numbers_were_confirmed_with_the_user():
    unsupervised = json.loads((ROOT / "config/ml_policy.json").read_text(encoding="utf-8-sig"))["unsupervised"]
    gates = unsupervised["clustering"]["gates"]
    assert (gates["silhouette_min"], gates["jaccard_stability_min"], gates["min_segment_share"], unsupervised["clustering"]["k_max"]) == (0.25, 0.75, 0.05, 10)
    anomaly = unsupervised["anomaly"]
    assert anomaly["default_contamination"] == 0.02
    assert (anomaly["gates"]["precision_at_k_min"], anomaly["gates"]["recall_min"], anomaly["gates"]["topk_stability_min"]) == (0.5, 0.7, 0.7)
    rules = unsupervised["association"]
    assert (rules["gates"]["min_support"], rules["gates"]["min_confidence"], rules["gates"]["min_lift"], rules["max_items"]) == (0.01, 0.5, 1.2, 4)


def test_clustering_finds_segments_needs_names_and_exports(tmp_path):
    work = project(tmp_path, *segment_rows())
    ml = MlProject(work)
    draft = ml.init("clientes", "", task="segmentacao")
    assert draft["problem_type"] == "clustering"
    assert "sexo" in draft["excluded"] and "cliente_id" in draft["excluded"]
    record = ml.train()
    assert record["passed"], record["reasons"]
    chosen = record["chosen"]
    assert chosen["metrics"]["segments"] == 3
    assert chosen["metrics"]["silhouette"] >= 0.25 and chosen["gain_over_baseline"] >= 0.10
    assert min(chosen["jaccard_stability"].values()) >= 0.75
    assert all(record["profiles"][s] for s in chosen["segment_shares"])
    with pytest.raises(MlError, match="segment_names"):
        ml.confirm("Dono")
    edit_spec(ml, segment_names={s: f"grupo {s}: acao" for s in chosen["segment_shares"]})
    assert ml.evaluation() is not None  # naming the segments keeps the evaluation current
    approval = ml.confirm("Dono")
    assert approval["model_id"]
    card = ml.card().read_text(encoding="utf-8")
    assert "## Segmentos" in card and "grupo 0: acao" in card
    reference = ml.monitor()
    assert reference["columns"][-1] == "segment"
    first = json.loads((work / reference["reference"]).read_text(encoding="utf-8").splitlines()[0])
    assert str(first["segment"]).startswith("s")
    exported = ml.export()
    header, rows, manifest = DatasetStore(work).read("curated", exported["dataset"])
    assert exported["dataset"] == "clientes_segments" and header[-2:] == ["segment", "segment_name"] and len(rows) == 300
    assert manifest["parents"][0]["dataset"] == "clientes"
    # analytics module present: KPIs and charts per segment are drafted right away and reconcile with SQL
    assert exported["analytics"]["added_kpis"] == ["clientes_segments_segmentos"]
    assert "clientes_segments_por_segmento" in exported["analytics"]["added_charts"]
    from scripts.synapse_lib.analytics import AnalyticsProject

    analytics = AnalyticsProject(work)
    assert analytics.validate_specs() == []
    result = analytics.run()
    kpi = next(k for k in result["all_kpis"] if k["id"] == "clientes_segments_segmentos")
    assert kpi["value"] == 3 and kpi["reconciled"]
    assert ml.export()["analytics"]["added_kpis"] == []  # idempotent


def test_clustering_without_structure_fails_the_gate(tmp_path):
    ml = MlProject(project(tmp_path, *noise_rows(), dataset="ruido"))
    ml.init("ruido", "", task="clustering")
    record = ml.train()
    assert not record["passed"]
    assert any("silhouette" in r or "Jaccard" in r for r in record["reasons"])


def test_sensitive_column_that_explains_segments_is_a_high_issue(tmp_path):
    ml = MlProject(project(tmp_path, *segment_rows(sensitive_from_segment=True)))
    ml.init("clientes", "", task="clustering")
    record = ml.train()
    assert any(i["code"] == "sensitive_drives_segments" for i in record["ml_qa"]["issues"])
    assert not record["passed"]
    assert cramers_v(["a", "a", "b", "b"], [0, 0, 1, 1]) > 0.9


def test_simple_outliers_keep_the_baseline(tmp_path):
    ml = MlProject(project(tmp_path, *anomaly_rows(), dataset="transacoes"))
    ml.init("transacoes", "fraude", task="anomaly")
    record = ml.train()
    assert record["passed"], record["reasons"]
    assert record["chosen"]["algorithm"] == "robust_zscore"  # the simplest model wins when it is enough


def test_anomaly_with_known_incidents_beats_the_gates(tmp_path):
    ml = MlProject(project(tmp_path, *anomaly_rows(joint=True), dataset="transacoes"))
    draft = ml.init("transacoes", "fraude", task="anomaly")
    assert "fraude" in draft["excluded"]
    record = ml.train()
    assert record["passed"], record["reasons"]
    metrics = record["chosen"]["metrics"]
    assert record["chosen"]["algorithm"] != "robust_zscore" and record["chosen"]["gain_over_baseline"] >= 0.05
    assert record["chosen"]["labeled"] and metrics["precision_at_k"] >= 0.5 and metrics["recall"] >= 0.7
    assert ml.confirm("Dono")["model_id"]  # incidents known: no manual review needed
    exported = ml.export()
    assert exported["columns_added"] == ["anomaly_score", "is_anomaly"]


def test_anomaly_without_labels_needs_the_owner_review(tmp_path):
    header, rows = anomaly_rows()
    work = project(tmp_path, header[:-1], [r[:-1] for r in rows], dataset="transacoes")
    ml = MlProject(work)
    ml.init("transacoes", "", task="anomaly", contamination=0.02)
    record = ml.train()
    assert record["passed"], record["reasons"]
    assert record["primary_metric"] == "topk_stability"
    review = json.loads((work / record["review"]["file"]).read_text(encoding="utf-8"))
    assert len(review["ids"]) == 20 and "valor" not in json.dumps(review)
    with pytest.raises(MlError, match="review"):
        ml.confirm("Dono")
    edit_spec(ml, owner_review={"reviewed": 20, "confirmed_real": 6})
    with pytest.raises(MlError, match="6/20"):
        ml.confirm("Dono")
    edit_spec(ml, owner_review={"reviewed": 20, "confirmed_real": 12})
    assert ml.confirm("Dono")["model_id"]
    assert "## Anomalias" in ml.card().read_text(encoding="utf-8")


def test_unknown_task_and_missing_label_are_rejected(tmp_path):
    ml = MlProject(project(tmp_path, *segment_rows()))
    with pytest.raises(UnsupervisedError, match="unknown task"):
        ml.init("clientes", "", task="regressao")
    with pytest.raises(MlError, match="--task"):
        ml.init("clientes", "")


def test_export_needs_approval(tmp_path):
    ml = MlProject(project(tmp_path, *segment_rows()))
    ml.init("clientes", "", task="clustering")
    ml.train()
    with pytest.raises(MlError, match="approval"):
        ml.export()


@pytest.mark.parametrize(("args", "code"), [(["init", "--dataset", "clientes", "--task", "clustering"], 0),
                                            (["init", "--dataset", "clientes", "--task", "anomaly", "--contamination", "0.9"], 2),
                                            (["export"], 2)])
def test_cli(tmp_path, args, code):
    work = project(tmp_path, *segment_rows())
    shutil.copytree(ROOT / "scripts", work / "scripts", ignore=shutil.ignore_patterns("__pycache__", "crews"))
    result = subprocess.run([sys.executable, "scripts/synapse_ml.py", *args], cwd=work, capture_output=True, text=True, check=False)
    assert result.returncode == code, result.stdout + result.stderr


def test_ml_crew_frames_without_a_target(tmp_path):
    from scripts.synapse_lib.crews.coordinator import Coordinator
    from scripts.synapse_lib.crews.policy import load_policy

    work = project(tmp_path, *segment_rows())
    policy = load_policy(ROOT)
    coordinator = Coordinator(ROOT, policy, use_llm=False)
    framer = next(s for s in coordinator.plan("ml", work, {"dataset": "clientes"})["steps"] if s["specialist"] == "ml-problem-framer")
    assert "[--label <label> | --task <task>]" in framer["command"]
    framer = next(s for s in coordinator.plan("ml", work, {"dataset": "clientes", "task": "clustering"})["steps"] if s["specialist"] == "ml-problem-framer")
    assert framer["command"].endswith("--task clustering")
    assert coordinator._argv("ml_init", work, {"dataset": "clientes"}) is None
    assert coordinator._argv("ml_init", work, {"dataset": "clientes", "task": "anomaly"})[-2:] == ["--task", "anomaly"]


@pytest.mark.parametrize(("brief", "universe", "task"), [
    ("segmentar clientes por comportamento de compra", "ml", "clustering"),
    ("detectar anomalias e fraude nas transacoes", "ml", "anomaly"),
    ("prever churn dos clientes", "ml", "supervised"),
    ("entender a operacao", "ml", "to_confirm"),
    ("segmentar clientes", "ia", None),
])
def test_analyzer_records_the_ml_task_in_the_adr(brief, universe, task):
    from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer

    result = BusinessSolutionAnalyzer(ROOT).analyze(project_goal=brief, business_problem=brief, requested_universe=universe)["ml_task"]
    assert result.get("task") == task
    if task in ("clustering", "anomaly"):
        assert f"--task {task}" in result["init_command"] and "confirm_ml_task" in result["pending_user_decisions"]


def test_ml_crew_takes_the_task_and_dataset_from_the_project(tmp_path):
    from scripts.synapse_lib.crews.coordinator import Coordinator
    from scripts.synapse_lib.crews.policy import load_policy

    work = project(tmp_path, *segment_rows())
    (work / "config/business_solution_analysis.json").write_text(json.dumps({"ml_task": {"task": "clustering"}}), encoding="utf-8")
    plan = Coordinator(ROOT, load_policy(ROOT), use_llm=False).plan("ml", work, {})
    assert plan["defaults_from_project"] == {"task": "clustering", "dataset": "clientes"}
    framer = next(s for s in plan["steps"] if s["specialist"] == "ml-problem-framer")
    assert framer["status"] == "ready" and framer["command"].endswith("--dataset clientes --task clustering")
    explicit = Coordinator(ROOT, load_policy(ROOT), use_llm=False).plan("ml", work, {"label": "visitas"})
    assert "task" not in explicit["params"]  # an explicit target wins over the ADR


def test_segment_names_do_not_survive_another_result(tmp_path):
    header, rows = segment_rows()
    work = project(tmp_path, header, rows)
    ml = MlProject(work)
    ml.init("clientes", "", task="clustering")
    segments = ml.train()["chosen"]["segment_shares"]
    names = {s: f"grupo {s}: acao" for s in segments}
    edit_spec(ml, segment_names=names)
    assert "owner_part_reset" not in ml.train() and ml.spec()["segment_names"] == names  # same data, same result
    ml.confirm("Dono")

    DatasetStore(work).write_rows("curated", "clientes", header, segment_rows(seed=6)[1])
    record = ml.train()
    assert "owner" in record["owner_part_reset"]
    assert ml.spec()["segment_names"] == {} and ml.spec()["segment_names_previous"] == names
    assert ml.evaluation() is not None  # the new training stays current
    with pytest.raises(MlError, match="segment_names"):
        ml.confirm("Dono")


def test_the_owner_review_belongs_to_one_list_of_anomalies(tmp_path):
    header, rows = anomaly_rows()
    work = project(tmp_path, header[:-1], [r[:-1] for r in rows], dataset="transacoes")
    ml = MlProject(work)
    ml.init("transacoes", "", task="anomaly", contamination=0.02)
    ml.train()
    edit_spec(ml, owner_review={"reviewed": 20, "confirmed_real": 12})
    DatasetStore(work).write_rows("curated", "transacoes", header[:-1], [r[:-1] for r in anomaly_rows(seed=12)[1]])
    assert "owner_part_reset" in ml.train()
    with pytest.raises(MlError, match="reviewed 0"):
        ml.confirm("Dono")
