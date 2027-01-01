"""Conversation engine of the project chatbot.

Every message is routed in the order of config/chatbot_policy.json: injection,
request for a human, sensitive topic or personal data (all hand off to a person),
out-of-scope topic, a question about the approved numbers (when the project enabled
them and the caller may see them), then retrieval confidence on the approved knowledge base
(clarify, or hand off after repeated failures) and finally an answer that cites
its sources. Sessions keep the last turns and summarize older ones; everything
stored or queued is masked.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

from scripts.synapse_lib.guardrails_runtime import find_pii, find_secrets
from scripts.synapse_lib.knowledge_base import redact
from scripts.synapse_lib.knowledge_base.strategies import content_tokens, passage_label


class ChatbotError(ValueError):
    """Invalid chatbot configuration or state."""


def fold(text: str) -> str:
    """Lower case without accents, for pattern matching."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


@dataclass
class Session:
    id: str
    started: float
    last_seen: float
    turns: list[dict[str, Any]] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)
    failures: int = 0
    pending: str | None = None
    handed_off: bool = False
    last_sources: list[str] = field(default_factory=list)
    routes: dict[str, int] = field(default_factory=dict)
    number_focus: dict[str, Any] | None = None  # what the last approved number was about, never its value


class Answerer(Protocol):
    name: str

    def answer(self, question: str, hits: list[dict[str, Any]]) -> dict[str, Any]: ...


class ExtractiveAnswerer:
    """Offline answer: the section of the top passages that speaks of the question, with its source (no model call)."""

    name = "extractive"

    def __init__(self, intro: str, passages: int = 2, stopwords: set[str] | None = None, max_chars: int = 500) -> None:
        self.intro = intro
        self.passages = passages
        self.stopwords = stopwords or set()
        self.max_chars = max_chars

    def answer(self, question: str, hits: list[dict[str, Any]]) -> dict[str, Any]:
        wanted = self._words(question)
        found = [(hit, *max(((len(wanted & self._words(f"{title} {body}")), title, body) for title, body in sections(hit["text"])),
                            key=lambda item: (item[0], len(wanted & self._words(item[1]))))) for hit in hits[: self.passages]]  # a tie goes to the heading
        # the first passage always stays; the next ones only when they say at least as much about the question
        chosen = [item for index, item in enumerate(found) if index == 0 or item[1] >= found[0][1]]
        lines = [self.intro] + [f"- {f'{title}: ' if title else ''}{shorten(body, self.max_chars)} [fonte: {hit.get('label') or hit['source']}]"
                                for hit, _shared, title, body in chosen]
        return {"outcome": "answered", "text": "\n".join(lines), "sources": [item[0]["source"] for item in chosen]}

    def _words(self, text: str) -> set[str]:
        """Word beginnings without accents, so atendem finds atendidos."""
        return {fold(token)[:5] for token in content_tokens(text, self.stopwords)}


def sections(text: str) -> list[tuple[str, str]]:
    """(heading, text) of a passage; a passage without headings is one section."""
    parts = re.split(r"(?m)^#{1,6}[ \t]+(.+?)[ \t]*$", text)
    pairs = [("", parts[0]), *zip(parts[1::2], parts[2::2], strict=True)]
    found = [(title.strip(), " ".join(body.split())) for title, body in pairs if body.strip()]
    return found or [("", " ".join(text.split()))]


