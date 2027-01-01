"""Demonstration with invented data and the kickoff questionnaire."""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest

from scripts import synapse_kickoff as kickoff
from scripts.synapse_lib.analytics.dashboard import _bar_labels
from scripts.synapse_lib.chatbot.engine import ExtractiveAnswerer, sections, shorten
from scripts.synapse_lib.demo import Demo, DemoError, data, guide
from scripts.synapse_lib.demo.database import DemoDatabase, DemoDatabaseError
from scripts.synapse_lib.demo.journey import credentials, objects, segment_names
from scripts.synapse_lib.rag_retrieval import chunk_text

ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads((ROOT / "config" / "demo_policy.json").read_text(encoding="utf-8"))
TODAY = date(2027, 1, 1)


@pytest.fixture(scope="module")
def rows():
    return data.generate(TODAY, POLICY["data"])


def test_data_is_repeatable_and_has_the_announced_problems(rows):
    assert rows == data.generate(TODAY, POLICY["data"])
    orders, clients = rows["PEDIDOS"], {row[0] for row in rows["CLIENTES"]}
    assert len(orders) - len({row[0] for row in orders}) == POLICY["data"]["repeated_orders"]
    assert len(rows["CLIENTES"]) - len(clients) == POLICY["data"]["repeated_customers"]
    assert len({row[0] for row in orders if row[1] not in clients}) == POLICY["data"]["orders_without_customer"]
    assert max(row[3] for row in orders) < TODAY
    assert all(row[2].endswith("@exemplo.com.br") for row in rows["CLIENTES"])


def test_totals_add_up(rows):
    truth = data.totals(rows)
    for part in ("by_month", "by_channel", "by_category"):
        assert sum(truth[part].values()) == pytest.approx(truth["total"], abs=0.5)
    header = {row[0]: row[5] for row in rows["PEDIDOS"]}
    assert sum(header.values()) == pytest.approx(truth["total"], abs=0.5)


class FakeDatabase:
    """Just enough of the SQL Server catalog to check what would be removed."""

    def __init__(self, schemas, marked):
        self.schemas, self.marked, self.ran, self.rows, self.description = schemas, marked, [], [], None

    def cursor(self):
        return self

    def commit(self):
        pass

    def execute(self, sql, *params):
        self.description = True if sql.startswith("SELECT") else None
        self.rows = [(name,) for name in self.schemas] if "sys.schemas" in sql else [(1,)] if "information_schema" in sql and self.marked else []
        if self.description is None:
            self.ran.append(sql)

    def fetchall(self):
        return self.rows


def test_drop_touches_only_the_demo_schemas():
    connection = FakeDatabase(["cliente_real", "demo_dev_gold", "demo_fonte", "demo_outro"], marked=True)
    assert DemoDatabase(connection, POLICY, {"demo_dev_gold"}).drop() == ["demo_dev_gold", "demo_fonte"]
    assert connection.ran == ["DROP SCHEMA [demo_dev_gold]", "DROP SCHEMA [demo_fonte]"]


def test_drop_refuses_schemas_without_the_marker():
    connection = FakeDatabase(["demo_fonte"], marked=False)
    with pytest.raises(DemoDatabaseError, match="nothing was removed"):
        DemoDatabase(connection, POLICY, set()).drop()
    assert not connection.ran


def test_existing_folder_of_someone_else_is_refused(tmp_path):
    (tmp_path / POLICY["project"]["name"]).mkdir()
    with pytest.raises(DemoError, match="not created by the demo"):
        Demo(tmp_path, say=lambda _: None)._project()


def test_approvals_use_the_demo_label_and_never_production(tmp_path, monkeypatch):
    demo, ran = Demo(tmp_path), []
    monkeypatch.setattr(demo, "_tool", lambda *args, **_: ran.append(args))
    demo._approve('python scripts/synapse_ml.py confirm --approver "<dono do modelo>"')
    assert ran == [("scripts/synapse_ml.py", "confirm", "--approver", POLICY["approver"])]
    for refused in ('python scripts/synapse_de.py promote --to prod --approver "<nome>"', "python scripts/synapse_ml.py train"):
        with pytest.raises(DemoError):
            demo._approve(refused)


