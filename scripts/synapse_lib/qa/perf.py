"""Local latency checks (config/qa_policy.json -> performance): p95 of the FastAPI
health endpoint and of the LLM gateway overhead with a fake adapter. Real load
tests come later, when an environment exists.
"""

from __future__ import annotations

import statistics
import time
from pathlib import Path
from typing import Any, Callable


def p95_ms(action: Callable[[], Any], samples: int) -> float:
    durations = []
    for _ in range(samples):
        started = time.perf_counter()
        action()
        durations.append((time.perf_counter() - started) * 1000)
    return statistics.quantiles(durations, n=20, method="inclusive")[18] if len(durations) > 1 else durations[0]


def run_perf(root: Path, policy: dict[str, Any]) -> dict[str, Any]:
    settings = policy["performance"]
    samples = int(settings["samples"])
    limits = settings["p95_ms_max"]
    results: dict[str, Any] = {}

    try:
        from fastapi.testclient import TestClient  # noqa: PLC0415

        from templates.backend.fastapi_service import create_app  # noqa: PLC0415
    except ImportError:
        results["fastapi_health"] = {"skipped": "fastapi or the service template is not available"}
    else:
        client = TestClient(create_app(gateway=object(), root=root))
        measured = p95_ms(lambda: client.get("/health"), samples)
        results["fastapi_health"] = {"p95_ms": round(measured, 3), "max_ms": limits["fastapi_health"], "passed": measured <= limits["fastapi_health"]}

    from scripts.synapse_lib.llm_gateway import LlmGateway, LlmRequest, LlmResponse  # noqa: PLC0415

    class InstantAdapter:
        provider = "anthropic"

        def complete(self, prompt: dict[str, Any], model: str, max_tokens: int, effort: str | None) -> LlmResponse:
            return LlmResponse(text="ok", model=model, usage={"input_tokens": 1, "output_tokens": 1})

    gateway = LlmGateway({"anthropic": InstantAdapter()}, root=root, provider="anthropic")
    request = LlmRequest(task_type="classification", user_message="classifique", stable_context="regras")
    measured = p95_ms(lambda: gateway.complete(request), samples)
    results["llm_gateway_overhead"] = {"p95_ms": round(measured, 3), "max_ms": limits["llm_gateway_overhead"], "passed": measured <= limits["llm_gateway_overhead"]}
    results["passed"] = all(item.get("passed", True) for item in results.values() if isinstance(item, dict))
    return results
