"""Faithfulness of the generated answers, measured with the real model (config/rag_policy.json#answer_evaluation).

golden questions -> the product's own retrieval and LlmAnswerer -> a judge (another
model) splits each answer into claims and quotes the passage that supports each one.

What keeps the number honest:
- the judge is checked first on controls built from the corpus (a sentence copied from
  a passage must be supported; the same sentence with a changed number, or an invented
  one, must not). A judge that misses a control stops the run before the paid part;
- a claim only counts as supported when its quote really is in the passages the model saw;
- unanswered questions do not raise the score: the answered rate has its own gate;
- API failures are reported apart and never count as a wrong or right answer.

It sends masked passages to an external provider and costs money: `estimate` is free
and `run` needs the approver's name.
"""

from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from scripts.synapse_lib.knowledge_base.documents import KnowledgeBaseError, redact
from scripts.synapse_lib.knowledge_base.service import KnowledgeBase, _now, _sha
from scripts.synapse_lib.knowledge_base.strategies import content_tokens, passage_label
from scripts.synapse_lib.llm_gateway import LlmRequest, ModelRouter, estimate_tokens

VERDICTS = ("supported", "contradicted", "not_found")
JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["abstained", "claims"],
    "properties": {
        "abstained": {"type": "boolean"},
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["claim", "quote", "verdict"],
                "properties": {"claim": {"type": "string"}, "quote": {"type": "string"}, "verdict": {"type": "string", "enum": list(VERDICTS)}},
            },
        },
    },
}
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+|#+\s")  # chunks keep headings inline


