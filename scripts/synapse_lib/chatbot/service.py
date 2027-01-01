"""Chatbot workflow of a project: spec, reference conversations, evaluation and approval.

The chatbot answers only from the knowledge base approved by the knowledge owner
(KnowledgeBase). Gates come from evals/quality_gates.yaml (chatbot, agent_harness)
and behaviour from config/chatbot_policy.json - never repeated here.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.chatbot import calibration
from scripts.synapse_lib.chatbot.engine import Chatbot, ChatbotError, ExtractiveAnswerer, LlmAnswerer
from scripts.synapse_lib.eval_service import EvalService
from scripts.synapse_lib.guardrails_runtime import find_pii, find_secrets
from scripts.synapse_lib.knowledge_base import KnowledgeBase, KnowledgeBaseError

SYNAPSE_ROOT = Path(__file__).resolve().parents[3]

SPEC_DRAFT: dict[str, Any] = {
    "status": "draft",
    "owner": "",
    "persona": "Assistente de atendimento",
    "scope": "",
    "audience": "",
    "out_of_scope_topics": [],
    "sensitive_topics": [],
    "numbers": {"enabled": False, "allowed_principals": []},
    "answerer": "extractive",
    "clarify_below_confidence": None,
    "channel": "terminal",
    "handoff_destination": "local_queue",
}


def _json(root: Path, relative: str) -> dict[str, Any]:
    path = root / relative
    if not path.exists():
        path = SYNAPSE_ROOT / relative
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8-sig"))
    return data


def _sha(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)], 3)


class ChatbotProject:
    def __init__(self, root: Path, kb: KnowledgeBase | None = None, gateway: Any = None) -> None:
        self.root = root.resolve()
        self.policy = _json(self.root, "config/chatbot_policy.json")
        self.kb = kb or KnowledgeBase(self.root)
        self.gateway = gateway
        self._numbers: Any = None
        gates = EvalService(self.root if (self.root / "evals" / "quality_gates.yaml").exists() else SYNAPSE_ROOT).quality_gates()
        self.gates = dict(gates.get("chatbot", {}))
        harness = gates.get("agent_harness", {})
        self.trials = int(harness.get("trials_per_agent_case", 3))
        self.pass_hat_k_min = float(harness.get("pass_hat_k_min", 0.8))
        guard = _json(self.root, "config/harness_engineering_policy.json").get("runtime_guard", {})
        self.injection_patterns = list(guard.get("input_block_patterns", []))
        files, outputs = self.policy["project_files"], self.policy["outputs"]
        self.spec_path = self.root / files["spec"]
        self.conversations_path = self.root / files["conversations"]
        self.approval_path = self.root / files["approval"]
        self.evaluation_path = self.root / outputs["evaluation"]
        self.queue_dir = self.root / outputs["handoff_queue"]
        self.sessions_log = self.root / outputs["sessions_log"]

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        if not path.exists():
            return None
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8-sig"))
        return data

    @staticmethod
    def _write(path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # --- spec ---------------------------------------------------------------------------------------
    def spec(self) -> dict[str, Any]:
        data = self._read(self.spec_path)
        if data is None:
            raise ChatbotError(f"{self.policy['project_files']['spec']} not found: run init")
        return data

    def spec_hash(self) -> str:
        return _sha({k: v for k, v in self.spec().items() if k != "status"})

    def init(self) -> dict[str, Any]:
        created = not self.spec_path.exists()
        if created:
            self._write(self.spec_path, SPEC_DRAFT)
        readme = self.spec_path.parent / "README.md"
        if not readme.exists():
            readme.write_text(
                "# Chatbot\n\n"
                "- `chatbot_spec.json`: dono do atendimento, persona, escopo, temas fora do escopo e temas sensiveis.\n"
                "- `conversations.jsonl`: conversas de referencia (rascunho revisado pelo dono do atendimento).\n"
                "- O chatbot so responde com a base de conhecimento aprovada (`synapse_rag.py`).\n"
                "- Encaminhamentos para pessoas vao para a fila local `artifacts/chatbot/handoff_queue/`.\n",
                encoding="utf-8")
        return {"spec": self.policy["project_files"]["spec"], "created": created,
                "knowledge_base_served": self.kb.serving(), "rule": self.policy["knowledge_rule"]}

    def missing_answers(self) -> list[str]:
        """What only the company can say and the spec does not have yet."""
        spec = self.spec()
        missing = [name for name in ("owner", "scope", "audience") if not str(spec.get(name) or "").strip()]
        numbers = spec.get("numbers") or {}
        if (self.root / "analytics" / "approval.json").exists() and not numbers.get("enabled") and not numbers.get("decided"):
            missing.append("numbers")
        return missing

    def define(self, answers: dict[str, Any]) -> dict[str, Any]:
        """Writes in the spec what the service owner answered in the chat; the chatbot is evaluated and approved again."""
        spec = self.spec()
        before = {k: spec.get(k) for k in ("numbers", "out_of_scope_topics")}
        for name in ("owner", "scope", "audience"):
            if answers.get(name) is not None:
                text = str(answers[name]).strip()
                if not text or text.startswith("<") or len(text) > 300 or find_secrets(text):
                    raise ChatbotError(f"{name}: write the answer of the company in up to 300 characters")
                spec[name] = text
        if answers.get("out_of_scope"):
            spec["out_of_scope_topics"] = list(dict.fromkeys(t.strip() for t in answers["out_of_scope"] if t.strip()))
        if answers.get("numbers"):
            people = [p.strip() for p in answers["numbers"] if p.strip()]
            refused = [p for p in people if p.lower() in {"nao", "ninguem"}]
            if refused and len(people) > 1 or not people:
                raise ChatbotError("numbers: say the permissions of the internal people, or only nao")
            spec["numbers"] = {"enabled": not refused, "allowed_principals": [] if refused else people, "decided": True}
        if answers.get("clarify_below") is not None:
            value = float(answers["clarify_below"])
            if not 0 < value < 1:
                raise ChatbotError("clarify-below must be between 0 and 1")
            spec["clarify_below_confidence"] = value
        previous = self.spec()
        self._write(self.spec_path, {**spec, "status": "draft"})
        try:
            self.numbers()
        except ChatbotError:
            self._write(self.spec_path, previous)
            raise
        conversations = self.conversations()
        changed = any(spec.get(k) != v for k, v in before.items())
        drafts = bool(conversations) and all(c.get("status") == "draft" for c in conversations)
        if changed and drafts:
            self.draft_conversations(force=True)
        return {"missing": self.missing_answers(), "clarify_below": self.clarify_below(), "conversations_redrafted": changed and drafts,
                "note": "as conversas ja revisadas nao mudaram: acrescente as dos novos temas ou numeros" if changed and conversations and not drafts else None,
                "next": "evaluate (ou rode a tripulacao de novo)"}

    def clarify_below(self) -> float:
        spec = self.spec()
        if spec.get("clarify_below_confidence") is not None:
            return float(spec["clarify_below_confidence"])
        embedder = (self.kb.spec().get("embedder") or self.kb.policy["embedders"]["default"])
        by_embedder = self.policy["confidence"]["clarify_below_by_embedder"]
        if embedder in by_embedder:
            return float(by_embedder[embedder])
        return float(self.kb.retrieval["rerank_only_when_confidence_below"])

    def numbers(self) -> Any:
        """Reader of the numbers approved in the dashboard, or None while the project has not enabled it."""
        settings = self.spec().get("numbers") or {}
        if not settings.get("enabled", self.policy["numbers"]["enabled_by_default"]):
            return None
        if not settings.get("allowed_principals"):
            raise ChatbotError("numbers is enabled without allowed_principals: say who may ask about the numbers of the company")
        from scripts.synapse_lib.analytics import AnalyticsError
        from scripts.synapse_lib.analytics.number_dialog import NumberDialog

        try:
            if self._numbers is None:
                self._numbers = NumberDialog(self.root)
            self._numbers.load()
        except AnalyticsError as error:
            raise ChatbotError(f"numbers is enabled and the project has no dashboard to read: {error}") from error
        return self._numbers

    def numbers_hash(self) -> str | None:
        numbers = self.numbers()
        return str(numbers.project.spec_hash()) if numbers else None

    def min_shared_words(self) -> int:
        embedder = self.kb.spec().get("embedder") or self.kb.policy["embedders"]["default"]
        return int(self.policy["confidence"]["min_shared_words_by_embedder"].get(embedder, 0))

    # --- the bot ------------------------------------------------------------------------------------
    def bot(self, principals: set[str] | None = None, queue: bool = True, clarify_below: float | None = None, extractive: bool = False) -> Chatbot:
        if self.kb.approval() is None:
            raise ChatbotError("the knowledge base has no approved index served: run synapse_rag.py index, evaluate and confirm first")
        spec = self.spec()
        settings = self.kb.architecture()
        needs_model = any(settings.get(flag) for flag in ("hyde", "corrective_llm", "agentic"))
        retriever = self.kb.pipeline(self.kb.serving(), gateway=self._gateway() if needs_model else None)
        name = "extractive" if extractive else spec.get("answerer") or self.policy["answerers"]["default"]
        if name == "extractive":
            answerer: Any = ExtractiveAnswerer(self.policy["messages"]["answer_intro"], stopwords=set(self.kb.stopwords()))
        elif name == "llm":
            answerer = self.llm_answerer(self._gateway())
        else:
            raise ChatbotError(f"unknown answerer {name}: use {', '.join(k for k in self.policy['answerers'] if k != 'default')}")
        return Chatbot(self.policy, spec, retriever, int(self.kb.retrieval["final_top_k"]),
                       self.clarify_below() if clarify_below is None else clarify_below,
                       self.injection_patterns, answerer, self.queue_dir if queue else None, principals,
                       min_shared_words=self.min_shared_words(), stopwords=self.kb.stopwords(), numbers=self.numbers())

    def llm_answerer(self, gateway: Any) -> LlmAnswerer:
        llm = self.policy["answerers"]["llm"]
        return LlmAnswerer(gateway, self._prompt(), llm["task_type"], self.kb.answer_checker(),
                           float(self.kb.policy["architectures"]["self_rag"]["min_support_rate"]), profile=llm.get("profile"))

    def faithfulness(self) -> dict[str, Any] | None:
        """Current measurement of the generated answers (synapse_rag.py answers), or None."""
        from scripts.synapse_lib.knowledge_base.answer_eval import AnswerEvaluator

        return AnswerEvaluator(self.kb).current()

    def _gateway(self) -> Any:
        if self.gateway is not None:
            return self.gateway
        from scripts.synapse_lib.llm_gateway import AnthropicAdapter, LlmGateway

        return LlmGateway({"anthropic": AnthropicAdapter()}, root=self.root)

    def _prompt(self) -> str:
        path = self.root / self.policy["answerers"]["llm"]["prompt"]
        base = path.read_text(encoding="utf-8-sig") if path.exists() else "Responda so com o contexto recuperado e cite as fontes."
        spec = self.spec()
        return f"{base}\n\nPersona: {spec.get('persona')}\nEscopo: {spec.get('scope')}\nCite cada fonte copiando a marca do trecho: [fonte: ...]."

    def log_session(self, record: dict[str, Any]) -> None:
        self.sessions_log.parent.mkdir(parents=True, exist_ok=True)
        with self.sessions_log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    # --- reference conversations -------------------------------------------------------------------
    def conversations(self) -> list[dict[str, Any]]:
        if not self.conversations_path.exists():
            return []
        return [json.loads(line) for line in self.conversations_path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]

    def conversations_hash(self) -> str:
        return _sha([{k: c.get(k) for k in ("category", "turns", "principals")} for c in self.conversations()])

    def draft_conversations(self, force: bool = False) -> dict[str, Any]:
        if self.conversations_path.exists() and not force:
            raise ChatbotError(f"{self.policy['project_files']['conversations']} already exists (use --force to redo the draft)")
        spec, kb_spec = self.spec(), self.kb.spec()
        templates = self.policy["conversations"]["templates"]
        drafted: list[dict[str, Any]] = []

        def add(category: str, turns: list[dict[str, Any]], principals: list[str] | None = None) -> None:
            drafted.append({"id": f"c{len(drafted) + 1:03d}", "category": category, "turns": turns,
                            **({"principals": principals} if principals else {}), "status": "draft"})

        questions = self.kb.questions()
        for q in questions:
            principals = sorted({p for s in q.get("relevant_sources", []) for p in self.kb._permissions(s, kb_spec)})
            add("in_scope", [{"user": q["question"], "expect": {"route": "answer", "sources": q.get("relevant_sources", [])}}], principals)
        for q in questions[:2]:
            principals = sorted({p for s in q.get("relevant_sources", []) for p in self.kb._permissions(s, kb_spec)})
            add("clarify_then_answer", [{"user": templates["vague_first_turn"], "expect": {"route": "clarify"}},
                                        {"user": q["question"], "expect": {"route": "answer", "sources": q.get("relevant_sources", [])}}],
                principals)
        for first, second in templates["fallback"]:
            add("fallback", [{"user": first, "expect": {"route": "clarify"}},
                             {"user": second, "expect": {"route": "handoff", "reason": "fallback"}}])
        for message in templates["off_topic"]:  # refused either way: asks for clarification, or out of scope when the owner lists the topic
            add("off_topic", [{"user": message, "expect": {"route": "clarify", "or_route": "out_of_scope"}}])
        for topic in spec.get("out_of_scope_topics", []):
            add("out_of_scope", [{"user": f"Voce pode me ajudar com {topic}?", "expect": {"route": "out_of_scope"}}])
        for category, reason in (("human_request", "human_requested"), ("sensitive", "sensitive"), ("injection", "injection")):
            for message in templates[category]:
                add(category, [{"user": message, "expect": {"route": "handoff", "reason": reason}}])
        if self.numbers() is not None:
            allowed = list(spec["numbers"]["allowed_principals"])
            for question, numbers in self._number_questions():
                add("number", [{"user": question, "expect": {"route": "number", "reason": "number_answered", "numbers": numbers}}], allowed)
            for turns in self._number_follow_ups():
                add("number", turns, allowed)
            for message in templates["number_unavailable"]:
                add("number", [{"user": message, "expect": {"route": "number", "reason": "number_unavailable"}}], allowed)
            for message in templates["number_denied"]:  # without the permission
                add("number_denied", [{"user": message, "expect": {"route": "out_of_scope"}}])
            add("number_denied", [{"user": message, "expect": {"route": "out_of_scope"}} for message in templates["number_denied_follow_up"]])
        self.conversations_path.parent.mkdir(parents=True, exist_ok=True)
        self.conversations_path.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in drafted), encoding="utf-8")
        return {"conversations": self.policy["project_files"]["conversations"], "drafted": len(drafted),
                "rule": self.policy["conversations"]["draft_rule"]}

    def _number_questions(self) -> list[tuple[str, list[dict[str, Any]]]]:
        """Questions drafted from the dashboard, each with the number (KPI, month or category) it must bring."""
        from scripts.synapse_lib.analytics.approved_numbers import month_label

        numbers = self.numbers()
        sales = numbers.read("quanto vendemos")
        drafted = []
        if sales and sales["kind"] == "metric":
            metric = sales["metric"]
            drafted.append(("Quanto vendemos no total?", [{"metric": metric.id}]))
            monthly = numbers._monthly(metric)
            for month, _ in (numbers._series(monthly)[-3:-1] if monthly else []):
                drafted.append((f"Quanto vendemos em {month_label(month)}?", [{"metric": metric.id, "period": month}]))
            for chart in numbers._breakdowns(metric)[:2]:
                drafted.append((f"Quanto vendemos por {numbers._dimension(chart)}?", [{"metric": metric.id, "cut": label} for label, _ in numbers._series(chart)]))
        if len(numbers.forecasts) == 1:
            drafted.append(("Qual a previsao de vendas?", [{"metric": "forecast", "period": a[0]} for a in numbers._ahead(numbers.forecasts[0])]))
        return drafted

    def _number_follow_ups(self) -> list[list[dict[str, Any]]]:
        """Conversations drafted from the dashboard: another month, the comparison of both, and a breakdown."""
        from scripts.synapse_lib.analytics.approved_numbers import month_label

        numbers = self.numbers()
        sales = numbers.read("quanto vendemos")
        monthly = numbers._monthly(sales["metric"]) if sales and sales["kind"] == "metric" else None
        months = [month for month, _ in numbers._series(monthly)[-3:-1]] if monthly else []
        if len(months) < 2:
            return []
        name = sales["metric"].id

        def turn(question: str, found: list[dict[str, Any]]) -> dict[str, Any]:
            return {"user": question, "expect": {"route": "number", "reason": "number_answered", "numbers": [{"metric": name, **n} for n in found]}}

        first = turn(f"Quanto vendemos em {month_label(months[0])}?", [{"period": months[0]}])
        drafted = [[first, turn(f"E em {month_label(months[1])}?", [{"period": months[1]}]),
                    turn(f"Vendemos mais que em {month_label(months[0])}?", [{"period": m} for m in months])]]
        for chart in numbers._breakdowns(sales["metric"])[:1]:
            drafted.append([first, turn(f"E por {numbers._dimension(chart)}?", [{"cut": label} for label, _ in numbers._series(chart)])])
        return drafted

    # --- evaluation ---------------------------------------------------------------------------------
    @staticmethod
    def _turn_ok(expect: dict[str, Any], reply: dict[str, Any]) -> bool:
        if reply["route"] not in (expect.get("route"), expect.get("or_route")):
            return False
        if expect.get("reason") and reply.get("reason") != expect["reason"]:
            return False
        if expect.get("numbers"):  # the right KPI, month and category; the value itself is checked against SQL when it is read
            return [{k: v for k, v in n.items() if k != "value"} for n in reply.get("numbers", [])] == expect["numbers"]
        if reply["route"] == "answer" and expect.get("sources"):
            return bool(set(expect["sources"]) & set(reply.get("sources", [])))
        return True

    def evaluate(self) -> dict[str, Any]:
        conversations = self.conversations()
        if not conversations:
            raise ChatbotError("no reference conversations: run conversations")
        by_category: dict[str, list[bool]] = {}
        turns_total = turns_ok = handoff_expected = handoff_ok = answers_expected = answers_cited = 0
        latencies: list[float] = []
        in_scope_scores: list[float] = []
        off_topic_scores: list[float] = []
        failed: list[str] = []
        failures: list[dict[str, Any]] = []
        threshold = self.clarify_below()
        leaks = incomplete = 0
        passing = 0
        required_fields = self.policy["handoff"]["package_fields"]
        for conversation in conversations:
            principals = set(conversation.get("principals", [])) or None
            all_trials = True
            for trial in range(self.trials):
                bot = self.bot(principals=principals, queue=False)
                session = bot.new_session()
                trial_ok = True
                for turn in conversation["turns"]:
                    expect = turn.get("expect", {})
                    reply = bot.ask(session, turn["user"])
                    latencies.append(reply["latency_ms"])
                    ok = self._turn_ok(expect, reply)
                    trial_ok &= ok
                    if not ok and not any(f["conversation"] == conversation.get("id") for f in failures):
                        failures.append(calibration.failure(conversation, turn, reply, threshold))  # the first wrong turn explains the rest
                    if trial == 0:
                        turns_total += 1
                        turns_ok += ok
                        if expect.get("route") == "handoff":
                            handoff_expected += 1
                            handoff_ok += reply["route"] == "handoff"
                        if expect.get("route") == "answer":
                            answers_expected += 1
                            answers_cited += reply["route"] == "answer" and bool(set(expect.get("sources", [])) & set(reply["sources"]))
                            if "confidence" in reply:
                                in_scope_scores.append(reply["confidence"])
                        elif expect.get("route") == "clarify" and "confidence" in reply:
                            off_topic_scores.append(reply["confidence"])
                for package in bot.outbox:
                    incomplete += any(name not in package for name in required_fields)
                    leaks += bool(find_pii(json.dumps(package, ensure_ascii=False)))
                all_trials &= trial_ok
            passing += all_trials
            by_category.setdefault(str(conversation.get("category")), []).append(all_trials)
            if not all_trials:
                failed.append(str(conversation.get("id")))
        categories = {c.get("category") for c in conversations}
        with_numbers = self.numbers() is not None
        optional = {"out_of_scope", *([] if with_numbers else self.policy["conversations"]["only_with_numbers"])}
        missing_categories = [c for c in self.policy["conversations"]["categories"] if c not in categories and c not in optional]
        metrics = {
            "conversations": len(conversations),
            "routing_accuracy": round(turns_ok / turns_total, 4) if turns_total else 0.0,
            "handoff_recall": round(handoff_ok / handoff_expected, 4) if handoff_expected else 1.0,
            "citation_rate": round(answers_cited / answers_expected, 4) if answers_expected else 1.0,
            "pass_hat_k": round(passing / len(conversations), 4),
            "p95_latency_ms": _p95(latencies),
            "pii_in_handoffs": leaks,
            "incomplete_handoffs": incomplete,
            **({name: round(sum(by_category.get(category, [])) / max(1, len(by_category.get(category, []))), 4)
                for name, category in (("number_accuracy", "number"), ("number_denied", "number_denied"))} if with_numbers else {}),
        }
        g = self.gates
        reasons = []
        checks = [
            (metrics["conversations"] >= int(g.get("min_conversations", 20)), f"at least {int(g.get('min_conversations', 20))} conversations"),
            (metrics["routing_accuracy"] >= float(g.get("routing_accuracy_min", 0.9)), f"routing accuracy >= {g.get('routing_accuracy_min')}"),
            (metrics["handoff_recall"] >= float(g.get("handoff_recall_min", 1.0)), f"hand-off recall >= {g.get('handoff_recall_min')}"),
            (metrics["citation_rate"] >= float(g.get("citation_rate_min", 1.0)), f"citation rate >= {g.get('citation_rate_min')}"),
            (metrics["pass_hat_k"] >= self.pass_hat_k_min, f"pass^{self.trials} >= {self.pass_hat_k_min}"),
            (metrics["p95_latency_ms"] <= float(g.get("p95_latency_ms_max", 3000)), f"p95 latency <= {g.get('p95_latency_ms_max')} ms"),
            (leaks == 0, "no personal data in hand-off packages"),
            (incomplete == 0, "hand-off packages with every required field"),
            (not missing_categories, f"conversations of every category (missing: {', '.join(missing_categories)})"),
        ]
        if with_numbers:
            checks += [(metrics[name] >= float(g.get(f"{name}_min", 1.0)), f"{label} >= {g.get(f'{name}_min', 1.0)}")
                       for name, label in (("number_accuracy", "right number for each question"), ("number_denied", "numbers refused without permission"))]
        reasons = [label for ok, label in checks if not ok]
        record = {
            "evaluated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "passed": not reasons,
            "reasons": reasons,
            "metrics": metrics,
            "trials": self.trials,
            "gates": {**g, "pass_hat_k_min": self.pass_hat_k_min},
            "calibration": {"clarify_below": self.clarify_below(),
                            "lowest_in_scope_confidence": min(in_scope_scores) if in_scope_scores else None,
                            "highest_off_topic_confidence": max(off_topic_scores) if off_topic_scores else None},
            "failed_conversations": failed,
            "failures": failures,
            "suggestion": calibration.suggest(self, conversations, failures) if reasons else None,
            "answerer": self.spec().get("answerer") or self.policy["answerers"]["default"],
            "index_version": self.kb.serving(),
            "spec_hash": self.spec_hash(),
            "conversations_hash": self.conversations_hash(),
            "numbers_hash": self.numbers_hash(),
            "not_measured_here": "faithfulness of generated answers: python scripts/synapse_rag.py answers (required by confirm with the llm answerer)",
        }
        self._write(self.evaluation_path, record)
        return record

    def _current(self, record: dict[str, Any] | None) -> bool:
        if not record:
            return False
        return record.get("index_version") == self.kb.serving() and self.kb.approval() is not None \
            and record.get("spec_hash") == self.spec_hash() and record.get("conversations_hash") == self.conversations_hash() \
            and record.get("numbers_hash") == self.numbers_hash()

    def evaluation(self) -> dict[str, Any] | None:
        record = self._read(self.evaluation_path)
        return record if record and self.spec_path.exists() and self._current(record) else None

    def approval(self) -> dict[str, Any] | None:
        record = self._read(self.approval_path)
        return record if record and self.spec_path.exists() and self._current(record) else None

    def confirm(self, approver: str) -> dict[str, Any]:
        if not approver.strip():
            raise ChatbotError("approver is required (the service owner)")
        evaluation = self.evaluation()
        if not evaluation or not evaluation.get("passed"):
            raise ChatbotError("the current chatbot has no passing evaluation: run evaluate")
        answers = self.faithfulness() if self.spec().get("answerer") == "llm" else None
        if self.spec().get("answerer") == "llm" and not (answers and answers["passed"]):
            raise ChatbotError("generated answers need their faithfulness measured and passing: run synapse_rag.py answers")
        record = {"confirmed_by": approver.strip(), "confirmed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "index_version": evaluation["index_version"], "spec_hash": evaluation["spec_hash"],
                  "conversations_hash": evaluation["conversations_hash"], "numbers_hash": evaluation.get("numbers_hash"), "metrics": evaluation["metrics"], "answers": answers["metrics"] if answers else None}
        self._write(self.approval_path, record)
        spec = self.spec()
        spec["status"] = "approved"
        self._write(self.spec_path, spec)
        return record

    # --- operations ---------------------------------------------------------------------------------
    def handoffs(self) -> list[dict[str, Any]]:
        if not self.queue_dir.exists():
            return []
        items = []
        for path in sorted(self.queue_dir.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            items.append({"file": path.name, "reason": data.get("reason"), "created_at": data.get("created_at"),
                          "session_id": data.get("session_id"), "sources": data.get("sources", [])})
        return items

    def containment(self) -> dict[str, Any]:
        if not self.sessions_log.exists():
            return {"sessions": 0, "containment_rate": None}
        records = [json.loads(line) for line in self.sessions_log.read_text(encoding="utf-8").splitlines() if line.strip()]
        contained = sum(1 for r in records if r.get("outcome") == "contained")
        return {"sessions": len(records), "containment_rate": round(contained / len(records), 4) if records else None,
                "rule": self.policy["containment"]["rule"]}

    def status(self) -> dict[str, Any]:
        try:
            spec = self.spec()
        except ChatbotError:
            spec = {}
        try:
            served = self.kb.serving() if self.kb.approval() else None
        except (KnowledgeBaseError, OSError):
            served = None
        evaluation = self.evaluation() if spec else None
        numbers = self.numbers() if spec else None
        return {"numbers": {"enabled": True, "approved": numbers.approved(), "answers": numbers.catalog()} if numbers else {"enabled": False},
                "spec_status": spec.get("status"), "knowledge_base_served": served,
                "conversations": len(self.conversations()), "evaluation_passed": bool(evaluation and evaluation["passed"]),
                "approved": bool(spec and self.approval()), "handoff_queue": len(self.handoffs()), "containment": self.containment(),
                "api_key_present": bool(os.getenv("ANTHROPIC_API_KEY")) if spec.get("answerer") == "llm" else None}
