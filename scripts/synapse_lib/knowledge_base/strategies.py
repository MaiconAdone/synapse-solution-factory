"""RAG architectures applied on top of the book-based hybrid retrieval.

The catalog and the triggers live in config/rag_policy.json#architectures. Hybrid
retrieval is always the base; reranking, corrective retry, HyDE, the self-check
of answers (Self-RAG), agentic retrieval and multimodal reading (media.py) are switched on in rag/rag_spec.json
when the evaluation recommends them and the person confirms. GraphRAG is routed
by knowledge_strategy.QueryRouter.
"""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import replace
from typing import Any, Callable

from scripts.synapse_lib.rag_retrieval import RetrievalResult, RetrievedChunk, reciprocal_rank_fusion
from scripts.synapse_lib.vector_store import tokenize

Transport = Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]]


def passage_label(metadata: dict[str, Any]) -> str:
    """How a passage is cited: the file, plus the page or the time when there is one."""
    source, locator = str(metadata.get("source_id")), metadata.get("locator")
    return f"{source}, {locator}" if locator else source


def content_tokens(text: str, stopwords: set[str]) -> set[str]:
    return {t for t in tokenize(text) if t not in stopwords and len(t) > 1}


# --- reranking ------------------------------------------------------------------------------------
class LexicalReranker:
    """Offline reranker: coverage of the question terms by each passage, ties broken by the fused score."""

    name = "lexical"

    def __init__(self, stopwords: set[str]) -> None:
        self.stopwords = stopwords

    def scores(self, query: str, texts: list[str]) -> list[float]:
        wanted = content_tokens(query, self.stopwords)
        if not wanted:
            return [0.0] * len(texts)
        return [len(wanted & content_tokens(text, self.stopwords)) / len(wanted) for text in texts]


