"""RAG architectures as a ladder: reranking, corrective, HyDE, Self-RAG, agentic and the recommendation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.synapse_lib.chatbot import ChatbotProject
from scripts.synapse_lib.knowledge_base import KnowledgeBase
from scripts.synapse_lib.knowledge_base.strategies import (
    AgenticRetriever,
    HttpReranker,
    LexicalReranker,
    RagPipeline,
    build_reranker,
    knowledge_tool_handlers,
    recommend,
    support_check,
)
from tests.test_knowledge_base import knowledge_project

ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads((ROOT / "config/rag_policy.json").read_text(encoding="utf-8"))
STOP = set(POLICY["architectures"]["stopwords"])


class FakeGateway:
    def __init__(self, text: str, outcome: str = "answered") -> None:
        self.text = text
        self.outcome = outcome
        self.requests: list = []

    def complete(self, request):
        self.requests.append(request)
        return {"outcome": self.outcome, "text": self.text}


def kb_with(tmp_path: Path, **architecture) -> KnowledgeBase:
    work = knowledge_project(tmp_path)
    spec_path = work / "rag" / "rag_spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["architecture"] = {**POLICY["architectures"]["spec_defaults"], **architecture}
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    kb = KnowledgeBase(work)
    kb.index()
    kb.draft_questions()
    return kb


def test_the_catalog_knows_the_nine_architectures_and_multimodal_is_opt_in():
    arch = POLICY["architectures"]
    names = ["naive", "hybrid", "reranking", "hyde", "graph_rag", "agentic", "self_rag", "corrective", "multimodal"]
    assert all(name in arch and arch[name]["label"] for name in names)
    assert arch["hybrid"]["status"] == "default" and arch["naive"]["status"] == "not_used" and arch["multimodal"]["status"] == "available"
    assert arch["spec_defaults"]["multimodal"] is False
    assert arch["ladder"][0] == "hybrid" and arch["spec_defaults"]["rerank"] == "auto"


def test_rerankers_offline_and_by_provider():
    reranker = LexicalReranker(STOP)
    assert reranker.scores("reembolso nota fiscal", ["viagens economicas", "reembolso exige nota fiscal"]) == [0.0, 1.0]
    seen = {}

    def transport(url, payload, headers):
        seen.update(url=url, auth=headers["Authorization"], model=payload["model"])
        return {"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.1}]}

    http = build_reranker(POLICY, "cohere", STOP, transport, environ={"COHERE_API_KEY": "k-test"})
    assert isinstance(http, HttpReranker) and http.scores("q", ["a", "b"]) == [0.1, 0.9]
    assert seen["url"].endswith("/rerank") and seen["auth"] == "Bearer k-test" and seen["model"] == "rerank-v3.5"
    voyage = HttpReranker("voyage", "u", "m", "k", lambda *_: {"data": [{"index": 0, "relevance_score": 0.5}]})
    assert voyage.scores("q", ["a"]) == [0.5]
    with pytest.raises(ValueError, match="VOYAGE_API_KEY"):
        build_reranker(POLICY, "voyage", STOP, environ={})
    with pytest.raises(ValueError, match="unknown reranker"):
        build_reranker(POLICY, "magic", STOP)


def test_pipeline_reranks_below_confidence_and_corrective_retries(tmp_path):
    kb = kb_with(tmp_path, corrective=True)
    result = kb.pipeline().retrieve("por favor me diga o que a politica fala sobre reembolso de despesas", principals=None)
    steps = result.diagnostics["architecture_steps"]
    assert steps[0] == "hybrid" and "corrective" in steps and "rerank:lexical" in steps
    assert len(result.chunks) == kb.retrieval["final_top_k"] and result.sources()[0] == "knowledge/geral/reembolso.md"
    spec = kb.spec()
    spec["architecture"]["rerank"] = "off"
    spec["architecture"]["corrective"] = False
    kb.spec_path.write_text(json.dumps(spec), encoding="utf-8")
    assert kb.pipeline().retrieve("reembolso").diagnostics["architecture_steps"] == ["hybrid"]


def test_corrective_rewrite_uses_the_model_when_asked(tmp_path):
    kb = kb_with(tmp_path, corrective=True, corrective_llm=True)
    gateway = FakeGateway("reembolso despesas nota fiscal")
    pipeline = kb.pipeline(gateway=gateway)
    assert pipeline.rewrite("como funciona aquilo do dinheiro de volta?") == "reembolso despesas nota fiscal"
    assert gateway.requests[0].task_type == POLICY["architectures"]["corrective"]["task_type"]
    offline = RagPipeline(None, POLICY, {}, 6, STOP, 0.5)
    assert offline.rewrite("Qual e a regra sobre o reembolso?") == "regra reembolso"


def test_hyde_searches_with_a_hypothetical_answer(tmp_path):
    kb = kb_with(tmp_path, hyde=True)
    gateway = FakeGateway("Reembolso de despesas exige nota fiscal em ate 15 dias.")
    result = kb.pipeline(gateway=gateway).retrieve("dinheiro de volta de gastos?")
    assert "hyde" in result.diagnostics["architecture_steps"] and result.sources()[0] == "knowledge/geral/reembolso.md"
    assert gateway.requests[0].task_type == "summarization"
    failed = kb.pipeline(gateway=FakeGateway("", outcome="blocked_output")).retrieve("dinheiro de volta?")
    assert "hyde" not in failed.diagnostics["architecture_steps"]


def test_agentic_retrieval_plans_subquestions_and_serves_the_tool(tmp_path):
    kb = kb_with(tmp_path, agentic=True)
    retriever = kb.pipeline(gateway=FakeGateway("not json", outcome="blocked_output"))
    assert isinstance(retriever, AgenticRetriever)
    question = "Qual o prazo do reembolso de despesas e quantas horas de treinamento pago?"
    assert len(retriever.plan(question)) == 2
    result = retriever.retrieve(question)
    assert {"knowledge/geral/reembolso.md", "knowledge/geral/treinamento.md"} <= set(result.sources())
    assert result.diagnostics["architecture_steps"][0] == "agentic" and len(result.diagnostics["subqueries"]) == 2
    planned = kb.pipeline(gateway=FakeGateway('["prazo do reembolso", "horas de treinamento"]'))
    assert planned.plan(question) == ["prazo do reembolso", "horas de treinamento"]
    hits = knowledge_tool_handlers(retriever.retrieve)["hybrid_retrieve"]({"query": "regra de ferias"}, False)["hits"]
    assert all("knowledge/rh/" not in h["source"] for h in hits)  # the tool respects the ACL


def test_self_check_keeps_only_supported_sentences():
    passages = ["Reembolso de despesas exige nota fiscal em ate 15 dias."]
    verdict = support_check("Reembolso de despesas exige nota fiscal. A empresa paga bonus anual de natal. [fonte: x]", passages, STOP, 0.6)
    assert verdict["supported"] == ["Reembolso de despesas exige nota fiscal."] and verdict["support_rate"] == 0.5
    assert support_check("Ok.", passages, STOP, 0.6)["support_rate"] == 1.0


def test_chatbot_applies_self_rag_to_generated_answers(tmp_path):
    work = knowledge_project(tmp_path)
    kb = KnowledgeBase(work)
    spec = kb.spec()
    spec["architecture"] = {**POLICY["architectures"]["spec_defaults"], "self_check": True}
    kb.spec_path.write_text(json.dumps(spec), encoding="utf-8")
    kb.index()
    kb.draft_questions()
    kb.evaluate()
    kb.confirm("Dona")
    project = ChatbotProject(work)
    project.init()
    bot_spec = project.spec()
    bot_spec["answerer"] = "llm"
    project.spec_path.write_text(json.dumps(bot_spec), encoding="utf-8")
    project.gateway = FakeGateway("A empresa paga bonus anual de natal para todos os colaboradores.")
    bot = project.bot(queue=False)
    assert bot.ask(bot.new_session(), "O que a base diz sobre Regra de reembolso?")["route"] == "clarify"
    project.gateway = FakeGateway("Reembolso de despesas exige nota fiscal em ate 15 dias. [fonte: knowledge/geral/reembolso.md]")
    bot = project.bot(queue=False)
    assert bot.ask(bot.new_session(), "O que a base diz sobre Regra de reembolso?")["route"] == "answer"


def test_evaluation_recommends_the_next_step_of_the_ladder(tmp_path):
    kb = kb_with(tmp_path)
    (kb.corpus / "geral" / "organograma.png").write_bytes(b"\x89PNG")
    record = kb.evaluate()
    assert record["architecture"]["rerank"] == "auto" and record["architecture_steps"]["hybrid"] == len(kb.questions())
    names = [r["architecture"] for r in record["recommendations"]]
    assert "multimodal" in names and "requirements-multimodal.txt" in next(r for r in record["recommendations"] if r["architecture"] == "multimodal")["enable"]

    gates = {"mrr_min": 0.5, "recall_at_k_min": 0.85, "faithfulness_min": 0.9}
    metrics = {"low_confidence_rate": 0.5, "empty_result_rate": 0.2, "mrr": 0.4, "recall_at_k": 0.6}
    steps = [r["architecture"] for r in recommend(POLICY, metrics, gates, {"rerank": "auto"}, {"answerer": "llm"})]
    assert steps == ["reranking", "corrective", "self_rag"]
    later = recommend(POLICY, metrics, gates, {"rerank": "on", "corrective": True, "self_check": True},
                      {"multi_source_questions_rate": 0.5, "relationship_signals": True})
    assert [r["architecture"] for r in later] == ["hyde", "agentic", "graph_rag"]
    healthy = {"low_confidence_rate": 0.0, "empty_result_rate": 0.0, "mrr": 1.0, "recall_at_k": 1.0}
    assert recommend(POLICY, healthy, gates, {"rerank": "auto"}, {}) == []
