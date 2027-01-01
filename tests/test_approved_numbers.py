"""Questions about numbers: only approved ones, only for the allowed people, never the total in place of a detail."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from scripts.synapse_lib.analytics import kpis as kpi_module
from scripts.synapse_lib.analytics.approved_numbers import ApprovedNumbers
from scripts.synapse_lib.analytics.number_dialog import NumberDialog
from scripts.synapse_lib.analytics.numbers_evaluation import SALES, TODAY, run_numbers_scenario, sales_dashboard, sales_rows
from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer
from scripts.synapse_lib.chatbot import ChatbotError
from scripts.synapse_lib.data_layers.store import DatasetStore
from scripts.synapse_lib.mcp_gateway import ToolGateway
from tests.test_chatbot import chatbot_project

ROOT = Path(__file__).resolve().parents[1]


def approved(tmp_path: Path, today: date = TODAY) -> ApprovedNumbers:
    sales_dashboard(tmp_path).confirm("Dono do negocio")
    return ApprovedNumbers(tmp_path, today=lambda: today)


def with_numbers(tmp_path: Path, **settings):
    work, project = chatbot_project(tmp_path)
    sales_dashboard(work).confirm("Dono do negocio")
    spec = project.spec()
    spec["numbers"] = {"enabled": True, "allowed_principals": ["gestao"], **settings}
    project.spec_path.write_text(json.dumps(spec), encoding="utf-8")
    return work, project


def ask(project, text: str, principals: set[str] | None = None) -> dict:
    bot = project.bot(principals=principals, queue=False)
    return bot.ask(bot.new_session(), text)


def test_every_reference_question_is_read_right():
    assert all(run_numbers_scenario(ROOT).values())


def test_the_answer_says_where_the_number_came_from(tmp_path):
    reply = approved(tmp_path).answer("Quanto vendemos em outubro?")
    total = sum(r[2] for r in sales_rows() if r[1].startswith("2026-10"))
    assert reply["numbers"] == [{"metric": "valor_total", "period": "2026-10", "value": pytest.approx(total)}]
    assert f"{SALES}@" in reply["text"] and "dados de" in reply["text"]


def test_an_edited_dashboard_stops_answering_until_it_is_approved_again(tmp_path):
    numbers = approved(tmp_path)
    path = tmp_path / "analytics" / "kpis.json"
    path.write_text(path.read_text(encoding="utf-8").replace("Total de valor", "Faturamento bruto"), encoding="utf-8")
    reply = numbers.answer("Quanto vendemos em outubro?")
    assert reply["status"] == "not_approved" and not any(c.isdigit() for c in reply["text"])


def test_new_data_reaches_an_open_chat(tmp_path):
    numbers = approved(tmp_path)
    before = numbers.answer("Quanto vendemos ao todo?")["numbers"][0]["value"]
    DatasetStore(tmp_path).write_rows("curated", SALES, ["pedido_id", "data_pedido", "valor", "quantidade", "canal", "categoria"],
                                      [*sales_rows(), ["P999", "2027-01-04", 1000, 1, "Site", "Bebidas"]])
    assert numbers.answer("Quanto vendemos ao todo?")["numbers"][0]["value"] == pytest.approx(before + 1000)


def test_a_value_that_does_not_match_sql_is_not_given(tmp_path, monkeypatch):
    numbers = approved(tmp_path)
    monkeypatch.setitem(kpi_module.SQL_AGG, "sum", "SUM({c}) + 1")
    for question in ("Quanto vendemos ao todo?", "Quanto vendemos em outubro?", "Quanto vendemos por canal?"):
        reply = numbers.answer(question)
        assert reply["status"] == "not_approved" and not reply["numbers"]


def test_the_open_month_is_marked_and_a_month_without_year_is_the_latest(tmp_path):
    numbers = approved(tmp_path, today=date.today())
    last = DatasetStore(tmp_path).manifest("curated", SALES)["created_at"][:7]
    assert "incompleto" in numbers._open(SALES, last) and not numbers._open(SALES, "2026-02")
    assert numbers._month("?-10", ["2025-10", "2026-10"]) == "2026-10"


def test_the_owner_teaches_other_names(tmp_path):
    numbers = approved(tmp_path)
    assert numbers.answer("Qual o giro?") is None
    path = tmp_path / "analytics" / "kpis.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["kpis"][0]["also_called"] = ["giro"]
    path.write_text(json.dumps(doc), encoding="utf-8")
    numbers.load()
    numbers.project.confirm("Dono do negocio")
    assert numbers.answer("Qual o giro de outubro?")["numbers"][0]["period"] == "2026-10"


def test_numbers_are_off_by_default(tmp_path):
    work, project = chatbot_project(tmp_path)
    sales_dashboard(work).confirm("Dono do negocio")
    assert project.numbers() is None and project.status()["numbers"] == {"enabled": False}
    assert ask(project, "Quanto vendemos em outubro?", {"gestao"})["route"] != "number"


def test_only_allowed_people_get_numbers_and_the_others_do_not_learn_they_exist(tmp_path):
    _, project = with_numbers(tmp_path)
    reply = ask(project, "Quanto vendemos em outubro?", {"gestao"})
    assert reply["route"] == "number" and reply["reason"] == "number_answered" and "R$" in reply["text"]
    for caller in (None, {"rh"}):
        denied = ask(project, "Quanto vendemos em outubro?", caller)
        assert denied["route"] == "out_of_scope" and denied["text"] == project.policy["messages"]["out_of_scope"] and "numbers" not in denied
    document = ask(project, "O que a base diz sobre Regra de reembolso?", {"gestao"})
    assert document["route"] == "answer" and "knowledge/geral/reembolso.md" in document["sources"]


def test_enabling_without_naming_who_may_ask_is_an_error(tmp_path):
    _, project = with_numbers(tmp_path, allowed_principals=[])
    with pytest.raises(ChatbotError, match="allowed_principals"):
        project.bot()


def test_enabling_without_a_dashboard_is_an_error(tmp_path):
    work, project = with_numbers(tmp_path)
    (work / "analytics" / "kpis.json").unlink()
    with pytest.raises(ChatbotError, match="no dashboard"):
        project.bot()


def test_evaluation_measures_numbers_and_the_approval_follows_the_dashboard(tmp_path):
    work, project = with_numbers(tmp_path)
    project.draft_conversations()
    record = project.evaluate()
    assert record["metrics"]["number_accuracy"] == 1.0 and record["metrics"]["number_denied"] == 1.0, record["failed_conversations"]
    assert not [r for r in record["reasons"] if "number" in r]
    assert project.evaluation() is not None
    path = work / "analytics" / "kpis.json"
    path.write_text(path.read_text(encoding="utf-8").replace("Total de valor", "Faturamento bruto"), encoding="utf-8")
    assert project.evaluation() is None  # the business owner changed the KPIs: evaluate and approve again


def test_a_wrong_expected_number_fails_the_gate(tmp_path):
    _, project = with_numbers(tmp_path)
    project.draft_conversations()
    text = project.conversations_path.read_text(encoding="utf-8")
    assert '"cut": "Site"' in text
    project.conversations_path.write_text(text.replace('"cut": "Site"', '"cut": "Loja virtual"'), encoding="utf-8")
    record = project.evaluate()
    assert not record["passed"] and any("right number" in r for r in record["reasons"])


def test_agents_get_the_tool_only_when_their_blueprint_has_it(tmp_path, monkeypatch):
    from scripts.synapse_lib.analytics import mcp_handlers

    approved(tmp_path)
    monkeypatch.setattr(mcp_handlers, "ROOT", tmp_path)
    gateway = ToolGateway.for_agent("solution-orchestrator", mcp_handlers.HANDLERS, root=ROOT)
    assert gateway.call("approved_number", {"question": "Quanto vendemos ao todo?"})["status"] == "refused"
    gateway.guard.allowed_tools = {*gateway.guard.allowed_tools, "approved_number"}
    assert gateway.call("approved_number", {"question": "Quanto vendemos ao todo?"})["result"]["status"] == "answered"
    assert gateway.call("approved_number", {"question": "Quanto vendemos ao todo?"}, simulate=True)["preview"]["writes"] is False


def test_the_analyzer_asks_who_may_see_numbers_only_with_a_dashboard():
    analyzer = BusinessSolutionAnalyzer(ROOT)
    both = analyzer.analyze(project_goal="atender clientes", business_problem="duvidas", requested_universe="complete")["chatbot_channels"]
    assert both["approved_numbers"]["available"] and not both["approved_numbers"]["enabled"] and "choose_who_may_ask_for_numbers" in both["pending_user_decisions"]
    only = analyzer.analyze(project_goal="atender clientes", business_problem="duvidas", requested_universe="chatbolt")["chatbot_channels"]
    assert not only["approved_numbers"]["available"] and "choose_who_may_ask_for_numbers" not in only["pending_user_decisions"]


def dialog(tmp_path: Path, updated: date = TODAY) -> NumberDialog:
    sales_dashboard(tmp_path).confirm("Dono do negocio")

    class Dated(NumberDialog):
        def _updated(self, dataset: str) -> date:
            return updated

    return Dated(tmp_path, today=lambda: TODAY)


def test_an_open_ended_period_never_becomes_one_month(tmp_path):
    numbers = approved(tmp_path)
    for question in ("Quanto vendemos ate novembro?", "Quanto vendemos desde setembro?", "Quanto vendemos antes de outubro?"):
        assert numbers.answer(question)["status"] == "unavailable", question


def test_the_comparison_shows_both_months_and_the_change(tmp_path):
    reply = dialog(tmp_path).answer("Vendemos mais em outubro ou em setembro?")
    september, october = (sum(r[2] for r in sales_rows() if r[1].startswith(m)) for m in ("2026-09", "2026-10"))
    assert reply["comparison"] == {"from": "2026-09", "to": "2026-10", "change": pytest.approx(october - september), "percent": pytest.approx(october / september - 1)}
    assert "De setembro de 2026 para outubro de 2026: alta de R$" in reply["text"] and "fonte" in reply["text"]


def test_a_month_that_is_not_over_or_started_late_gets_no_percentage(tmp_path):
    numbers = dialog(tmp_path)
    reply = numbers.answer("Vendemos mais em janeiro ou em dezembro?")
    assert reply["comparison"]["percent"] is None and "incompletos" in reply["text"] and "%" not in reply["text"]
    rows = [r for r in sales_rows() if r[1] >= "2026-08"] + [["P1", "2026-07-20", 50, 1, "Site", "Bebidas"]]
    DatasetStore(tmp_path).write_rows("curated", SALES, ["pedido_id", "data_pedido", "valor", "quantidade", "canal", "categoria"], rows)
    assert numbers.answer("Vendemos mais em julho ou em agosto?")["comparison"]["change"] is None


def test_a_month_without_the_year_is_the_closest_to_the_conversation(tmp_path, monkeypatch):
    numbers = dialog(tmp_path)
    rows = [[*r[:1], f"{year}{r[1][4:]}", *r[2:]] for year in ("2025", "2026") for r in sales_rows() if r[1] < "2027"]
    DatasetStore(tmp_path).write_rows("curated", SALES, ["pedido_id", "data_pedido", "valor", "quantidade", "canal", "categoria"], rows)
    path = tmp_path / "analytics" / "dashboard.json"
    path.write_text(path.read_text(encoding="utf-8").replace('"last_n": 12', '"last_n": 36'), encoding="utf-8")
    monkeypatch.setattr(numbers, "approved", lambda: True)  # a chart longer than the 12 months the design rules accept
    _, focus = numbers.ask("Quanto vendemos em outubro de 2025?")
    reply, focus = numbers.ask("E em novembro?", focus)
    assert [n["period"] for n in reply["numbers"]] == ["2025-11"]
    assert [n["period"] for n in numbers.ask("E no mes anterior?", focus)[0]["numbers"]] == ["2025-10"]
    assert numbers.answer("Compare outubro com outubro de 2025")["comparison"]["to"] == "2026-10"


def test_the_focus_never_holds_a_value(tmp_path):
    reply, focus = dialog(tmp_path).ask("Quanto vendemos em outubro?")
    assert focus == {"kind": "metric", "metric": "valor_total", "months": ["2026-10"], "chart": None, "values": []}
    assert str(reply["numbers"][0]["value"]) not in json.dumps(focus)


def test_the_chatbot_follows_the_conversation_and_loses_the_thread_on_another_subject(tmp_path):
    _, project = with_numbers(tmp_path)
    bot = project.bot(principals={"gestao"}, queue=False)
    session = bot.new_session()
    assert bot.ask(session, "Quanto vendemos em outubro?")["numbers"][0]["period"] == "2026-10"
    assert bot.ask(session, "E em novembro?")["numbers"][0]["period"] == "2026-11"
    assert bot.ask(session, "O que a base diz sobre Regra de reembolso?")["route"] == "answer"
    lost = bot.ask(session, "E em dezembro?")
    assert lost["reason"] == "number_clarify" and not lost["numbers"]
    session.last_seen -= bot.timeout + 1
    assert bot.ask(session, "E em dezembro?")["route"] != "number"  # a new session starts without the thread


def test_a_follow_up_without_permission_is_out_of_scope(tmp_path):
    _, project = with_numbers(tmp_path)
    bot = project.bot(principals={"rh"}, queue=False)
    session = bot.new_session()
    for text in ("Quanto vendemos em outubro?", "E em novembro?", "Vendemos mais que em setembro?", "Por que caiu?"):
        reply = bot.ask(session, text)
        assert reply["route"] == "out_of_scope" and "numbers" not in reply and reply["text"] == project.policy["messages"]["out_of_scope"], text


def test_drafted_conversations_have_follow_ups_and_a_comparison(tmp_path):
    _, project = with_numbers(tmp_path)
    project.draft_conversations()
    talks = [c for c in project.conversations() if c["category"] == "number" and len(c["turns"]) > 1]
    assert len(talks) == 2 and len(talks[0]["turns"][-1]["expect"]["numbers"]) == 2
    assert any(len(c["turns"]) > 1 for c in project.conversations() if c["category"] == "number_denied")