def test_credentials_name_what_is_missing(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    user, password = POLICY["database"]["user_env"], POLICY["database"]["password_env"]
    with pytest.raises(DemoError, match=password):
        credentials(POLICY, {user: "x"})
    assert credentials(POLICY, {user: "x", password: "y"}) == {user: "x", password: "y"}


def test_groups_are_named_by_behavior():
    names = POLICY["owner_answers"]["segments"]["names"]
    means = {"0": {"total_comprado": 1.9}, "1": {}, "2": {"dias_desde_ultima_compra": 1.3}}
    assert segment_names(means, names) == {"0": names["top"], "1": names["regular"], "2": names["inactive"]}
    assert set(segment_names({"0": {"total_comprado": 1.9}, "1": {}}, names).values()) == {names["top"], names["regular"]}


def test_reads_every_answer_of_the_chat():
    assert objects('aviso {x}\n{"a": 1}\n{"b": {"c": 2}}\n') == [{"a": 1}, {"b": {"c": 2}}]


def test_checks_catch_a_wrong_number(rows):
    truth = data.totals(rows)
    months = list(truth["by_month"].values())
    channels = " ".join(guide.brl(v) for v in truth["by_channel"].values())
    talks = [{"who": "gestao", "route": "number", "question": "", "answer": text}
             for text in (guide.brl(months[-1]), guide.brl(months[-2]), "", channels, "")]
    talks += [{"who": "equipe", "route": route, "question": "", "answer": ""} for route in ("answer", "answer", "out_of_scope", "clarify")]
    validation = {"kpis": [{"value": truth["total"]}, {"value": truth["orders"]}]}
    assert all(guide.checks(validation, truth, talks, TODAY).values())
    talks[0]["answer"] = "R$ 1,00"
    talks[7]["answer"] = "R$ 1,00"
    wrong = [name for name, ok in guide.checks(validation, truth, talks, TODAY).items() if not ok]
    assert wrong == ["last_month_in_chatbot", "numbers_refused_without_permission"]
    text = guide.script(POLICY, truth, talks, {"horizon": 3}, TODAY)
    assert guide.brl(truth["total"]) in text and "15 minutos" in text


def test_chart_titles_carry_the_message(rows):
    truth = data.totals(rows)
    title = guide.chart_title({"title": "Vendas por canal (revise a mensagem com o dono)", "x": "canal", "y": {}}, truth, TODAY)
    assert title.startswith("Vendas por canal: Loja responde por ") and "revise" not in title
    assert "dezembro ficou" in guide.chart_title({"title": "Vendas por mes", "x_grain": "month", "y": {}}, truth, TODAY)


# --- answers and charts shown to people -------------------------------------------------------------
def test_answer_quotes_the_section_of_the_question():
    answerer = ExtractiveAnswerer("Encontrei:", stopwords={"o", "em", "de"})
    for line in (ROOT / "templates" / "demo" / "rag" / "golden_questions.jsonl").read_text(encoding="utf-8").splitlines():
        question = json.loads(line)
        text = (ROOT / "templates" / "demo" / question["relevant_sources"][0]).read_text(encoding="utf-8")
        reply = answerer.answer(question["question"], [{"text": chunk_text(text, "a")[0].text, "source": "a"}])["text"]
        assert "#" not in reply and reply.count("\n") == 1, question["question"]
    states = (ROOT / "templates" / "demo" / "knowledge" / "frete.md").read_text(encoding="utf-8")
    assert "Entregamos no Paraná" in answerer.answer("Quais estados vocês atendem?", [{"text": chunk_text(states, "a")[0].text, "source": "a"}])["text"]


def test_weaker_second_passage_is_left_out_and_a_tie_keeps_both():
    answerer = ExtractiveAnswerer("")
    first, second = {"text": "# Frete\nfrete gratis acima de 800", "source": "a"}, {"text": "# Prazo\no frete atrasou", "source": "b"}
    assert answerer.answer("frete gratis", [first, second])["sources"] == ["a"]
    assert answerer.answer("frete", [first, second])["sources"] == ["a", "b"]


def test_sections_and_cuts():
    assert sections("texto sem titulo\nsegue") == [("", "texto sem titulo segue")]
    assert sections("# Titulo\n## Parte\ncorpo") == [("Parte", "corpo")]
    assert shorten("Primeira frase longa. Segunda frase", 25) == "Primeira frase longa."
    assert shorten("palavra " * 10, 20).endswith("palavra...")


def test_chunk_ids_ignore_line_breaks():
    spaced, flat = chunk_text("# A\n\num dois\n\ntres", "s")[0], chunk_text("# A um dois tres", "s")[0]
    assert spaced.text == "# A\num dois\ntres" and spaced.id == flat.id


def test_long_group_names_fit_beside_the_bars():
    assert _bar_labels(["Loja", "Site"]) == ["Loja", "Site"]
    assert _bar_labels(["Grandes compradores: atendimento dedicado", "Parados: campanha"]) == ["Grandes compradores", "Parados"]
    assert _bar_labels(["x" * 50])[0].endswith("...")


# --- kickoff ------------------------------------------------------------------------------------------
TEMPLATE = (ROOT / "templates" / "business" / "kickoff_questionnaire.md").read_text(encoding="utf-8")
ANSWERS = {"NomeProjeto": "vendas_acme", "ProjectGoal": "Ver d'agua $x", "BusinessProblem": "planilhas", "SuccessMetric": "1 dia -> 1 hora",
           "Modulos": "dados, análise e chatbot", "AvailableSources": "PostgreSQL", "RiskLevel": "Médio"}


def filled(answers):
    text = TEMPLATE
    for field, answer in answers.items():
        text = text.replace(f"<!-- {field}* -->", f"<!-- {field}* -->\n\n{answer}")
    return kickoff.review(kickoff.read(text))


def test_blank_questionnaire_asks_instead_of_inventing():
    result = filled({})
    assert not result["ready"] and result["command"] is None and len(result["ask_before_creating"]) == 7


def test_filled_questionnaire_gives_the_command():
    result = filled(ANSWERS)
    assert result["ready"] and result["ask_later"]
    assert "-Modulos 'data_engineering,analytics,chatbot'" in result["command"] and "-RiskLevel 'medio'" in result["command"]
    assert "d''agua x" in result["command"]
    factory = (ROOT / "scripts" / "create_ai_project.ps1").read_text(encoding="utf-8-sig")
    assert all(f"${item['field']}" in factory for item in kickoff.read(TEMPLATE) if item["required"])


def test_invalid_answers_are_reported():
    assert len(filled({**ANSWERS, "Modulos": "blockchain", "RiskLevel": "zero", "NomeProjeto": "a b;c"})["problems"]) == 3
