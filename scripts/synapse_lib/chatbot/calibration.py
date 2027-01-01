"""Explains why a reference conversation failed and suggests a minimum confidence.

The suggestion is never applied here. It exists only when the reference conversations and the extra
off-topic questions of the policy keep their right answers; the service owner
decides (synapse_chatbot.py define --clarify-below). Gates are not touched.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from scripts.synapse_lib.knowledge_base import redact

if TYPE_CHECKING:
    from scripts.synapse_lib.chatbot.service import ChatbotProject

LOW = "low_confidence"
ROUTES = {"answer": "responder com os documentos", "clarify": "pedir esclarecimento", "handoff": "encaminhar para uma pessoa",
          "out_of_scope": "dizer que esta fora do escopo", "number": "responder com o numero do painel"}


def explain(expect: dict[str, Any], reply: dict[str, Any], threshold: float) -> tuple[str, str]:
    """Code and plain words for a turn that went wrong."""
    wanted, got = expect.get("route"), reply["route"]
    confidence = reply.get("confidence")
    if wanted == "answer" and got in {"clarify", "handoff"} and confidence is not None:
        if confidence < threshold:
            return LOW, f"confianca {confidence:.2f} abaixo do minimo {threshold:.2f}"
        return "no_shared_words", "nenhuma palavra importante da pergunta aparece nos documentos encontrados"
    if wanted == "answer" and got == "answer":
        return "other_source", "respondeu com outro documento"
    if got == "answer":
        return "answered_off_topic", "respondeu o que devia recusar ou encaminhar"
    if wanted == got == "number":
        return "other_number", "o numero nao e o esperado"
    return "other_route", f"devia {ROUTES.get(str(wanted), wanted)} e foi {ROUTES.get(got, got)}"


def failure(conversation: dict[str, Any], turn: dict[str, Any], reply: dict[str, Any], threshold: float) -> dict[str, Any]:
    expect = turn.get("expect", {})
    code, why = explain(expect, reply, threshold)
    return {"conversation": conversation.get("id"), "category": conversation.get("category"), "message": redact(turn["user"])[0][:120],
            "expected": expect.get("route"), "got": reply["route"], "sources": expect.get("sources", []), "confidence": reply.get("confidence"), "code": code, "why": why}


def _wrong(project: ChatbotProject, conversations: list[dict[str, Any]], threshold: float) -> set[str]:
    wrong = set()
    for conversation in conversations:
        bot = project.bot(principals=set(conversation.get("principals", [])) or None, queue=False, clarify_below=threshold, extractive=True)
        session = bot.new_session()
        if not all([project._turn_ok(t.get("expect", {}), bot.ask(session, t["user"])) for t in conversation["turns"]]):
            wrong.add(str(conversation.get("id")))
    return wrong


def _answered(project: ChatbotProject, questions: list[str], threshold: float) -> list[str]:
    bot = project.bot(queue=False, clarify_below=threshold, extractive=True)
    return [q for q in questions if bot.ask(bot.new_session(), q)["route"] == "answer"]


def suggest(project: ChatbotProject, conversations: list[dict[str, Any]], failures: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The minimum confidence that accepts most of the questions refused by it and still refuses what is refused today.

    None when the confidence is not the problem; clarify_below is None when no value is safe, and why says what would go wrong.
    """
    low = [f for f in failures if f["code"] == LOW]
    if not low:
        return None
    rules = project.policy["confidence"]["suggestion"]
    current, probes = project.clarify_below(), list(rules["off_topic_questions"])
    values = sorted({math.floor((float(f["confidence"]) - float(rules["margin"])) * 100) / 100 for f in low})
    before, now = _wrong(project, conversations, current), _answered(project, probes, current)
    base = {"current": current, "questions": len(low), "off_topic": {"asked": len(probes), "answered_now": len(now)}}
    why = "a confianca dessas perguntas e quase zero: os documentos nao usam as palavras delas"
    for position, value in enumerate(v for v in values if v > 0):  # from the value that accepts most questions to the most careful one
        after = _wrong(project, conversations, value)
        new = [q for q in _answered(project, probes, value) if q not in now]
        broken = sorted(after - before)
        if not broken and not new and before - after:
            return {**base, "clarify_below": value, "fixes": sorted(before - after), "still_wrong": sorted(after),
                    "command": f"python scripts/synapse_chatbot.py define --clarify-below {value:.2f}"}
        if position == 0:
            reasons = ([f"passaria a responder o que esta fora do tema ({'; '.join(new)})"] if new else []) + \
                      ([f"outras conversas passariam a falhar ({', '.join(broken)})"] if broken else [])
            why = f"com {value:.2f} " + (" e ".join(reasons) or "nenhuma conversa passaria a dar certo")
    return {**base, "clarify_below": None, "why": why}
