"""Chatbot crew: the knowledge base steps of the AI crew (most chatbots need RAG)
plus the conversation design, reference conversations, conversation eval and
the service owner's approval.

Reads only artifacts of the project folder through ChatbotProject and the AI
crew workspace. Analyses carry metrics, paths and names - never message text.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.synapse_lib.chatbot import ChatbotError, ChatbotProject
from scripts.synapse_lib.crews import ai
from scripts.synapse_lib.knowledge_base import KnowledgeBaseError


class Workspace(ai.Workspace):
    def __init__(self, workdir: Path, params: dict[str, str]) -> None:
        super().__init__(workdir, params)
        self.bot = ChatbotProject(workdir, kb=self.kb)

    def _bot(self, method: str) -> Any:
        try:
            return getattr(self.bot, method)()
        except (ChatbotError, KnowledgeBaseError, ValueError, OSError):
            return None

    def evidence(self, kind: str) -> bool:
        if kind == "chatbot_designed":
            return self.bot.spec_path.exists() and not self.bot.missing_answers()
        if kind == "conversations_ready":
            return len(self.bot.conversations()) >= int(self.bot.gates.get("min_conversations", 20))
        if kind == "chatbot_evaluated":
            return self.evidence("index_approved") and bool((self._bot("evaluation") or {}).get("passed"))
        if kind == "chatbot_approved":
            return self.evidence("index_approved") and self._bot("approval") is not None
        if kind == "delivered":
            return self.evidence("chatbot_approved")
        return super().evidence(kind)


    def missing_input(self, kind: str) -> str | None:
        """Command that records the answers only the company has, while they are missing."""
        if kind != "chatbot_designed" or not self.bot.spec_path.exists():
            return None
        missing = self.bot.missing_answers()
        return " ".join(["python scripts/synapse_chatbot.py define", *(ANSWER_ARGS[name] for name in missing)]) if missing else None


ANSWER_ARGS = {"owner": '--owner "<dono do atendimento>"', "scope": '--scope "<o que o chatbot cobre>"', "audience": '--audience "<quem usa>"',
               "numbers": '--numbers "<permissao de quem pode ver os numeros, ou nao>"'}
QUESTIONS = {"owner": "Quem e o dono do atendimento?", "scope": "O que o chatbot cobre?", "audience": "Quem vai usar o chatbot?",
             "numbers": "O painel esta aprovado: o chatbot responde com os numeros dele? Se sim, quais pessoas internas podem perguntar?"}


def analyse(kind: str, ws: Workspace) -> dict[str, Any]:
    return ANALYSES[kind](ws)


def _design(ws: Workspace) -> dict[str, Any]:
    spec = ws._bot("spec") or {}
    policy = ws.bot.policy
    lines = [f"Persona: {spec.get('persona') or '-'}; respostas: {spec.get('answerer') or policy['answerers']['default']}; "
             f"canal: {spec.get('channel') or policy['channels']['current']}; encaminhamento: {spec.get('handoff_destination') or policy['handoff']['destination']}.",
             f"Sessao de {policy['session']['timeout_minutes']} min com as ultimas {policy['session']['max_turns_in_context']} trocas; "
             f"{policy['fallback']['max_consecutive_failures']} falhas seguidas encaminham para uma pessoa.",
             f"Encaminhamento obrigatorio: pedido de humano, tema sensivel, dado pessoal ou tentativa de injecao "
             f"({len(policy['handoff']['sensitive_topics']) + len(spec.get('sensitive_topics', []))} temas sensiveis).",
             f"Temas fora do escopo: {len(spec.get('out_of_scope_topics', []))}."]
    decisions = []
    missing = ws.bot.missing_answers() if spec else []
    decisions += [QUESTIONS[name] for name in missing]  # the crew stops here until they are answered
    if spec and not spec.get("out_of_scope_topics"):
        decisions.append("Opcional: listar os temas fora do escopo (define --out-of-scope) para o chatbot recusar com educacao.")
    numbers = spec.get("numbers") or {}
    if numbers.get("enabled"):
        lines.append(f"Numeros aprovados do painel: ligado para {', '.join(numbers.get('allowed_principals', [])) or 'ninguem (definir allowed_principals)'}.")
    elif numbers.get("decided"):
        lines.append("Numeros aprovados do painel: o dono decidiu nao usar no chatbot.")
    if spec.get("answerer", "extractive") == "extractive":
        decisions.append("Respostas extrativas servem para testar o roteamento; decidir se o atendimento usa respostas geradas (answerer llm).")
    return {"summary": lines, "facts": {"spec_status": spec.get("status")}, "decisions": decisions}


def _conversations(ws: Workspace) -> dict[str, Any]:
    conversations = ws.bot.conversations()
    drafts = sum(1 for c in conversations if c.get("status") == "draft")
    minimum = int(ws.bot.gates.get("min_conversations", 20))
    by_category: dict[str, int] = {}
    for c in conversations:
        by_category[c.get("category", "?")] = by_category.get(c.get("category", "?"), 0) + 1
    lines = [f"{len(conversations)} conversas de referencia ({drafts} rascunho); minimo {minimum}.",
             "por categoria: " + (", ".join(f"{k} {v}" for k, v in sorted(by_category.items())) or "nenhuma")]
    decisions = []
    if drafts:
        decisions.append("O dono do atendimento revisa os rascunhos e acrescenta conversas reais (status: reviewed).")
    if len(conversations) < minimum:
        decisions.append(f"Completar ao menos {minimum} conversas, cobrindo todas as categorias.")
    return {"summary": lines, "facts": {"conversations": len(conversations), "by_category": by_category}, "decisions": decisions}


def _dialog(ws: Workspace) -> dict[str, Any]:
    record = ws._bot("evaluation")
    if not record:
        return {"summary": ["Sem avaliacao das conversas para o chatbot e o indice atuais."], "facts": {}, "decisions": []}
    m, cal = record["metrics"], record["calibration"]
    lines = [f"Avaliacao {'passou' if record['passed'] else 'falhou'} ({record['answerer']}, {record['trials']} tentativas): "
             f"roteamento {m['routing_accuracy']}, handoff {m['handoff_recall']}, citacao {m['citation_rate']}, pass^k {m['pass_hat_k']}, "
             f"p95 {m['p95_latency_ms']} ms.",
             f"Confianca: limiar {cal['clarify_below']}; menor dentro do escopo {cal['lowest_in_scope_confidence']}, "
             f"maior fora do tema {cal['highest_off_topic_confidence']}.",
             f"Pacotes de handoff: {m['incomplete_handoffs']} incompleto(s), {m['pii_in_handoffs']} com dado pessoal."]
    decisions = [f"Resolver: {reason}" for reason in record["reasons"]]
    failures, suggestion = record.get("failures", []), record.get("suggestion")
    details = [f'{f["conversation"]}: "{f["message"]}" - {f["why"]}' for f in failures]
    decisions += _suggested(suggestion)
    wanted = sorted({source for f in failures if f["code"] in {"low_confidence", "no_shared_words"} for source in f.get("sources", [])})
    if wanted:
        decisions.append(f"Dono do conhecimento: escrever em {', '.join(wanted)} com as palavras que as pessoas usam, de preferencia em uma secao propria para cada pergunta, e rodar a tripulacao de novo.")
    return {"summary": lines, "facts": {"passed": record["passed"], "metrics": m}, "decisions": decisions, "details": details,
            "fix": (suggestion or {}).get("command") or ("python scripts/synapse_rag.py index" if wanted else None)}


def _suggested(suggestion: dict[str, Any] | None) -> list[str]:
    if not suggestion:
        return []
    if suggestion["clarify_below"] is None:
        return [f"Baixar a confianca minima nao e seguro: {suggestion['why']}."]
    still = f" Ainda falhariam: {', '.join(suggestion['still_wrong'])}." if suggestion["still_wrong"] else ""
    return [f"O dono do atendimento decide: baixar a confianca minima de {suggestion['current']:.2f} para {suggestion['clarify_below']:.2f} "
            f"corrige {len(suggestion['fixes'])} conversa(s) ({', '.join(suggestion['fixes'])}). Nenhuma das {suggestion['off_topic']['asked']} "
            f"perguntas de teste fora do tema passaria a ser respondida.{still}"]


def _chatbot_approval(ws: Workspace) -> dict[str, Any]:
    record = ws._bot("approval")
    if record:
        return {"summary": [f"Chatbot aprovado por {record['confirmed_by']} com o indice {record['index_version']}."],
                "facts": {"approved": True}, "decisions": []}
    return {"summary": ["Chatbot aguarda o dono do atendimento."], "facts": {"approved": False},
            "decisions": ["Conversar com o chatbot no terminal (synapse_chatbot.py chat), revisar metricas e aprovar."]}


def _review(ws: Workspace) -> dict[str, Any]:
    approved = ws.evidence("chatbot_approved")
    containment = ws.bot.containment()
    lines = [f"Chatbot {'aprovado' if approved else 'pendente'}; fila de handoff com {len(ws.bot.handoffs())} item(ns); "
             f"contencao medida em {containment['sessions']} sessao(oes): {containment['containment_rate']}."]
    decisions = []
    if approved:
        decisions = ["Fazer o UAT no chat de teste com o dono do atendimento e medir a contencao como linha de base (meta do dono do negocio).",
                     ai.answers_step(ws.kb),
                     "Escolher com a empresa o canal e o destino do handoff (chatbot_channels do ADR); a conexao entra por ferramenta MCP aprovada.",
                     "Promover pelo CI/CD com aprovador (synapse_ci.py pipeline)."]
    return {"summary": lines, "facts": {"approved": approved, "containment": containment}, "decisions": decisions}


ANALYSES = {
    **{k: v for k, v in ai.ANALYSES.items() if k in {"corpus", "architecture", "index", "questions", "retrieval", "knowledge_approval"}},
    "design": _design,
    "conversations": _conversations,
    "dialog": _dialog,
    "chatbot_approval": _chatbot_approval,
    "review": _review,
}
EVIDENCE = {"knowledge_ready", "index_built", "questions_ready", "rag_evaluated", "index_approved",
            "chatbot_designed", "conversations_ready", "chatbot_evaluated", "chatbot_approved", "delivered"}
