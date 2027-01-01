"""AI crew (RAG and agents): evidence of each step and the specialists' analyses.

Reads only artifacts of the project folder (workdir) through KnowledgeBase and
AgentReadiness. Parameters shown to people come from the book-based policies
(rag_scalability_policy.json, quality_gates.yaml, agent contracts) - never
hard-coded here. Analyses carry metrics, paths and names - never document text.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.synapse_lib.agent_readiness import AgentReadiness, AgentReadinessError
from scripts.synapse_lib.knowledge_base import KnowledgeBase, KnowledgeBaseError


class Workspace:
    def __init__(self, workdir: Path, params: dict[str, str]) -> None:
        self.workdir = workdir
        self.params = params
        self.kb = KnowledgeBase(workdir)
        self.agents = AgentReadiness(workdir)

    def halted(self) -> bool:
        return False

    def _spec(self) -> dict[str, Any] | None:
        try:
            return self.kb.spec()
        except KnowledgeBaseError:
            return None

    def _safe(self, method: str) -> dict[str, Any] | None:
        try:
            return getattr(self.kb if not method.startswith("agents_") else self.agents, method.removeprefix("agents_"))()
        except (KnowledgeBaseError, AgentReadinessError, ValueError, OSError):
            return None

    def index_current(self) -> bool:
        latest = self.kb.latest()
        if not latest or self._spec() is None:
            return False
        manifest_path = self.kb.index_root / latest / "manifest.json"
        manifest = self.kb.manifest(latest)
        documents = self.kb.inventory()["documents"]
        newest = max(((self.workdir / d["path"]).stat().st_mtime for d in documents), default=0)
        known = manifest["documents"] + len(manifest.get("failed_documents", []))
        return manifest["spec_hash"] == self.kb.spec_hash() and newest <= manifest_path.stat().st_mtime and known == len(documents)

    def evidence(self, kind: str) -> bool:
        if kind == "knowledge_ready":
            return self._spec() is not None and bool(self.kb.inventory()["documents"])
        if kind == "index_built":
            return self.index_current()
        if kind == "questions_ready":
            return len(self.kb.questions()) >= int(self.kb.policy["questions"]["min_questions"])
        if kind == "rag_evaluated":
            return self.index_current() and bool((self._safe("evaluation") or {}).get("passed"))
        if kind == "index_approved":
            return self.index_current() and self._safe("approval") is not None
        if kind == "agents_defined":
            return self.agents.agents_path.exists()
        if kind == "agents_ready":
            return bool((self._safe("agents_readiness") or {}).get("passed"))
        if kind == "tools_approved":
            return self._safe("agents_approval") is not None
        if kind == "delivered":
            return self.evidence("index_approved") and self.evidence("tools_approved")
        raise ValueError(f"unknown evidence {kind}")


def analyse(kind: str, ws: Workspace) -> dict[str, Any]:
    return ANALYSES[kind](ws)


def _corpus(ws: Workspace) -> dict[str, Any]:
    inventory = ws.kb.inventory()
    docs, skipped = inventory["documents"], inventory["skipped"]
    lines = [f"{len(docs)} documento(s) suportado(s) em {ws.kb.policy['project_files']['corpus']}/; {len(skipped)} ignorado(s)."]
    lines += [f"ignorado: {s['path']} ({s['reason']})" for s in skipped[:8]]
    spec = ws._spec() or {}
    decisions = [] if docs else [f"Colocar os documentos confiaveis em {ws.kb.policy['project_files']['corpus']}/ "
                                 f"({', '.join(ws.kb.policy['formats'])})."]
    missing = [name for name in ("owner", "audience") if not spec.get(name)]
    if spec and missing:
        decisions.append("Dizer quem e o dono dos documentos e quem pergunta: python scripts/synapse_rag.py define --owner \"...\" --audience \"...\"")
    if spec and not spec.get("folder_permissions") and not spec.get("default_permissions"):
        decisions.append("Confirmar se todos os documentos sao publicos para quem usa ou definir folder_permissions.")
    if any("multimodal" in s["reason"] for s in skipped):
        decisions.append("Ha imagem ou audio: confirmar architecture.multimodal no rag_spec e instalar requirements-multimodal.txt (leitura local).")
    waiting = [item["id"] for item in ws.kb.media().review_items() if ws.kb.media().pending(item)] if ws.kb.multimodal() else []
    if waiting:
        decisions.append(f"Revisar {len(waiting)} trecho(s) de imagem, PDF escaneado ou audio em {ws.kb.policy['multimodal']['review_file']} "
                         "(ficam fora do indice ate alguem aceitar).")
    return {"summary": lines, "facts": {"documents": len(docs), "skipped": skipped, "media_pending_review": len(waiting)}, "decisions": decisions}


def _architecture(ws: Workspace) -> dict[str, Any]:
    spec = ws._spec() or {}
    chunking, retrieval = ws.kb.chunking, ws.kb.retrieval
    lines = [f"Chunking {chunking['strategy']}: {chunking['chunk_size_tokens']} tokens, sobreposicao {chunking['chunk_overlap_tokens']}.",
             f"Recuperacao {retrieval['default_mode']}: {retrieval['dense_candidates']} densos + {retrieval['lexical_candidates']} lexicais, "
             f"{retrieval['fusion']} (k={retrieval['rrf_k']}), top {retrieval['final_top_k']}, rerank so abaixo de "
             f"{retrieval['rerank_only_when_confidence_below']} de confianca, filtro de acesso antes do ranking.",
             f"Indice {ws.kb.lifecycle['naming']} servido por alias, blue/green, sem misturar modelos de embedding.",
             f"Embedder: {spec.get('embedder') or ws.kb.policy['embedders']['default']}.",
             "Arquiteturas: " + ", ".join(f"{k}={v}" for k, v in (ws._safe("architecture") or {}).items())
             + " (escada em rag_policy.json#architectures: hibrido -> reranking -> corrective -> HyDE -> Self-RAG -> GraphRAG -> agentic; multimodal para imagem, audio e PDF escaneado).",
             f"Gates: recall@{int(ws.kb.gates.get('k', 0))} >= {ws.kb.gates.get('recall_at_k_min')}, MRR >= {ws.kb.gates.get('mrr_min')}, "
             f"nDCG >= {ws.kb.gates.get('ndcg_at_k_min')}; fidelidade >= {ws.kb.gates.get('faithfulness_min')} nas respostas, com citacao."]
    pending = [name for name, value in (spec.get("required_user_decisions") or {}).items() if value in (None, "")]
    decisions = [f"Antes do vector DB de producao, responder: {', '.join(pending)}."] if pending else []
    if (spec.get("embedder") or "hashing") == "hashing":
        decisions.append("Embedder offline (lexical) serve para testes; decidir o provedor de producao e a aprovacao para enviar conteudo.")
    return {"summary": lines, "facts": {"pending_user_decisions": pending}, "decisions": decisions}


def _index(ws: Workspace) -> dict[str, Any]:
    latest = ws.kb.latest()
    if not latest:
        return {"summary": ["Sem indice ainda."], "facts": {}, "decisions": []}
    m = ws.kb.manifest(latest)
    lines = [f"Versao {latest}: {m['documents']} documentos, {m['chunks']} chunks ({m['embedded']} novos, {m['reused_vectors']} reaproveitados).",
             f"Servindo: {ws.kb.serving() or 'nenhuma (aguarda aprovacao)'}."]
    if m.get("redactions"):
        lines.append("mascarado antes do embedding: " + ", ".join(f"{k} x{v}" for k, v in m["redactions"].items()))
    decisions = [f"Corrigir {f['path']}: {f['reason']}" for f in m.get("failed_documents", [])]
    if any(k.startswith("secret:") for k in m.get("redactions", {})):
        decisions.append("Ha segredos em documentos: remova-os da fonte e troque as credenciais expostas.")
    return {"summary": lines, "facts": {"version": latest, "chunks": m["chunks"]}, "decisions": decisions}


def _questions(ws: Workspace) -> dict[str, Any]:
    questions = ws.kb.questions()
    drafts = sum(1 for q in questions if q.get("status") == "draft")
    minimum = int(ws.kb.policy["questions"]["min_questions"])
    lines = [f"{len(questions)} perguntas de referencia ({drafts} rascunho); minimo {minimum}."]
    decisions = []
    if drafts:
        decisions.append("O dono do conhecimento revisa os rascunhos e escreve as perguntas reais de quem usa (status: reviewed).")
    if len(questions) < minimum:
        decisions.append(f"Completar ao menos {minimum} perguntas com a fonte esperada.")
    return {"summary": lines, "facts": {"questions": len(questions), "drafts": drafts}, "decisions": decisions}


def _retrieval(ws: Workspace) -> dict[str, Any]:
    record = ws._safe("evaluation")
    if not record:
        return {"summary": ["Sem avaliacao da versao atual do indice."], "facts": {}, "decisions": []}
    m = record["metrics"]
    lines = [f"Avaliacao {'passou' if record['passed'] else 'falhou'} em k={record['k']}: recall {m['recall_at_k']}, MRR {m['mrr']}, "
             f"nDCG {m['ndcg_at_k']}, precisao de contexto {m['context_precision']}.",
             f"Vazamentos de acesso: {m['acl_leaks']}; respostas vazias {m['empty_result_rate']:.0%}; baixa confianca "
             f"{m['low_confidence_rate']:.0%}; p95 {m['p95_latency_ms']} ms."]
    decisions = [f"Resolver: {reason}" for reason in record["reasons"]]
    decisions += [f"Proximo degrau: {r['label']} ({r['reason']}); para ativar: {r['enable']}." for r in record.get("recommendations", [])]
    if record["failed_questions"]:
        decisions.append(f"Revisar perguntas sem a fonte esperada no top k: {', '.join(map(str, record['failed_questions'][:8]))}.")
    if record.get("architecture_steps"):
        lines.append("passos aplicados: " + ", ".join(f"{k} x{v}" for k, v in record["architecture_steps"].items()))
    return {"summary": lines, "facts": {"passed": record["passed"], "metrics": m, "recommendations": record.get("recommendations", [])},
            "decisions": decisions}


def _knowledge_approval(ws: Workspace) -> dict[str, Any]:
    record = ws._safe("approval")
    if record:
        return {"summary": [f"Indice {record['index_version']} aprovado por {record['confirmed_by']} e servindo pelo alias."],
                "facts": {"approved": True}, "decisions": []}
    return {"summary": ["Indice aguarda o dono do conhecimento."], "facts": {"approved": False},
            "decisions": ["Revisar metricas, perguntas e permissoes com o dono do conhecimento e aprovar (troca o alias)."]}


def _agents(ws: Workspace) -> dict[str, Any]:
    try:
        document = ws.agents.agents()
    except AgentReadinessError:
        return {"summary": ["Sem config/solution_agents.json ainda."], "facts": {}, "decisions": []}
    agents = document.get("agents", [])
    lines = [f"Arquitetura {document.get('architecture')}: {len(agents)} agente(s)."]
    lines += [f"{a.get('agent_id')}: dono {a.get('owner_role')}, risco {a.get('risk_level')}, autoridade {a.get('authority_level')}, "
              f"ferramentas {', '.join(a.get('tools', [])) or 'nenhuma'}" for a in agents[:8]]
    decisions = ["Confirmar objetivo, criterio de sucesso e escalonamento de cada agente (Agent Blueprint Contract).",
                 "Manter um agente so, a menos que RAG e acoes exijam especialistas (orquestrador-especialista)."]
    return {"summary": lines, "facts": {"architecture": document.get("architecture"), "agents": len(agents)}, "decisions": decisions}


def _readiness(ws: Workspace) -> dict[str, Any]:
    record = ws._safe("agents_readiness")
    if not record:
        return {"summary": ["Sem verificacao dos agentes para a versao atual."], "facts": {}, "decisions": []}
    ev = record["agent_eval"]
    lines = [f"Verificacao {'passou' if record['passed'] else 'falhou'}: contrato {'ok' if not record['blueprint_problems'] else 'com problemas'}, "
             f"harness {'pronto' if record['harness']['ready'] else 'incompleto'} ({record['harness']['score']:.0%}), "
             f"pass^k {ev['metrics']['pass_hat_k']} (minimo {ev['gate_pass_hat_k_min']}, runner {ev['runner']})."]
    lines += [f"ferramenta {t['tool']}: {t['status']}, efeito colateral {t['side_effect']}, aprovacao {t['approval_required']}"
              for t in record["tool_inventory"][:10]]
    decisions = [f"Resolver: {reason}" for reason in record["reasons"]]
    if ev["runner"] == "reference_runner":
        decisions.append("Plugar o agente real no eval (run_evals.py agent --runner modulo:funcao) antes de producao.")
    if record["example_tools"]:
        decisions.append(f"Substituir as ferramentas de exemplo ({', '.join(record['example_tools'])}) por ferramentas reais confirmadas.")
    return {"summary": lines, "facts": {"passed": record["passed"]}, "decisions": decisions}


def _tools_approval(ws: Workspace) -> dict[str, Any]:
    record = ws._safe("agents_approval")
    if record:
        return {"summary": [f"Ferramentas e permissoes aprovadas por {record['confirmed_by']}."], "facts": {"approved": True}, "decisions": []}
    return {"summary": ["Inventario de ferramentas aguarda aprovacao."], "facts": {"approved": False},
            "decisions": ["Confirmar inventario, permissoes e matriz de aprovacao das ferramentas e aprovar."]}


def answers_step(kb: Any) -> str:
    """Faithfulness of the generated answers: the measured result, or the command for the person (paid, external)."""
    from scripts.synapse_lib.knowledge_base.answer_eval import AnswerEvaluator

    record = AnswerEvaluator(kb).current()
    gate = kb.gates.get("faithfulness_min")
    if record:
        return (f"Fidelidade medida com {record['answer_model']}: {record['metrics']['faithfulness']} (minimo {gate}), "
                f"{'passou' if record['passed'] else 'falhou: ' + '; '.join(record['reasons'])}.")
    return (f"Medir a fidelidade das respostas geradas (>= {gate}, com citacao): synapse_rag.py answers mostra o custo; "
            "uma pessoa autoriza com --approver.")


def _review(ws: Workspace) -> dict[str, Any]:
    delivered = ws.evidence("delivered")
    lines = [f"Indice {'aprovado' if ws.evidence('index_approved') else 'pendente'}; ferramentas "
             f"{'aprovadas' if ws.evidence('tools_approved') else 'pendentes'}."]
    decisions = []
    if delivered:
        decisions = [answers_step(ws.kb),
                     "Registrar o gateway MCP no .mcp.json do projeto (templates/mcp/mcp.example.json) com o inventario aprovado.",
                     "Promover pelo CI/CD com aprovador (synapse_ci.py pipeline) e fazer o UAT com o dono do conhecimento."]
    return {"summary": lines, "facts": {"ready_for_answers_eval": delivered}, "decisions": decisions}


ANALYSES = {
    "corpus": _corpus,
    "architecture": _architecture,
    "index": _index,
    "questions": _questions,
    "retrieval": _retrieval,
    "knowledge_approval": _knowledge_approval,
    "agents": _agents,
    "readiness": _readiness,
    "tools_approval": _tools_approval,
    "review": _review,
}
EVIDENCE = {"knowledge_ready", "index_built", "questions_ready", "rag_evaluated", "index_approved", "agents_defined",
            "agents_ready", "tools_approved", "delivered"}
