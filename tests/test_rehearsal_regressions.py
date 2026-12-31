"""Defects found in the general rehearsal of 2026-12-31 (invented company, CSV files, no `id` columns)."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from scripts.synapse_lib.connectors import ReadOnlyConnector
from scripts.synapse_lib.data_engineering import load_policy, propose_model, validate_model
from scripts.synapse_lib.data_engineering.build import key_problem
from scripts.synapse_lib.data_engineering.modeling import refine
from scripts.synapse_lib.data_engineering.service import PromotionRefused, build_and_validate, check_promotion
from scripts.synapse_lib.data_engineering.target import Target
from scripts.synapse_lib.data_quality.profiler import DataQualityProfiler, conventional_keys, plurals
from scripts.synapse_lib.recommendation.advisor import _needs
from scripts.treat_dataset import is_period
from tests.test_chatbot import chatbot_project

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)
POLICY = load_policy(ROOT)
HINTS = json.loads((ROOT / "config/solution_recommendation_policy.json").read_text(encoding="utf-8-sig"))["id_name_hints"]
ACCESS = json.loads((ROOT / "config/data_sources_policy.json").read_text(encoding="utf-8-sig"))
QUALITY = json.loads((ROOT / "config/data_quality_policy.json").read_text(encoding="utf-8-sig"))


def _csv(path: Path, header: list[str], rows: list[list[object]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerows([header, *rows])


def shop(tmp_path: Path, repeated: int = 0, conflicting: int = 0):
    folder = tmp_path / "fonte"
    folder.mkdir(exist_ok=True)
    _csv(folder / "clientes.csv", ["cliente_id", "email", "ramo", "uf"],
         [[i, f"c{i}@exemplo.com", ["mercado", "farmacia"][i % 2], ["SP", "PR", "SC"][i % 3]] for i in range(1, 61)])
    _csv(folder / "produtos.csv", ["produto_id", "categoria"], [[i, ["limpeza", "bebidas"][i % 2]] for i in range(1, 21)])
    sales = [[i, f"2026-12-{i % 28 + 1:02d}", i % 60 + 1, i % 20 + 1, round(10 + i * 1.37, 2)] for i in range(1, 1001)]
    sales += [list(row) for row in sales[:repeated]]
    sales += [[*row[:4], row[4] + 1] for row in sales[100:100 + conflicting]]
    _csv(folder / "vendas.csv", ["venda_id", "data_venda", "cliente_id", "produto_id", "valor"], sales)
    source = {"id": "planilhas", "engine": "files", "path": str(folder), "allowed_tables": ["clientes", "produtos", "vendas"],
              "sensitive_columns": ["email"]}
    connector = ReadOnlyConnector(source, ACCESS, tmp_path)
    try:
        report = DataQualityProfiler(connector, ROOT, now=NOW).profile_source()
    finally:
        connector.close()
    model = propose_model("loja", source, "dw", report, POLICY, HINTS)
    model["status"] = "confirmed"
    return source, report, model


def build(tmp_path: Path, source: dict, model: dict):
    target = Target({"id": "dw", "engine": "sqlite", "path": "dw/dw.db"}, tmp_path, "loja", "dev", POLICY, environ={})
    result = build_and_validate(tmp_path, POLICY, QUALITY, model, target, lambda: ReadOnlyConnector(source, ACCESS, tmp_path), now=NOW)
    return target, result


def test_foreign_keys_named_like_the_parent_key_are_found(tmp_path):
    _, report, _ = shop(tmp_path)
    found = {(r["from"], r["to"]) for r in report["catalog"]["relationships"]}
    assert found == {("vendas.cliente_id", "clientes.cliente_id"), ("vendas.produto_id", "produtos.produto_id")}
    assert "transacoes" in plurals("transacao") and "filiais" in plurals("filial") and "vendedores" in plurals("vendedor")
    assert conventional_keys("dbo.clientes", ["cliente_id", "cidade_id"]) == ["cliente_id"]


def test_related_tables_become_dimensions_of_the_fact(tmp_path):
    source, _, model = shop(tmp_path)
    dims = {d["name"]: d for d in model["star"]["dimensions"]}
    assert dims["dim_clientes"]["attributes"] == ["ramo", "uf"]  # e-mail is masked: never an attribute
    assert dims["dim_produtos"]["table_key"] == "produto_id" and validate_model(model) == []
    target, result = build(tmp_path, source, model)
    try:
        assert result["validation"]["passed"], [g for g in result["validation"]["gates"] if not g["passed"]]
        gold = target.query(f'SELECT d."uf", SUM(f."valor") FROM {target.q("gold", "fact_vendas")} f JOIN {target.q("gold", "dim_clientes")} d '
                            'ON d."cliente_id_key" = f."cliente_id_key" GROUP BY d."uf"')
        expected: dict[str, float] = {}
        for i in range(1, 1001):
            uf = ["SP", "PR", "SC"][(i % 60 + 1) % 3]
            expected[uf] = expected.get(uf, 0) + round(10 + i * 1.37, 2)
        assert {k: round(float(v), 2) for k, v in gold} == {k: round(v, 2) for k, v in expected.items()}
    finally:
        target.close()


def test_repeated_rows_never_reach_gold(tmp_path):
    source, _, model = shop(tmp_path, repeated=8)
    assert model["tables"][2]["unique_key"]["columns"] == ["venda_id"]
    target, result = build(tmp_path, source, model)
    try:
        assert result["validation"]["passed"], [g for g in result["validation"]["gates"] if not g["passed"]]
        rows, total = target.query(f'SELECT COUNT(*), SUM("valor") FROM {target.q("gold", "fact_vendas")}')[0]
        assert rows == 1000 and round(float(total), 2) == round(sum(round(10 + i * 1.37, 2) for i in range(1, 1001)), 2)
        assert result["run"]["tables"]["vendas"]["repeated_rows"] == 8
        rules = target.query(f'SELECT DISTINCT "rule" FROM {target.q("quarantine", "vendas")}')
        assert [r[0] for r in rules] == ["repeated_row"]
    finally:
        target.close()


def test_same_key_with_other_content_blocks_staging(tmp_path):
    source, _, model = shop(tmp_path, conflicting=3)
    target, result = build(tmp_path, source, model)
    target.close()
    failed = [g for g in result["validation"]["gates"] if not g["passed"]]
    assert [g["gate"] for g in failed] == ["silver_reconciles"] and "3 row(s)" in failed[0]["detail"]
    with pytest.raises(PromotionRefused, match="did not pass"):
        check_promotion(POLICY, {}, model, "staging", "Dona dos dados", result["validation"])


def test_the_unique_key_is_corrected_in_chat(tmp_path):
    _, _, model = shop(tmp_path)
    refine(model, key=["vendas=venda_id+produto_id", "clientes=none"])
    tables = {t["name"]: t for t in model["tables"]}
    assert tables["vendas"]["unique_key"] == {"columns": ["venda_id", "produto_id"], "reason": "defined in chat"}
    assert "unique_key" not in tables["clientes"] and model["status"] == "draft"
    for bad, message in (("clientes=email", "not a usable column"), ("nada=x", "use TABLE=")):
        with pytest.raises(ValueError, match=message):
            refine(model, key=[bad])


def test_key_problem_kinds():
    seen: dict[int, int] = {}
    first, other = "a" * 64, "b" * 64
    assert [key_problem([1], first, seen), key_problem([1], first, seen), key_problem([1], other, seen), key_problem([None], first, seen)] \
        == [None, "repeated_row", "duplicate_key", "null_key"]


def test_a_relationship_with_another_type_is_not_a_dimension(tmp_path):
    _, _, model = shop(tmp_path)
    next(c for c in model["tables"][0]["columns"] if c["name"] == "cliente_id")["type"] = "text"
    with pytest.raises(ValueError, match="does not match clientes.cliente_id"):
        refine(model)


@pytest.mark.parametrize("question", [
    "Qual a previsão do tempo amanhã?", "Quem ganhou o jogo ontem?", "Me conte uma piada", "Qual o melhor filme do ano?",
    "Como faço um bolo de chocolate?", "Qual a capital da França?", "Vocês têm horário de cinema?",
])
def test_off_topic_questions_are_not_answered_even_with_a_low_threshold(tmp_path, question):
    _, project = chatbot_project(tmp_path)
    spec = {**project.spec(), "clarify_below_confidence": 0.0}
    project.spec_path.write_text(json.dumps(spec), encoding="utf-8")
    bot = project.bot(queue=False)
    assert bot.ask(bot.new_session(), question)["route"] == "clarify"
    assert bot.ask(bot.new_session(), "Como funciona o reembolso?")["route"] == "answer"


def test_embedders_that_compare_meaning_do_not_need_shared_words(tmp_path):
    _, project = chatbot_project(tmp_path)
    assert project.min_shared_words() == 1
    project.kb.spec = lambda: {"embedder": "sentence_transformers"}  # type: ignore[method-assign]
    assert project.min_shared_words() == 0


def test_out_of_scope_topics_cover_singular_and_plural(tmp_path):
    _, project = chatbot_project(tmp_path)
    project.spec_path.write_text(json.dumps({**project.spec(), "out_of_scope_topics": ["vagas de emprego"]}), encoding="utf-8")
    bot = project.bot(queue=False)
    assert bot.ask(bot.new_session(), "Vocês têm vaga de emprego?")["route"] == "out_of_scope"


def test_customer_cancellation_is_a_ml_problem_but_an_order_rule_is_not():
    policy = json.loads((ROOT / "config/solution_recommendation_policy.json").read_text(encoding="utf-8-sig"))
    assert "ml" in _needs("Temos clientes cancelando e queremos reduzir isso", policy)
    assert "ml" in _needs("Reduzir o cancelamento de clientes", policy)
    assert "ml" not in _needs("Chatbot para duvidas sobre cancelamento de pedido", policy)


@pytest.mark.parametrize(("values", "expected"), [
    (["2026-08", "2026-09"], True), (["08/2026", "12/2026"], True), (["ago/26", "set/26"], True), (["2026-T3", "2026-T4"], True),
    (["2025", "2026"], True), (["mercado", "farmacia"], False), (["1234", "9999"], False),
])
def test_periods_are_recognized(values, expected):
    assert is_period(pd.Series(values)) is expected


def test_rare_months_and_names_are_kept_while_rare_categories_are_grouped(tmp_path):
    from scripts import treat_dataset

    n = 1000
    frame = pd.DataFrame({"mes": ["2026-01"] * 5 + ["2026-02"] * (n - 5), "nome_produto": [f"produto {i // 2}" for i in range(n)],
                          "canal": ["fax"] * 3 + ["loja"] * 500 + ["site"] * (n - 503), "valor": [float(i) for i in range(n)]})
    path = tmp_path / "x.csv"
    frame.to_csv(path, index=False)
    treated = treat_dataset.treat_dataset(path, tmp_path / "out.csv", tmp_path / "report.md")
    data = pd.read_csv(tmp_path / "out.csv")
    assert treated is not None and set(data["mes"]) == {"2026-01", "2026-02"} and data["nome_produto"].nunique() == n // 2
    assert "other_rare" in set(data["canal"]) and "fax" not in set(data["canal"])


def test_a_critical_quality_problem_does_not_stop_the_crew(tmp_path):
    from scripts.synapse_lib.crews.coordinator import Coordinator
    from scripts.synapse_lib.crews.policy import load_policy as load_crews

    work = tmp_path / "projeto"
    work.mkdir()
    calls = []

    def runner(argv, cwd, timeout, write=True):
        calls.append(argv[2])
        if argv[2] == "quality" and write:
            folder = cwd / "artifacts" / "data_quality" / "loja" / "20261231"
            folder.mkdir(parents=True)
            (folder / "quality_report.json").write_text(json.dumps({"summary": {"critical_issues": 1}, "tables": [], "structure": None}), encoding="utf-8")
            return 1, "critical issues found"
        return 1, "Traceback"

    params = {"source": "loja", "model": "loja", "target": "dw"}
    first = Coordinator(tmp_path / "s", load_crews(ROOT), runner=runner, use_llm=False).run("data_engineering", work, params)
    assert first["steps"]["de-profiler"] == "done" and calls[:2] == ["quality", "advise"]
    empty = tmp_path / "vazio"
    empty.mkdir()
    crashed = Coordinator(tmp_path / "s", load_crews(ROOT), runner=lambda a, c, t: runner(a, c, t, False), use_llm=False)
    assert crashed.run("data_engineering", empty, params)["steps"]["de-profiler"] == "failed"  # exit 1 without a report is a crash