def _http_transport(url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - URL comes from the policy
        data: dict[str, Any] = json.loads(response.read().decode("utf-8"))
        return data


class HttpReranker:
    """Cohere or Voyage /rerank. The key comes only from an environment variable."""

    def __init__(self, name: str, url: str, model: str, api_key: str, transport: Transport | None = None) -> None:
        self.name = name
        self.url = url
        self.model = model
        self.api_key = api_key
        self.transport = transport or _http_transport

    def scores(self, query: str, texts: list[str]) -> list[float]:
        payload = {"model": self.model, "query": query, "documents": texts}
        data = self.transport(self.url, payload, {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"})
        results = data.get("results") or data.get("data") or []
        scores = [0.0] * len(texts)
        for item in results:
            scores[int(item["index"])] = float(item.get("relevance_score", 0.0))
        return scores


def build_reranker(policy: dict[str, Any], name: str, stopwords: set[str], transport: Transport | None = None,
                   environ: dict[str, str] | None = None) -> Any:
    import os

    settings = policy["architectures"]["reranking"]["rerankers"]
    if name not in settings:
        raise ValueError(f"unknown reranker {name}: use {', '.join(settings)}")
    config = settings[name]
    if config["kind"] == "local":
        return LexicalReranker(stopwords)
    env = environ if environ is not None else dict(os.environ)
    key = env.get(config["api_key_env"], "")
    if not key:
        raise ValueError(f"reranker {name} needs the environment variable {config['api_key_env']}")
    return HttpReranker(name, config["url"], config["model"], key, transport)


# --- answer self-check (Self-RAG) -----------------------------------------------------------------
_CITATION = re.compile(r"\[fonte:[^\]]*\]")


def support_check(answer: str, passages: list[str], stopwords: set[str], min_overlap: float) -> dict[str, Any]:
    """Keep only the sentences of an answer whose content words appear in one retrieved passage."""
    sentences = [s.strip(" -\t") for s in re.split(r"(?<=[.!?])\s+|\n+", _CITATION.sub("", answer)) if s.strip(" -\t")]
    passage_tokens = [content_tokens(p, stopwords) for p in passages]
    supported: list[str] = []
    unsupported: list[str] = []
    for sentence in sentences:
        tokens = content_tokens(sentence, stopwords)
        if len(tokens) < 3:
            continue  # connectives and short intros are not claims
        best = max((len(tokens & p) / len(tokens) for p in passage_tokens), default=0.0)
        (supported if best >= min_overlap else unsupported).append(sentence)
    claims = len(supported) + len(unsupported)
    return {"supported": supported, "unsupported": unsupported, "support_rate": round(len(supported) / claims, 4) if claims else 1.0}


# --- the pipeline -----------------------------------------------------------------------------------
class RagPipeline:
    """Hybrid retrieval plus the architectures switched on in the spec (rerank, corrective, HyDE)."""

    def __init__(self, retriever: Any, policy: dict[str, Any], settings: dict[str, Any], top_k: int,
                 stopwords: set[str], retry_below: float, reranker: Any = None, gateway: Any = None) -> None:
        self.retriever = retriever
        self.retry_below = retry_below
        self.arch = policy["architectures"]
        self.settings = settings
        self.top_k = top_k
        self.stopwords = stopwords
        self.reranker = reranker
        self.gateway = gateway

    @staticmethod
    def confidence(result: RetrievalResult) -> float:
        return float(result.diagnostics.get("dense_top_score", 0.0))

    def _llm(self, task: str, message: str, context: list[str] | None = None) -> str | None:
        if self.gateway is None:
            return None
        from scripts.synapse_lib.llm_gateway import LlmRequest

        spec = self.arch[task]
        result = self.gateway.complete(LlmRequest(task_type=spec["task_type"], user_message=message, stable_context=spec["instruction"],
                                                  dynamic_context=context or [], agent_id="rag-pipeline", prompt_id=f"rag_{task}"))
        text = str(result.get("text") or "").strip()
        return text if result.get("outcome") == "answered" and text else None

    def rewrite(self, query: str) -> str:
        """Corrective rewrite: the model when available, else the content words of the question."""
        rewritten = self._llm("corrective", query) if self.settings.get("corrective_llm") else None
        return rewritten or " ".join(t for t in tokenize(query) if t not in self.stopwords)

    def _search(self, query: str, principals: set[str] | None, k: int) -> RetrievalResult:
        result: RetrievalResult = self.retriever.retrieve(query, k=k, principals=principals)
        return result

    def _rerank(self, query: str, result: RetrievalResult) -> RetrievalResult:
        scores = self.reranker.scores(query, [c.text for c in result.chunks])
        order = sorted(range(len(result.chunks)), key=lambda i: (-scores[i], -result.chunks[i].fused_score))
        chunks = [result.chunks[i] for i in order]
        return replace(result, chunks=chunks, diagnostics={**result.diagnostics, "rerank_scores": [round(scores[i], 4) for i in order]})

    def retrieve(self, query: str, principals: set[str] | None = None, k: int | None = None) -> RetrievalResult:
        steps: list[str] = ["hybrid"]
        search = query
        if self.settings.get("hyde"):
            hypothetical = self._llm("hyde", query)
            if hypothetical:
                search = f"{query}\n{hypothetical}"
                steps.append("hyde")
        rerank_mode = self.settings.get("rerank", "auto")
        candidates = int(self.arch["reranking"]["candidates"]) if rerank_mode != "off" and self.reranker else self.top_k
        result = self._search(search, principals, candidates)
        if self.settings.get("corrective") and (not result.chunks or self.confidence(result) < self.retry_below):
            retry = self._search(self.rewrite(query), principals, candidates)
            steps.append("corrective")
            if self.confidence(retry) > self.confidence(result) or not result.chunks:
                result = retry
                steps.append("corrective_kept")
        if self.reranker and result.chunks and (rerank_mode == "on" or (rerank_mode == "auto" and result.low_confidence)):
            result = self._rerank(query, result)
            steps.append(f"rerank:{self.reranker.name}")
        return replace(result, chunks=result.chunks[: self.top_k], diagnostics={**result.diagnostics, "architecture_steps": steps})


# --- agentic retrieval ------------------------------------------------------------------------------
class AgenticRetriever:
    """Plans sub-questions, retrieves each through the pipeline and fuses the results (bounded steps)."""

    def __init__(self, pipeline: RagPipeline, max_steps: int, rrf_k: int = 60) -> None:
        self.pipeline = pipeline
        self.max_steps = max_steps
        self.rrf_k = rrf_k

    def plan(self, question: str) -> list[str]:
        planned = self.pipeline._llm("agentic", question)
        parts: list[str] = []
        if planned:
            try:
                parts = [str(p) for p in json.loads(planned) if str(p).strip()]
            except (ValueError, TypeError):
                parts = [line.strip("-* ") for line in planned.splitlines() if line.strip("-* ")]
        if not parts:
            pieces = re.split(r"\?|;|\b(?:e tambem|alem disso|and also)\b|\s+e\s+(?=(?:qual|quais|quando|como|onde|quem|o que|quant\w*|what|how|when|where|who)\b)", question, flags=re.I)
            parts = [p.strip(" ,.") for p in pieces if len(content_tokens(p or "", self.pipeline.stopwords)) >= 2]
        return (parts or [question])[: self.max_steps]

    def retrieve(self, question: str, principals: set[str] | None = None, k: int | None = None) -> RetrievalResult:
        subqueries = self.plan(question)
        results = [self.pipeline.retrieve(q, principals) for q in subqueries]
        if len(results) == 1:
            single = results[0]
            return replace(single, diagnostics={**single.diagnostics, "subqueries": subqueries})
        by_id: dict[str, RetrievedChunk] = {}
        for result in results:
            for chunk in result.chunks:
                by_id.setdefault(chunk.id, chunk)
        fused = reciprocal_rank_fusion([[c.id for c in r.chunks] for r in results], k=self.rrf_k)
        chunks = [replace(by_id[doc_id], fused_score=score) for doc_id, score in fused][: self.pipeline.top_k]
        best = max(results, key=self.pipeline.confidence)
        return replace(best, query=question, chunks=chunks,
                       low_confidence=all(r.low_confidence for r in results),
                       diagnostics={**best.diagnostics, "dense_top_score": min(self.pipeline.confidence(r) for r in results),
                                    "subqueries": subqueries, "architecture_steps": ["agentic", *best.diagnostics.get("architecture_steps", [])]})


def knowledge_tool_handlers(retrieve: Callable[[str, set[str] | None], RetrievalResult]) -> dict[str, Callable[[dict[str, Any], bool], dict[str, Any]]]:
    """Handlers for the MCP tool gateway: hybrid_retrieve over the approved knowledge base (read only)."""

    def hybrid_retrieve(args: dict[str, Any], simulate: bool) -> dict[str, Any]:
        result = retrieve(str(args["query"]), set(args.get("principals") or []) or None)
        return {"index_version": result.index_version, "low_confidence": result.low_confidence,
                "hits": [{"source": c.metadata.get("source_id"), "where": passage_label(c.metadata), "text": c.text[:800]} for c in result.chunks]}

    return {"hybrid_retrieve": hybrid_retrieve}


# --- recommendation (the ladder) --------------------------------------------------------------------
def recommend(policy: dict[str, Any], metrics: dict[str, Any], gates: dict[str, Any], settings: dict[str, Any],
              signals: dict[str, Any]) -> list[dict[str, Any]]:
    """Next architectures the measurements justify; the person confirms them in the chat."""
    arch = policy["architectures"]
    out: list[dict[str, Any]] = []

    def add(name: str, reason: str) -> None:
        out.append({"architecture": name, "label": arch[name]["label"], "reason": reason, "enable": arch[name].get("enable", "")})

    low, empty = float(metrics.get("low_confidence_rate", 0)), float(metrics.get("empty_result_rate", 0))
    rerank = arch["reranking"]["trigger"]
    if settings.get("rerank", "auto") != "on" and (low > rerank["low_confidence_rate_above"] or metrics.get("mrr", 1) < gates.get("mrr_min", 0)):
        add("reranking", f"baixa confianca em {low:.0%} das perguntas ou MRR {metrics.get('mrr')} abaixo do gate")
    corrective = arch["corrective"]["trigger"]
    if not settings.get("corrective") and (empty > corrective["empty_result_rate_above"] or low > corrective["low_confidence_rate_above"]):
        add("corrective", f"buscas vazias {empty:.0%} / baixa confianca {low:.0%}")
    recall_gate = float(gates.get("recall_at_k_min", 0))
    if not settings.get("hyde") and settings.get("corrective") and metrics.get("recall_at_k", 1) < recall_gate:
        add("hyde", f"recall {metrics.get('recall_at_k')} abaixo de {recall_gate} mesmo com corrective (vocabulario diferente do documento)")
    multi = signals.get("multi_source_questions_rate", 0)
    if not settings.get("agentic") and multi > arch["agentic"]["trigger"]["multi_source_questions_rate_above"]:
        add("agentic", f"{multi:.0%} das perguntas precisam de mais de uma fonte")
    faithfulness = signals.get("faithfulness")
    if not settings.get("self_check") and (signals.get("answerer") == "llm") and (faithfulness is None or faithfulness < float(gates.get("faithfulness_min", 0.9))):
        add("self_rag", "respostas geradas sem fidelidade medida ou abaixo do gate")
    if signals.get("relationship_signals"):
        add("graph_rag", "perguntas de relacao entre entidades (knowledge_graph_policy.json)")
    if signals.get("non_text_files") and not settings.get("multimodal"):
        out.append({"architecture": "multimodal", "label": arch["multimodal"]["label"], "reason": f"{signals['non_text_files']} arquivo(s) de imagem/audio ou PDF escaneado",
                    "enable": arch["multimodal"]["enable"]})
    return out