def shorten(text: str, limit: int) -> str:
    """Cut at the end of a sentence, or of a word, never in the middle of one."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[: end + 1] if end > limit // 3 else cut.rsplit(" ", 1)[0] + "..."


class LlmAnswerer:
    """Generated answer through the LlmGateway (guardrails, budget, cache and trace)."""

    name = "llm"

    def __init__(self, gateway: Any, stable_context: str, task_type: str,
                 checker: Callable[[str, list[str]], dict[str, Any]] | None = None, min_support: float = 0.0,
                 profile: str | None = None) -> None:
        self.gateway = gateway
        self.stable_context = stable_context
        self.task_type = task_type
        self.checker = checker
        self.min_support = min_support
        self.profile = profile

    def answer(self, question: str, hits: list[dict[str, Any]]) -> dict[str, Any]:
        from scripts.synapse_lib.llm_gateway import LlmRequest

        sources = [h["source"] for h in hits]
        result = self.gateway.complete(LlmRequest(
            task_type=self.task_type, user_message=question, stable_context=self.stable_context,
            dynamic_context=[f"[fonte: {h.get('label') or h['source']}]\n{h['text']}" for h in hits], agent_id="project-chatbot",
            prompt_id="chatbot_assistant", sources=sources, profile=self.profile))
        # The gateway drops the last passages when the budget is short: cite and check only what the model saw.
        hits = hits[: len(hits) - int(result.get("context_chunks_trimmed") or 0)]
        sources = [h["source"] for h in hits]
        outcome = {"answered": "answered", "needs_clarification": "clarify"}.get(result.get("outcome", ""), "blocked")
        text = str(result.get("text", ""))
        cited = [s for s in sources if s in text]
        answer = {"outcome": outcome, "text": text, "sources": cited or sources, "gateway_outcome": result.get("outcome"),
                  "passages_sent": len(hits)}
        if outcome == "answered" and self.checker is not None:
            verdict = self.checker(text, [h["text"] for h in hits])
            for sentence in verdict["unsupported"]:
                text = text.replace(sentence, "").strip()
            answer.update({"text": text, "support_rate": verdict["support_rate"], "architecture": "self_rag"})
            if verdict["support_rate"] < self.min_support or not text:
                answer["outcome"] = "clarify"
        return answer


def _singular(text: str) -> str:
    """Drops the final s of each word, so "vagas de emprego" also covers "vaga de emprego"."""
    return re.sub(r"(?<=\w{3})s\b", "", text)


class Chatbot:
    def __init__(self, policy: dict[str, Any], spec: dict[str, Any], retriever: Any, top_k: int, clarify_below: float,
                 injection_patterns: list[str], answerer: Answerer, queue_dir: Path | None = None,
                 principals: set[str] | None = None, clock: Callable[[], float] = time.time,
                 min_shared_words: int = 0, stopwords: set[str] | None = None, numbers: Any = None) -> None:
        self.policy = policy
        self.numbers = numbers
        self.number_principals = set((spec.get("numbers") or {}).get("allowed_principals", []))
        self.min_shared_words = min_shared_words
        self.stopwords = stopwords or set()
        self.spec = spec
        self.retriever = retriever
        self.top_k = top_k
        self.clarify_below = clarify_below
        self.answerer = answerer
        self.queue_dir = queue_dir
        self.principals = principals
        self.clock = clock
        self.outbox: list[dict[str, Any]] = []
        handoff = policy["handoff"]
        self.injection = [fold(p) for p in injection_patterns]
        self.human = [fold(p) for p in handoff["human_request_patterns"]]
        self.sensitive = [fold(p) for p in [*handoff["sensitive_topics"], *spec.get("sensitive_topics", [])]]
        self.out_of_scope = [_singular(fold(p)) for p in spec.get("out_of_scope_topics", [])]
        self.max_failures = int(policy["fallback"]["max_consecutive_failures"])
        self.max_turns = int(policy["session"]["max_turns_in_context"])
        self.timeout = float(policy["session"]["timeout_minutes"]) * 60
        self.messages = policy["messages"]

    # --- sessions ---------------------------------------------------------------------------------
    def new_session(self) -> Session:
        now = self.clock()
        return Session(id=uuid.uuid4().hex[:12], started=now, last_seen=now)

    def _remember(self, session: Session, role: str, text: str, route: str | None = None) -> None:
        session.turns.append({"role": role, "text": redact(text)[0], **({"route": route} if route else {})})
        while len(session.turns) > 2 * self.max_turns:
            old = session.turns.pop(0)
            if old["role"] == "user":
                session.summary.append(old["text"][:120])

    # --- routing ----------------------------------------------------------------------------------
    def _trigger(self, text: str) -> str | None:
        folded = fold(text)
        if any(p in folded for p in self.injection):
            return "injection"
        if any(p in folded for p in self.human):
            return "human_requested"
        if (self.policy["handoff"].get("pii_detected_hands_off") and (find_pii(text) or find_secrets(text))) or any(p in folded for p in self.sensitive):
            return "sensitive"
        return None

    def ask(self, session: Session, text: str) -> dict[str, Any]:
        started = time.perf_counter()
        restarted = False
        if self.clock() - session.last_seen > self.timeout:
            fresh = self.new_session()
            session.__dict__.update(fresh.__dict__)
            restarted = True
        session.last_seen = self.clock()
        self._remember(session, "user", text)
        reply = self._route(session, text)
        if session.number_focus and reply["route"] != "number":
            session.number_focus = {}  # another subject: the next short question about numbers is asked back
        reply["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        reply["session_id"] = session.id
        reply["session_restarted"] = restarted
        session.routes[reply["route"]] = session.routes.get(reply["route"], 0) + 1
        self._remember(session, "assistant", reply["text"], reply["route"])
        return reply

    def _route(self, session: Session, text: str) -> dict[str, Any]:
        if session.handed_off:
            return {"route": "handoff", "reason": "already_handed_off", "text": self.messages["waiting"], "sources": []}
        trigger = self._trigger(text)
        if trigger:
            return self._handoff(session, trigger)
        if any(p in _singular(fold(text)) for p in self.out_of_scope):
            session.failures, session.pending = 0, None
            return {"route": "out_of_scope", "reason": "out_of_scope_topic", "text": self.messages["out_of_scope"], "sources": []}
        number = self._number(session, text) if self.numbers is not None else None
        if number:
            return number
        query = redact(f"{session.pending} {text}" if session.pending else text)[0]
        result = self.retriever.retrieve(query, k=self.top_k, principals=self.principals)
        confidence = float(result.diagnostics.get("dense_top_score", 0.0))
        if not result.chunks or confidence < self.clarify_below:
            return self._failure(session, text, confidence)
        if self.min_shared_words and not self._shares_words(query, [c.text for c in result.chunks]):
            return self._failure(session, text, confidence)
        hits = [{"source": c.metadata.get("source_id"), "label": passage_label(c.metadata), "text": c.text, "score": c.fused_score} for c in result.chunks]
        answered = self.answerer.answer(query, hits)
        if answered["outcome"] == "clarify":
            return self._failure(session, text, confidence)
        if answered["outcome"] != "answered":
            return self._handoff(session, "blocked_output")
        session.failures, session.pending, session.last_sources = 0, None, answered["sources"]
        return {"route": "answer", "reason": "grounded", "text": answered["text"], "sources": answered["sources"],
                "confidence": round(confidence, 4), "index_version": result.index_version}

    def _number(self, session: Session, text: str) -> dict[str, Any] | None:
        """Answer with the approved numbers; a caller without permission is not told that they exist."""
        if not self.number_principals & (self.principals or set()):
            if not self.numbers.about_numbers(text, session.number_focus):
                return None
            session.failures, session.pending, session.number_focus = 0, None, {}
            return {"route": "out_of_scope", "reason": "numbers_not_allowed", "text": self.messages["out_of_scope"], "sources": []}
        found, session.number_focus = self.numbers.ask(text, session.number_focus)
        if found is None:
            return None
        session.failures, session.pending = 0, None
        if found["sources"]:
            session.last_sources = found["sources"]
        return {"route": "number", "reason": f"number_{found['status']}", "text": found["text"], "sources": found["sources"], "numbers": found["numbers"]}

    def _shares_words(self, query: str, passages: list[str]) -> bool:
        words = content_tokens(query, self.stopwords)
        found = set().union(*(content_tokens(p, self.stopwords) for p in passages))
        return len(words & found) >= self.min_shared_words

    def _failure(self, session: Session, text: str, confidence: float) -> dict[str, Any]:
        session.failures += 1
        if session.failures >= self.max_failures:
            reply = self._handoff(session, "fallback")
        else:
            session.pending = redact(text)[0]
            reply = {"route": "clarify", "reason": "low_confidence", "text": self.messages["clarify"], "sources": []}
        reply["confidence"] = round(confidence, 4)
        return reply

    def _handoff(self, session: Session, reason: str) -> dict[str, Any]:
        session.handed_off = True
        package: dict[str, Any] = {
            "id": uuid.uuid4().hex[:12],
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "session_id": session.id,
            "reason": reason,
            "last_route": session.turns[-2]["route"] if len(session.turns) >= 2 and "route" in session.turns[-2] else None,
            "summary": [*session.summary, *[t["text"][:120] for t in session.turns if t["role"] == "user"]][-self.max_turns:],
            "sources": list(session.last_sources),
            "transcript": session.turns[-2 * self.max_turns:],
        }
        self.outbox.append(package)
        if self.queue_dir is not None:
            self.queue_dir.mkdir(parents=True, exist_ok=True)
            name = f"{package['created_at'].replace(':', '').replace('-', '')[:15]}_{package['id']}.json"
            (self.queue_dir / name).write_text(json.dumps(package, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"route": "handoff", "reason": reason, "text": self.messages["handoff"], "sources": [], "handoff_id": package["id"]}

    def close(self, session: Session) -> dict[str, Any]:
        """Session record for the containment baseline (no message text)."""
        return {"session_id": session.id, "ended_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "messages": sum(1 for t in session.turns if t["role"] == "user"), "routes": dict(session.routes),
                "outcome": "handoff" if session.handed_off else "contained"}
