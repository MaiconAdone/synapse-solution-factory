"""'Pergunte a IA' in Synapse Studio: questions go through the LlmGateway.

The gateway picks tier and budget, blocks secrets and personal data, applies
output guardrails and records tokens and cost. The context is the module
catalog (stable, cacheable) plus the project's journey summary (dynamic).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.synapse_lib import universes as registry
from scripts.synapse_lib.llm_gateway import LlmAdapter, LlmGateway, LlmRequest

STABLE = (
    "Voce e o assistente do Synapse Studio, a interface da fabrica de solucoes Synapse para empresas de medio porte. "
    "Responda em portugues, de forma curta e pratica. Explique a jornada, o proximo passo e o que exige aprovacao. "
    "Nunca invente dados do cliente, ferramentas ou resultados; quando faltar informacao, diga o que perguntar. "
    "Bancos das empresas sao somente leitura; prod exige o aprovador nomeado."
)


def stable_context(root: Path) -> str:
    modules = "\n".join(f"- {item['label']} ({item['id']}): {item['description']}" for item in registry.modules(root))
    return f"{STABLE}\n\nModulos da jornada:\n{modules}"


class StudioAssistant:
    def __init__(self, root: Path, policy: dict[str, Any], adapters: dict[str, LlmAdapter] | None = None) -> None:
        self.root = root
        self.settings = policy["assistant"]
        self._adapters = adapters

    def _gateway(self) -> LlmGateway:
        adapters = self._adapters
        if adapters is None:
            from scripts.synapse_lib.llm_gateway import AnthropicAdapter  # noqa: PLC0415 - optional dependency

            adapters = {"anthropic": AnthropicAdapter()}
        return LlmGateway(adapters, root=self.root)

    def ask(self, question: str, journey_summary: str = "") -> dict[str, Any]:
        question = (question or "").strip()
        if not question:
            return {"status": "invalid", "text": "Escreva uma pergunta."}
        if len(question) > int(self.settings["max_question_chars"]):
            return {"status": "invalid", "text": "Pergunta longa demais; resuma em ate 2000 caracteres."}
        try:
            gateway = self._gateway()
        except Exception:  # noqa: BLE001 - missing SDK or key: explain instead of failing
            return {
                "status": "unavailable",
                "text": "IA indisponivel: instale o SDK (pip install anthropic) e defina ANTHROPIC_API_KEY no ambiente do servidor.",
            }
        result = gateway.complete(
            LlmRequest(
                task_type=self.settings["task_type"],
                user_message=question,
                stable_context=stable_context(self.root),
                dynamic_context=[journey_summary] if journey_summary else [],
                agent_id=self.settings["agent_id"],
                prompt_id="studio-ask",
                prompt_version="1",
                profile=self.settings["profile"],
            )
        )
        return {
            "status": result["outcome"],
            "text": result.get("text", ""),
            "model": result.get("model"),
            "estimated_cost_usd": result.get("estimated_cost_usd"),
        }