def _flat(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def quote_found(quote: str, passages: list[str], stopwords: set[str], min_overlap: float) -> bool:
    """The judge's evidence must exist: literal text, or nearly all its words in one passage."""
    flat = _flat(quote)
    if not flat:
        return False
    if any(flat in _flat(p) for p in passages):
        return True
    numbers = set(re.findall(r"\d+", quote))
    tokens = content_tokens(quote, stopwords)
    return bool(tokens) and any(numbers <= set(re.findall(r"\d+", p)) and len(tokens & content_tokens(p, stopwords)) / len(tokens) >= min_overlap
                                for p in passages)


class AnswerEvaluator:
    def __init__(self, kb: KnowledgeBase, gateway: Any = None) -> None:
        self.kb = kb
        self.policy = kb.policy["answer_evaluation"]
        self.gateway = gateway
        self.path = kb.root / self.policy["output"]
        self.chatbot_spec = kb.root / "chatbot" / "chatbot_spec.json"

    # --- what is being measured --------------------------------------------------------------
    def _answerer(self, gateway: Any) -> Any:
        """The project's own answerer: the chatbot's when there is one, else the RAG prompt."""
        if self.chatbot_spec.exists():
            from scripts.synapse_lib.chatbot.service import ChatbotProject

            return ChatbotProject(self.kb.root, gateway=gateway).llm_answerer(gateway)
        from scripts.synapse_lib.chatbot.engine import LlmAnswerer

        answers = self.policy["answers"]
        path = self.kb.root / answers["prompt"]
        base = path.read_text(encoding="utf-8-sig") if path.exists() else "Responda so com o contexto recuperado."
        self_rag = self.kb.policy["architectures"]["self_rag"]
        return LlmAnswerer(gateway, f"{base}\n\nCite cada fonte copiando a marca do trecho: [fonte: ...].", answers["task_type"], self.kb.answer_checker(),
                           float(self_rag["min_support_rate"]), profile=answers["profile"])

    def _routes(self, answerer: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        router = ModelRouter(self.kb.root)
        settings = router.providers["llm_gateway"]
        provider = getattr(self.gateway, "provider", None) or os.getenv(settings["default_provider_env"]) or settings["default_provider"]
        judge = self.policy["judge"]
        return router.route(provider, answerer.task_type, answerer.profile), router.route(provider, judge["task_type"], judge["profile"])

    def _identity(self, answerer: Any) -> dict[str, Any]:
        answer_route, judge_route = self._routes(answerer)
        return {"index_version": self.kb.latest(), "spec_hash": self.kb.spec_hash(), "questions_hash": self.kb.questions_hash(),
                "answer_model": answer_route["model"], "judge_model": judge_route["model"],
                "setup_hash": _sha([answerer.stable_context, answer_route, judge_route, self.policy["judge"], self.kb.architecture()])}

    def current(self) -> dict[str, Any] | None:
        """The last full measurement, only while index, questions, prompt and models are the same."""
        record = self.kb._read(self.path)
        if not record or record.get("sampled") or not self.kb.spec_path.exists():
            return None
        return record if all(record.get(k) == v for k, v in self._identity(self._answerer(None)).items()) else None

    # --- cost ----------------------------------------------------------------------------------
    def _questions(self, sample: int) -> list[dict[str, Any]]:
        if self.kb.evaluation() is None or not self.kb.evaluation()["passed"]:  # type: ignore[index]
            raise KnowledgeBaseError("the retrieval evaluation must pass first (it is free): run evaluate")
        questions = self.kb.questions()
        return questions[:sample] if sample > 0 else questions

    def estimate(self, sample: int = 0) -> dict[str, Any]:
        """Highest expected cost, from the passages of each question and every output at its limit. No model call."""
        questions = self._questions(sample)
        answerer = self._answerer(None)
        answer_route, judge_route = self._routes(answerer)
        prices = ModelRouter(self.kb.root).providers["llm_gateway"]["pricing_usd_per_million_tokens"]
        judge = self.policy["judge"]
        answer_out = min(1024, answer_route["token_budget"] // 2)
        settings = self.kb.architecture()
        uses_model = [flag for flag in ("hyde", "corrective_llm", "agentic") if settings.get(flag)]
        if uses_model:  # retrieving would already call the model: assume full budgets
            contexts = [answer_route["token_budget"] - answer_out] * len(questions)
        else:
            pipeline, principals = self._retrieval()
            contexts = [min(answer_route["token_budget"] - answer_out,
                            sum(estimate_tokens(c.text) for c in pipeline.retrieve(q["question"], principals=principals).chunks)) for q in questions]
        controls = 2 * min(int(self.policy["controls"]["questions"]), len(questions))
        margin = float(self.policy["token_margin"])
        fixed_answer, fixed_judge = estimate_tokens(answerer.stable_context), estimate_tokens(judge["instruction"])
        answer_in = sum(contexts) + fixed_answer * len(questions)
        judge_calls = len(questions) + controls
        judge_in = sum(contexts) + max(contexts, default=0) * controls + (fixed_judge + answer_out) * judge_calls

        def cost(model: str, tokens_in: int, tokens_out: int) -> float | None:
            price = prices.get(model)
            return (tokens_in * margin * price["input"] + tokens_out * price["output"]) / 1e6 if price else None

        parts = [cost(answer_route["model"], answer_in, answer_out * len(questions)),
                 cost(judge_route["model"], judge_in, int(judge["max_output_tokens"]) * judge_calls)]
        return {"questions": len(questions), "answer_model": answer_route["model"], "judge_model": judge_route["model"],
                "model_calls": len(questions) + judge_calls,
                "max_cost_usd": None if None in parts else round(sum(p for p in parts if p), 2),
                "sends_to_provider": f"{answer_route['provider']}: masked passages, questions and answers",
                "not_included": [f"model calls of {flag}" for flag in uses_model]}

    # --- run -------------------------------------------------------------------------------------
    def _retrieval(self) -> tuple[Any, set[str]]:
        version = self.kb.latest()
        chunks, _ = self.kb._load_raw(str(version))
        return self.kb.pipeline(version, gateway=self.gateway), {p for c in chunks for p in (c.metadata.get("permissions") or [])}

    def judge(self, question: str, answer: str, passages: list[str]) -> dict[str, Any]:
        spec = self.policy["judge"]
        result = self.gateway.complete(LlmRequest(
            task_type=spec["task_type"], profile=spec["profile"], stable_context=spec["instruction"], dynamic_context=passages,
            user_message=f"<question>\n{question}\n</question>\n<answer>\n{answer}\n</answer>", agent_id="faithfulness-judge",
            prompt_id="faithfulness_judge", max_output_tokens=int(spec["max_output_tokens"]), output_schema=JUDGE_SCHEMA))
        if result.get("outcome") != "answered" or result.get("context_chunks_trimmed"):
            raise KnowledgeBaseError(f"judge gave no usable verdict ({result.get('outcome')}, passages cut: {result.get('context_chunks_trimmed', 0)})")
        verdict = json.loads(result["text"])
        stopwords, overlap = self.kb.stopwords(), float(self.policy["min_quote_overlap"])
        claims = []
        for claim in verdict["claims"]:
            status = claim.get("verdict") if claim.get("verdict") in VERDICTS else "not_found"
            if status == "supported" and not quote_found(str(claim.get("quote", "")), passages, stopwords, overlap):
                status = "quote_not_in_passages"
            claims.append({"claim": claim.get("claim"), "verdict": status, "quote": claim.get("quote")})
        supported = sum(c["verdict"] == "supported" for c in claims)
        return {"abstained": bool(verdict["abstained"]) or not claims, "claims": claims,
                "faithfulness": round(supported / len(claims), 4) if claims else None}

    def _controls(self, questions: list[dict[str, Any]], pipeline: Any, principals: set[str]) -> dict[str, Any]:
        """Known-good and known-bad answers: the judge must tell them apart before it measures anything."""
        rows: list[dict[str, Any]] = []
        invented = self.policy["controls"]["invented_claim"]
        for q in questions:
            if len(rows) >= 2 * int(self.policy["controls"]["questions"]):
                break
            passages = [c.text for c in pipeline.retrieve(q["question"], principals=principals).chunks]
            joined = " ".join(passages)
            sentences = [s.strip(" -#\t") for p in passages for s in SENTENCE.split(p)]
            sentences = [s for s in sentences if s.endswith((".", "!")) and len(content_tokens(s, self.kb.stopwords())) >= 4]
            good = next((s for s in sentences if re.search(r"\d", s)), sentences[0] if sentences else None)
            if good is None:
                continue
            bad = invented
            number = re.search(r"\d+", good)
            if number:
                changed = int(number.group()) + 7
                while str(changed) in joined:
                    changed += 7
                bad = good[: number.start()] + str(changed) + good[number.end():]
            for text, expected in ((good, True), (bad, False)):
                verdict = self.judge(q["question"], text, passages)
                rows.append({"question": q.get("id"), "answer": text, "should_be_supported": expected,
                             "ok": (verdict["faithfulness"] == 1.0) if expected else (verdict["faithfulness"] or 0.0) < 1.0, "claims": verdict["claims"]})
        return {"cases": len(rows), "passed": bool(rows) and all(r["ok"] for r in rows), "failed": [r for r in rows if not r["ok"]]}

    def _case(self, q: dict[str, Any], answerer: Any, pipeline: Any, principals: set[str]) -> dict[str, Any]:
        row: dict[str, Any] = {"id": q.get("id"), "question": q["question"]}
        try:
            result = pipeline.retrieve(q["question"], principals=principals)
            hits = [{"source": c.metadata.get("source_id"), "label": passage_label(c.metadata), "text": c.text, "score": c.fused_score} for c in result.chunks]
            if not hits:
                return {**row, "status": "not_answered", "reason": "no passage found"}
            answer = answerer.answer(q["question"], hits)
            row.update({"answer": answer["text"], "sources": answer["sources"], "passages_retrieved": len(hits),
                        "passages_sent": answer.get("passages_sent", len(hits))})
            if answer["outcome"] != "answered":
                return {**row, "status": "not_answered", "reason": answer.get("gateway_outcome") or answer["outcome"]}
            verdict = self.judge(q["question"], answer["text"], [h["text"] for h in hits[: row["passages_sent"]]])
            row.update(verdict)
            if verdict["abstained"]:
                return {**row, "status": "not_answered", "reason": "the answer says the base does not have it"}
            return {**row, "status": "judged", "cites_expected_source": bool(set(answer["sources"]) & set(q.get("relevant_sources") or []))}
        except Exception as error:  # noqa: BLE001 - provider and parsing failures are data here, never a score
            return {**row, "status": "error", "reason": f"{type(error).__name__}: {redact(str(error))[0][:200]}"}

    def run(self, approver: str, sample: int = 0) -> dict[str, Any]:
        approver = (approver or "").strip()
        if not approver:
            raise KnowledgeBaseError("answers needs --approver: it sends masked passages to the model provider and costs money")
        questions = self._questions(sample)
        estimate = self.estimate(sample)
        try:
            self.gateway = self.gateway or self.kb.model_gateway()
            pipeline, principals = self._retrieval()
            answerer = self._answerer(self.gateway)
            controls = self._controls(questions, pipeline, principals)
        except ImportError as error:
            raise KnowledgeBaseError("the anthropic SDK is not installed: pip install -r requirements-llm.txt") from error
        except KnowledgeBaseError:
            raise
        except Exception as error:  # noqa: BLE001 - authentication, credit or network, before the paid part
            raise KnowledgeBaseError(f"the model did not answer ({type(error).__name__}: {redact(str(error))[0][:200]}); "
                                     "check the credentials (ANTHROPIC_API_KEY or ant auth login) and the account credits") from error
        rows: list[dict[str, Any]] = []
        if controls["passed"]:
            with ThreadPoolExecutor(max_workers=int(self.policy["parallel_calls"])) as pool:
                rows = list(pool.map(lambda q: self._case(q, answerer, pipeline, principals), questions))
        record = self._record(rows, controls, questions, bool(0 < sample < len(self.kb.questions())))
        record.update({**self._identity(answerer), "approved_by": approver, "estimated_max_cost_usd": estimate["max_cost_usd"]})
        trace = getattr(self.gateway, "trace", [])
        costs = [event.get("estimated_cost_usd") for event in trace]
        record["cost_usd"] = round(sum(c for c in costs if c), 4) if costs and None not in costs else None
        if trace:
            self.gateway.export_trace()
        self.kb._write(self.path, record)
        return record

    def _record(self, rows: list[dict[str, Any]], controls: dict[str, Any], questions: list[dict[str, Any]], sampled: bool) -> dict[str, Any]:
        judged = [r for r in rows if r["status"] == "judged"]
        errors = [r for r in rows if r["status"] == "error"]
        valid = len(rows) - len(errors)
        cut = sum(r.get("passages_sent", 0) < r.get("passages_retrieved", 0) for r in rows)
        metrics = {
            "questions": len(questions), "judged": len(judged), "errors": len(errors),
            "faithfulness": round(sum(r["faithfulness"] for r in judged) / len(judged), 4) if judged else None,
            "answered_rate": round(len(judged) / valid, 4) if valid else 0.0,
            "expected_source_cited_rate": round(sum(r["cites_expected_source"] for r in judged) / len(judged), 4) if judged else None,
            "claims": sum(len(r["claims"]) for r in judged),
            "contradicted_claims": sum(c["verdict"] == "contradicted" for r in judged for c in r["claims"]),
            "answers_with_passages_cut": cut,
        }
        gates = {k: float(self.kb.gates[k]) for k in ("faithfulness_min", "answered_rate_min")}
        minimum = int(self.kb.policy["questions"]["min_questions"])
        reasons = []
        if not controls["passed"]:
            reasons.append("the judge failed the control answers: the measurement was not made")
        else:
            if metrics["faithfulness"] is None or metrics["faithfulness"] < gates["faithfulness_min"]:
                reasons.append(f"faithfulness {metrics['faithfulness']} < {gates['faithfulness_min']}")
            if metrics["answered_rate"] < gates["answered_rate_min"]:
                reasons.append(f"answered rate {metrics['answered_rate']} < {gates['answered_rate_min']}")
            if len(errors) > float(self.policy["max_error_rate"]) * len(rows):
                reasons.append(f"{len(errors)} question(s) without a result because of errors: run again")
        if len(questions) < minimum:
            reasons.append(f"{len(questions)} golden questions; the minimum is {minimum}")
        if sampled:
            reasons.append("sample only: run every question to use it as a gate")
        return {"schema": "synapse-answer-evaluation.v1", "evaluated_at": _now().isoformat(), "sampled": sampled, "gates": gates,
                "metrics": metrics, "passed": not reasons, "reasons": reasons, "controls": controls,
                "to_review": [r["id"] for r in sorted(judged, key=lambda r: r["faithfulness"]) if r["faithfulness"] < 1.0], "answers": rows}
