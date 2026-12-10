"""QA plan drafted from the ADR (config/business_solution_analysis.json).

The plan lists scope, risks (pending decisions of every ADR section), test types
from the universe capabilities, the QC gates the local CI/CD already enforces and
draft acceptance criteria (Dado / Quando / Entao) with the evidence that verifies
each one. It stays a draft until the user confirms it in chat.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib import universes as universe_registry


def _load(root: Path, relative: str) -> dict[str, Any]:
    path = root / relative
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / relative
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


def normalize_risk(value: str | None, policy: dict[str, Any]) -> str:
    aliases = policy["uat"]["risk_aliases"]
    text = (value or "").strip().lower()
    text = text.replace("é", "e").replace("í", "i")
    return aliases.get(text, "unknown")


def uat_required(risk: str, policy: dict[str, Any]) -> bool:
    return risk in {policy["uat"]["risk_aliases"].get(item, item) for item in policy["uat"]["required_for_prod_when_risk"]}


def _pending_decisions(analysis: dict[str, Any]) -> list[dict[str, str]]:
    found = []
    for section, value in analysis.items():
        if not isinstance(value, dict):
            continue
        candidates = list(value.get("pending_user_decisions", []))
        plan = value.get("plan")
        if isinstance(plan, dict):
            candidates += plan.get("pending_user_decisions", [])
        found += [{"section": section, "decision": str(item)} for item in dict.fromkeys(candidates)]
    return found


def build_plan(analysis: dict[str, Any], root: Path, policy: dict[str, Any]) -> dict[str, Any]:
    universe = analysis.get("effective_universe") or universe_registry.default_universe(root)
    capabilities = universe_registry.get(universe, root)["capabilities"]
    cicd = _load(root, "config/cicd_policy.json")
    context = analysis.get("dialog_context", {})
    risk = normalize_risk(context.get("risk_level"), policy)
    needs_uat = uat_required(risk, policy)
    eval_gates = list(cicd.get("evals_by_universe", {}).get(universe, []))

    test_types: list[str] = []
    for capability, enabled in capabilities.items():
        if enabled:
            test_types += policy["test_types_by_capability"].get(capability, [])

    primary = [f"eval:{mode}" for mode in eval_gates if mode != "data_quality"] or ["manual:validar a metrica de sucesso com o usuario"]
    criteria = [
        {
            "id": "AC-001",
            "title": "Metrica de sucesso do negocio",
            "given": "a versao candidata promovida para staging",
            "when": "os gates de avaliacao do universo rodam no CI/CD local",
            "then": context.get("success_metric_or_acceptance_criteria") or "<confirmar a metrica de sucesso com o usuario>",
            "source": "briefing.success_metric_or_acceptance_criteria",
            "verified_by": primary,
        },
        {
            "id": "AC-002",
            "title": "Dados confiaveis antes do uso",
            "given": "as fontes de dados declaradas do projeto",
            "when": "o QA de dados diagnostica as tabelas usadas",
            "then": "nenhuma tabela usada tem problema critico e os altos estao tratados ou aceitos",
            "source": "config/data_quality_policy.json",
            "verified_by": ["eval:data_quality"],
        },
    ]
    if capabilities.get("ml"):
        criteria.append({
            "id": f"AC-{len(criteria) + 1:03d}",
            "title": "Modelo sem vazamento e estavel por segmento",
            "given": "o conjunto de teste separado do treino",
            "when": "o QA de ML roda",
            "then": "sem vazamento treino/teste, diferenca por segmento dentro do limite, calibrado e reproduzivel",
            "source": "config/qa_policy.json ml_qa",
            "verified_by": ["eval:ml_qa"],
        })
    if capabilities.get("analytics"):
        criteria.append({
            "id": f"AC-{len(criteria) + 1:03d}",
            "title": "KPIs corretos e graficos honestos",
            "given": "a versao curada dos dados",
            "when": "os KPIs e o dashboard sao gerados",
            "then": "cada KPI bate com o recalculo em SQL, os graficos seguem as regras de visualizacao e os dados estao atualizados",
            "source": "config/analytics_policy.json",
            "verified_by": ["eval:analytics"],
        })
    if capabilities.get("ai"):
        criteria.append({
            "id": f"AC-{len(criteria) + 1:03d}",
            "title": "Agentes governados e respostas seguras",
            "given": "os casos de ferramentas e os guardrails do projeto",
            "when": "os agentes executam em tentativas repetidas",
            "then": "ferramenta certa, aprovacoes respeitadas (pass^k) e nenhuma resposta com dado pessoal ou sem fonte",
            "source": "config/harness_engineering_policy.json",
            "verified_by": ["eval:agent", "eval:rag"],
        })
    criteria.append({
        "id": f"AC-{len(criteria) + 1:03d}",
        "title": "Liberacao para producao",
        "given": "a versao em staging",
        "when": "for promovida para producao",
        "then": "sem defeitos criticos abertos" + (" e com UAT aceito por aprovador nomeado" if needs_uat else ""),
        "source": "config/qa_policy.json release_checks_for_prod",
        "verified_by": ["uat"] if needs_uat else ["manual:revisao da liberacao pelo responsavel"],
    })
    for criterion in criteria:
        criterion["status"] = "draft"

    return {
        "schema": "synapse-qa-plan.v1",
        "status": "draft_pending_user_confirmation",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "project": analysis.get("project", {}).get("name") if isinstance(analysis.get("project"), dict) else analysis.get("project"),
        "universe": universe,
        "risk_level": risk,
        "uat_required_for_prod": needs_uat,
        "scope": {
            "goal": context.get("project_goal", ""),
            "business_problem": context.get("business_problem", ""),
            "solution_stack": analysis.get("solution_stack", []),
        },
        "risks": _pending_decisions(analysis),
        "test_types": list(dict.fromkeys(test_types)),
        "qc_gates": {
            "evals": eval_gates,
            "smoke": cicd.get("smoke", {}).get("evals_by_universe", {}).get(universe, []),
            "release_checks_for_prod": policy["release_checks_for_prod"],
        },
        "acceptance_criteria": criteria,
    }


def render_plan(plan: dict[str, Any]) -> str:
    lines = [
        f"# Plano de QA - {plan.get('project') or 'projeto'}",
        "",
        f"- Status: {plan['status']}",
        f"- Universo: {plan['universe']} | Risco: {plan['risk_level']} | UAT para prod: {'obrigatorio' if plan['uat_required_for_prod'] else 'opcional'}",
        f"- Tipos de teste: {', '.join(plan['test_types'])}",
        f"- Gates de QC (evals): {', '.join(plan['qc_gates']['evals'])}",
        "",
        "## Criterios de aceite",
        "",
    ]
    for item in plan["acceptance_criteria"]:
        lines += [
            f"### {item['id']} - {item['title']} ({item['status']})",
            f"- Dado {item['given']}",
            f"- Quando {item['when']}",
            f"- Entao {item['then']}",
            f"- Verificado por: {', '.join(item['verified_by'])}",
            "",
        ]
    lines += ["## Riscos e decisoes pendentes", ""]
    lines += [f"- [{risk['section']}] {risk['decision']}" for risk in plan["risks"]] or ["- nenhum"]
    return "\n".join(lines) + "\n"
