"""Chatbot command line (config/chatbot_policy.json). Needs the approved knowledge base (synapse_rag.py).

    python scripts/synapse_chatbot.py init            # rascunho chatbot/chatbot_spec.json (persona, escopo, temas)
    python scripts/synapse_chatbot.py conversations   # rascunho chatbot/conversations.jsonl (o dono do atendimento revisa)
    python scripts/synapse_chatbot.py chat [--principal rh]           # chat de teste no terminal ("sair" encerra)
    python scripts/synapse_chatbot.py chat --message "pergunta" ...   # mensagens sem interacao
    python scripts/synapse_chatbot.py evaluate        # roteamento, handoff, citacao, pass^k e latencia
    python scripts/synapse_chatbot.py confirm --approver "<dono do atendimento>"
    python scripts/synapse_chatbot.py handoffs        # fila local de encaminhamentos
    python scripts/synapse_chatbot.py status
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.chatbot import ChatbotError, ChatbotProject  # noqa: E402
from scripts.synapse_lib.knowledge_base import KnowledgeBaseError  # noqa: E402


def _print(payload) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def _chat(project: ChatbotProject, principals: set[str] | None, messages: list[str]) -> int:
    bot = project.bot(principals=principals)
    session = bot.new_session()
    interactive = not messages
    if interactive:
        print("Chat de teste do chatbot. Digite 'sair' para encerrar.")
    try:
        while True:
            if interactive:
                try:
                    text = input("voce> ").strip()
                except EOFError:
                    break
            else:
                if not messages:
                    break
                text = messages.pop(0)
            if not text:
                continue
            if text.lower() in {"sair", "exit", "quit"}:
                break
            reply = bot.ask(session, text)
            if interactive:
                print(f"bot [{reply['route']}]> {reply['text']}")
            else:
                _print({k: reply.get(k) for k in ("route", "reason", "text", "sources", "confidence", "handoff_id", "numbers")})
    finally:
        if session.turns:
            project.log_session(bot.close(session))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse project chatbot.")
    parser.add_argument("command", choices=("init", "define", "conversations", "chat", "evaluate", "confirm", "handoffs", "status"))
    parser.add_argument("--force", action="store_true", help="conversations: redo the draft")
    parser.add_argument("--approver", default="", help="confirm: service owner")
    parser.add_argument("--principal", action="append", default=[], help="chat: caller permission (repeatable)")
    parser.add_argument("--message", action="append", default=[], help="chat: message without interaction (repeatable)")
    parser.add_argument("--owner", help="define: who answers for the service")
    parser.add_argument("--scope", help="define: what the chatbot covers")
    parser.add_argument("--audience", help="define: who uses it")
    parser.add_argument("--out-of-scope", action="append", help="define: topic to refuse (repeatable)")
    parser.add_argument("--numbers", action="append", help="define: permission of who may ask for the numbers of the dashboard (repeatable), or nao")
    parser.add_argument("--clarify-below", type=float, help="define: minimum confidence, after reading the suggestion of evaluate")
    args = parser.parse_args()
    try:
        project = ChatbotProject(ROOT)
        if args.command == "init":
            _print({**project.init(), "missing": project.missing_answers(), "next": "pergunte no chat o que falta e grave com define; depois rode conversations"})
            return 0
        if args.command == "define":
            answers = {k: getattr(args, k) for k in ("owner", "scope", "audience", "out_of_scope", "numbers", "clarify_below")}
            if all(v is None for v in answers.values()):
                raise ChatbotError("define needs at least one answer (--owner, --scope, --audience, --out-of-scope, --numbers, --clarify-below)")
            _print(project.define(answers))
            return 0
        if args.command == "conversations":
            _print(project.draft_conversations(force=args.force))
            return 0
        if args.command == "chat":
            return _chat(project, set(args.principal) or None, list(args.message))
        if args.command == "evaluate":
            record = project.evaluate()
            _print({k: record[k] for k in ("index_version", "metrics", "gates", "calibration", "passed", "reasons", "failures", "suggestion")})
            return 0 if record["passed"] else 1
        if args.command == "confirm":
            _print({"confirmed": project.confirm(args.approver)})
            return 0
        if args.command == "handoffs":
            _print({"queue": project.policy["outputs"]["handoff_queue"], "items": project.handoffs()})
            return 0
        _print(project.status())
        return 0
    except (ChatbotError, KnowledgeBaseError, OSError, ValueError) as error:
        _print({"error": str(error)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
