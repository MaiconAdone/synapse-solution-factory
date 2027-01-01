"""The journey runs without editing files: questions come first, failures say why, and suggestions show their cost."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.synapse_lib.analytics.drafts import _business_names, _plural
from scripts.synapse_lib.analytics.kpis import load_policy
from scripts.synapse_lib.analytics.numbers_evaluation import sales_dashboard
from scripts.synapse_lib.chatbot import ChatbotError, calibration
from scripts.synapse_lib.crews import chatbot as crew
from scripts.synapse_lib.crews.coordinator import render_report
from tests.test_chatbot import chatbot_project

ROOT = Path(__file__).resolve().parents[1]
ANSWERS = {"owner": "Dona Joana", "scope": "politicas", "audience": "clientes"}


def too_strict(tmp_path: Path):
    """A minimum confidence that refuses some of the reference questions, as in the rehearsal."""
    work, project = chatbot_project(tmp_path)
    project.define(ANSWERS)
    project.draft_conversations()
    scores = sorted(f["confidence"] for f in _failures_at(project, 0.99))
    project.define({"clarify_below": round(scores[len(scores) // 2] + 0.005, 3)})
    return work, project


def _failures_at(project, threshold: float) -> list[dict]:
    project.define({"clarify_below": threshold})
    return [f for f in project.evaluate()["failures"] if f["code"] == calibration.LOW]


def test_a_failed_evaluation_says_which_question_why_and_what_to_do(tmp_path):
    work, project = too_strict(tmp_path)
    record = project.evaluate()
    assert not record["passed"] and record["failures"]
    first = record["failures"][0]
    asked = {t["user"] for c in project.conversations() for t in c["turns"]}
    assert first["message"] in asked and first["expected"] == "answer" and "abaixo do minimo" in first["why"]
    suggestion = record["suggestion"]
    assert suggestion["clarify_below"] < suggestion["current"] and suggestion["off_topic"] == {"asked": 20, "answered_now": 0}
    assert set(suggestion["fixes"]) <= set(record["failed_conversations"])

    told = crew.analyse("dialog", crew.Workspace(work, {}))
    assert told["fix"] == suggestion["command"] and any("Nenhuma das 20" in d for d in told["decisions"])
    assert first["message"] not in json.dumps([told["summary"], told["decisions"]], ensure_ascii=False)  # those two may go to the optional briefing
    item = {"label": "Avaliador", "status": "failed", "command": told["fix"], "analysis": told, "briefing": None, "asks": []}
    report = render_report({"crew": "chatbot", "workdir": "w", "run_id": "r", "dry_run": False, "by": "", "outcome": "failed", "usage": {}, "next": None}, [item])
    assert "O que falhou:" in report and first["message"] in report and told["fix"] in report


def test_the_suggestion_is_not_applied_alone_and_works_when_the_owner_accepts(tmp_path):
    _, project = too_strict(tmp_path)
    before = project.spec()
    value = project.evaluate()["suggestion"]["clarify_below"]
    assert project.spec() == before
    project.define({"clarify_below": value})
    assert project.evaluation() is None  # the old evaluation does not count
    after = project.evaluate()
    assert after["passed"] and after["suggestion"] is None


def test_no_suggestion_when_another_conversation_would_start_to_fail(tmp_path):
    _, project = too_strict(tmp_path)
    conversations = project.conversations()
    failures = project.evaluate()["failures"]
    accepted = max((f for f in failures if f["code"] == calibration.LOW), key=lambda f: f["confidence"])  # any lower value answers the twin
    twin = {"id": "x1", "category": "off_topic", "turns": [{"user": next(c for c in conversations if c["id"] == accepted["conversation"])["turns"][-1]["user"],
                                                                "expect": {"route": "clarify"}}]}
    result = calibration.suggest(project, [*conversations, twin], failures)
    assert result["clarify_below"] is None and "x1" in result["why"]
    assert any("nao e seguro" in line for line in crew._suggested(result)) and "command" not in result


def test_no_suggestion_when_an_off_topic_question_would_be_answered(tmp_path):
    """Rehearsal: 0.12 accepted three good questions and also "Que horas sao em Toquio?"."""
    _, project = too_strict(tmp_path)
    failures = project.evaluate()["failures"]
    single = {c["id"] for c in project.conversations() if len(c["turns"]) == 1 and not c.get("principals")}
    low = sorted((f for f in failures if f["code"] == calibration.LOW and f["conversation"] in single), key=lambda f: f["confidence"])
    probes = project.policy["confidence"]["suggestion"]["off_topic_questions"]
    probes[:] = [low[-1]["message"]]  # refused today, answered by any lower value
    refused = calibration.suggest(project, project.conversations(), failures)
    assert refused["clarify_below"] is None and "fora do tema" in refused["why"] and "command" not in refused
    probes[:] = [low[0]["message"]]
    project.evaluate()
    told = crew.analyse("dialog", crew.Workspace(project.root, {}))
    assert told["fix"] and any("secao propria" in d and "knowledge/" in d for d in told["decisions"])
    careful = calibration.suggest(project, project.conversations(), failures)
    assert careful["clarify_below"] is None or careful["clarify_below"] > low[0]["confidence"]  # only a value that still refuses it


def test_the_reason_does_not_blame_the_confidence_for_everything():
    answer, clarify = {"route": "answer"}, {"route": "clarify"}
    assert calibration.explain(answer, {"route": "clarify", "confidence": 0.5}, 0.2)[0] == "no_shared_words"
    assert calibration.explain(clarify, {"route": "answer", "confidence": 0.5}, 0.2)[0] == "answered_off_topic"
    assert calibration.explain(answer, {"route": "answer", "confidence": 0.5}, 0.2)[0] == "other_source"
    assert calibration.explain({"route": "handoff"}, clarify, 0.2)[0] == "other_route"


def test_the_numbers_question_comes_up_only_with_an_approved_dashboard(tmp_path):
    work, project = chatbot_project(tmp_path)
    assert project.missing_answers() == ["owner", "scope", "audience"]
    project.define(ANSWERS)
    assert project.missing_answers() == []
    sales_dashboard(work).confirm("Dono do negocio")
    workspace = crew.Workspace(work, {})
    assert not workspace.evidence("chatbot_designed") and "--numbers" in workspace.missing_input("chatbot_designed")
    project.draft_conversations()
    assert project.define({"numbers": ["gestao"]})["conversations_redrafted"]  # nobody had reviewed them
    assert any(c["category"] == "number" for c in project.conversations())
    assert project.define({"numbers": ["nao"]})["missing"] == [] and project.numbers() is None


def test_reviewed_conversations_are_never_redrafted(tmp_path):
    _, project = chatbot_project(tmp_path)
    project.draft_conversations()
    lines = project.conversations()
    lines[0]["status"] = "reviewed"
    project.conversations_path.write_text("".join(json.dumps(c) + "\n" for c in lines), encoding="utf-8")
    result = project.define({"out_of_scope": ["vagas de emprego"]})
    assert not result["conversations_redrafted"] and "revisadas" in result["note"] and project.conversations() == lines


def test_answers_that_make_no_sense_are_refused_and_change_nothing(tmp_path):
    work, project = chatbot_project(tmp_path)
    before = project.spec()
    for answers in ({"owner": "<dono do atendimento>"}, {"scope": " "}, {"clarify_below": 2}, {"numbers": ["nao", "gestao"]}, {"numbers": ["gestao"]}):
        with pytest.raises(ChatbotError):  # the last one: there is no dashboard to read
            project.define(answers)
    assert project.spec() == before
    empty = subprocess.run([sys.executable, str(ROOT / "scripts/synapse_chatbot.py"), "define"], cwd=work, capture_output=True, text=True, check=False)
    assert empty.returncode == 2 and "at least one answer" in empty.stdout


def test_owner_and_audience_of_the_documents_do_not_void_the_index(tmp_path):
    from scripts.synapse_lib.knowledge_base import KnowledgeBase, KnowledgeBaseError

    work, _ = chatbot_project(tmp_path)
    kb = KnowledgeBase(work)
    assert kb.define("Dona Joana", "clientes") == {"owner": "Dona Joana", "audience": "clientes"} and kb.approval()
    with pytest.raises(KnowledgeBaseError):
        kb.define(owner="<dono>")


def test_only_sales_data_is_called_sales():
    names = load_policy(ROOT)["draft"]["business_names"]
    info = {"sums": ["valor", "quantidade", "frete"]}
    sales = _business_names("dw_pedido_itens", info, names)
    assert sales == {"rows": "itens de pedido", "row": "item de pedido", "value": "valor", "quantity": "quantidade"}
    for dataset in ("despesas", "pedidos_compra", "devolucoes_venda"):
        assert "value" not in _business_names(dataset, info, names), dataset
    assert "value" not in _business_names("vendas", {"sums": ["frete", "valor_desconto"]}, names)
    assert [_plural(w) for w in ("pedido", "vendedor", "regiao", "canal")] == ["pedidos", "vendedores", "regioes", "canais"]


def test_the_crew_publishes_the_approved_forecast_and_asks_for_the_dashboard_again(tmp_path):
    """Rehearsal: the forecast was approved and never reached the dashboard until a person ran export."""
    from scripts.synapse_lib.crews import ml as crew_ml
    from tests.test_forecast_tracking import add, approved

    ml, sales, ahead = approved(tmp_path)
    assert not crew_ml.Workspace(tmp_path, {}).evidence("model_published")
    ml.export()
    workspace = crew_ml.Workspace(tmp_path, {})
    assert workspace.evidence("model_published") and workspace.evidence("model_approved")
    told = crew_ml.analyse("publication", workspace)
    assert told["facts"]["published"] and "tripulacao de Analise" in told["decisions"][0]
    add(tmp_path, [*sales, ahead[0]])  # a new month closes: the next forecast needs its own approval and publication
    ml.train()
    assert not crew_ml.Workspace(tmp_path, {}).evidence("model_published")
    ml.confirm("Teste")
    assert not crew_ml.Workspace(tmp_path, {}).evidence("model_published")
