"""Faithfulness of generated answers (config/rag_policy.json#answer_evaluation), with a scripted model."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.synapse_lib.knowledge_base import KnowledgeBase, KnowledgeBaseError
from scripts.synapse_lib.knowledge_base.answer_eval import JUDGE_SCHEMA, SENTENCE, AnswerEvaluator, quote_found
from scripts.synapse_lib.llm_gateway import AnthropicAdapter, LlmGateway, LlmRequest, LlmResponse
from tests.test_knowledge_base import knowledge_project

ROOT = Path(__file__).resolve().parents[1]
USAGE = {"input_tokens": 1000, "output_tokens": 100}


class ScriptedModel:
    """Answers by copying the first passage; judges by literal comparison, unless told to misbehave."""

    provider = "anthropic"

    def __init__(self, answer: str = "", lenient: bool = False, fake_quote: bool = False, fail: str = "", stop: str = "end_turn") -> None:
        self.answer, self.lenient, self.fake_quote, self.fail, self.stop = answer, lenient, fake_quote, fail, stop
        self.calls: list[tuple[str, str]] = []

    def complete(self, prompt, model, max_tokens, effort):
        content = prompt["messages"][0]["content"]
        self.calls.append((model, content))
        if "output_schema" not in prompt:
            if self.fail and self.fail in content.split("</context>")[-1]:
                raise ConnectionError("rede fora")
            source, body = re.search(r"\[fonte: ([^\]]+)\]\n(.*?)\n</context>", content, re.S).groups()
            sentence = next(s.strip() for s in SENTENCE.split(body) if s.strip().endswith("."))
            return LlmResponse(f"{self.answer or sentence} [fonte: {source}]", model, self.stop, USAGE)
        context, tail = content.split("<question>")
        answer = re.sub(r"\[fonte:[^\]]*\]", "", re.search(r"<answer>\n(.*?)\n</answer>", tail, re.S).group(1)).strip()
        if "nao encontrei" in answer.lower():
            return LlmResponse(json.dumps({"abstained": True, "claims": []}), model, "end_turn", USAGE)
        known = self.lenient or answer in context
        quote = answer if answer in context else ""
        if self.lenient:  # accepts anything and shows a real passage that does not prove it
            quote = next(s.strip() for s in SENTENCE.split(context) if s.strip().endswith("."))
        if self.fake_quote:
            quote = "trecho que nao existe em documento nenhum"
        claim = {"claim": answer, "quote": quote, "verdict": "supported" if known else "not_found"}
        return LlmResponse(json.dumps({"abstained": False, "claims": [claim]}), model, "end_turn", USAGE)


def evaluated(tmp_path: Path, model: ScriptedModel) -> tuple[KnowledgeBase, AnswerEvaluator]:
    kb = KnowledgeBase(knowledge_project(tmp_path))
    kb.index()
    kb.draft_questions()
    assert kb.evaluate()["passed"]
    return kb, AnswerEvaluator(kb, LlmGateway({"anthropic": model}, root=kb.root, provider="anthropic"))


def test_faithful_answers_pass_and_any_change_voids_the_measurement(tmp_path):
    model = ScriptedModel()
    kb, evaluator = evaluated(tmp_path, model)
    estimate = evaluator.estimate()
    assert model.calls == [] and estimate["model_calls"] == 16 + 16 + 6 and estimate["max_cost_usd"] > 0  # free
    with pytest.raises(KnowledgeBaseError, match="--approver"):
        evaluator.run(" ")
    record = evaluator.run("Dona Joana")
    assert record["passed"], record["reasons"]
    assert record["metrics"]["faithfulness"] == 1.0 and record["metrics"]["answered_rate"] == 1.0 and record["controls"]["cases"] == 6
    assert record["answer_model"] != record["judge_model"] and {m for m, _ in model.calls} == {record["answer_model"], record["judge_model"]}
    assert 0 < record["cost_usd"] <= record["estimated_max_cost_usd"] and record["metrics"]["answers_with_passages_cut"] == 0
    assert "rh@empresa" not in json.dumps(model.calls)  # only masked passages leave
    assert kb.signals()["faithfulness"] == 1.0 and AnswerEvaluator(kb).current()["approved_by"] == "Dona Joana"
    questions = kb.questions()
    kb.questions_path.write_text("".join(json.dumps(q) + "\n" for q in questions[:-1]), encoding="utf-8")
    assert AnswerEvaluator(kb).current() is None


def test_invented_answers_fail(tmp_path):
    _, evaluator = evaluated(tmp_path, ScriptedModel(answer="A empresa paga bolsa de estudos integral no exterior."))
    record = evaluator.run("Dona Joana")
    assert not record["passed"] and record["metrics"]["faithfulness"] == 0.0 and len(record["to_review"]) == 16


def test_saying_i_do_not_know_does_not_buy_a_good_score(tmp_path):
    _, evaluator = evaluated(tmp_path, ScriptedModel(answer="Nao encontrei essa informacao na base."))
    record = evaluator.run("Dona Joana")
    assert not record["passed"] and record["metrics"]["answered_rate"] == 0.0 and any("answered rate" in r for r in record["reasons"])


@pytest.mark.parametrize("bad", [{"lenient": True}, {"fake_quote": True}])
def test_a_bad_judge_is_stopped_by_the_controls_before_the_paid_part(tmp_path, bad):
    model = ScriptedModel(**bad)
    _, evaluator = evaluated(tmp_path, model)
    record = evaluator.run("Dona Joana")
    assert not record["passed"] and "control" in record["reasons"][0] and record["answers"] == [] and len(model.calls) == 6


def test_api_failures_and_cut_answers_are_not_scored(tmp_path):
    _, evaluator = evaluated(tmp_path, ScriptedModel(fail="Contato sobre"))
    record = evaluator.run("Dona Joana")
    assert record["metrics"]["errors"] == 8 and record["metrics"]["faithfulness"] == 1.0 and any("errors" in r for r in record["reasons"])
    _, evaluator = evaluated(tmp_path / "b", ScriptedModel(stop="max_tokens"))
    record = evaluator.run("Dona Joana", sample=2)
    assert {a["reason"] for a in record["answers"]} == {"truncated"} and any("sample" in r for r in record["reasons"])
    assert evaluator.current() is None  # a sample never becomes the gate


def test_the_quote_must_exist_with_the_same_numbers():
    passages = ["Ferias sao de 30 dias por ano, divididas em ate tres periodos."]
    assert quote_found("ferias  sao de 30 dias por ano", passages, set(), 0.8)
    assert not quote_found("Ferias sao de 45 dias por ano, divididas em ate tres periodos", passages, set(), 0.8)
    assert not quote_found("", passages, set(), 0.8)


def test_every_retrieved_passage_fits_the_answer_budget():
    class Echo:
        provider = "anthropic"

        def complete(self, prompt, model, max_tokens, effort):
            return LlmResponse("ok [fonte: a]", model, "end_turn", {})

    passages = [("politica " * 700).strip()] * 6
    gateway = LlmGateway({"anthropic": Echo()}, root=ROOT, provider="anthropic")
    ask = {"task_type": "rag_answering", "user_message": "pergunta", "dynamic_context": passages, "sources": ["a"]}
    assert gateway.complete(LlmRequest(**ask, profile="rag_grounded"))["context_chunks_trimmed"] == 0
    assert gateway.complete(LlmRequest(**ask))["context_chunks_trimmed"] > 0  # why the profile exists


def test_the_adapter_asks_for_structured_output():
    sent = {}

    class Messages:
        def create(self, **kwargs):
            sent.update(kwargs)
            block = type("B", (), {"type": "text", "text": "{}"})()
            return type("M", (), {"content": [block], "usage": object(), "stop_reason": "end_turn"})()

    adapter = AnthropicAdapter(client=type("C", (), {"messages": Messages()})())
    adapter.complete({"messages": [], "output_schema": JUDGE_SCHEMA}, "m", 10, "high")
    assert sent["output_config"] == {"effort": "high", "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}}
    sent.clear()
    adapter.complete({"messages": [], "output_schema": {"type": "object"}}, "m", 10, None)
    assert "output_config" not in sent


def test_generated_answer_chatbot_needs_the_measurement(tmp_path):
    from scripts.synapse_lib.chatbot import ChatbotError
    from tests.test_chatbot import chatbot_project

    _, project = chatbot_project(tmp_path)
    spec = project.spec()
    spec["answerer"] = "llm"
    project.spec_path.write_text(json.dumps(spec), encoding="utf-8")
    project.gateway = LlmGateway({"anthropic": ScriptedModel()}, root=project.root, provider="anthropic")
    project.draft_conversations(force=True)
    record = project.evaluate()
    record.update(passed=True, reasons=[])  # the conversation gate has its own tests
    project._write(project.evaluation_path, record)
    with pytest.raises(ChatbotError, match="synapse_rag.py answers"):
        project.confirm("Dono")
    assert AnswerEvaluator(project.kb, project.gateway).run("Dono")["passed"]
    assert project.confirm("Dono")["answers"]["faithfulness"] == 1.0


def test_channels_are_options_chosen_per_project():
    from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer

    analyzer = BusinessSolutionAnalyzer(ROOT)
    adr = analyzer.analyze(project_goal="chatbot de atendimento ao cliente pelo WhatsApp", business_problem="fila no sac", requested_universe="chatbolt")
    channels = adr["chatbot_channels"]
    assert channels["suggested"][0] == "whatsapp" and {o["channel"] for o in channels["options"]} == {"web", "whatsapp", "teams", "email"}
    assert channels["pending_user_decisions"] == ["choose_chatbot_channel", "choose_handoff_destination"]
    assert analyzer.analyze(project_goal="prever vendas", business_problem="estoque", requested_universe="ml")["chatbot_channels"]["active"] is False


def test_cli_without_approver_only_shows_the_cost(tmp_path):
    kb, _ = evaluated(tmp_path, ScriptedModel())
    shutil.copytree(ROOT / "scripts", kb.root / "scripts", ignore=shutil.ignore_patterns("__pycache__", "crews"))
    result = subprocess.run([sys.executable, "scripts/synapse_rag.py", "answers"], cwd=kb.root, capture_output=True, text=True, check=False)
    assert result.returncode == 0 and "nada foi enviado" in result.stdout and not (kb.root / "artifacts/rag/answers.json").exists(), result.stderr
