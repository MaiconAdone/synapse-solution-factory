"""Micro-batches (phase 8d): a local loop of incremental runs, each one validated by the 12 gates.

No Kafka and no service: the person starts the loop (or schedules the command) and it stops
on halt, on the first failed gate or on Ctrl+C. Only dev and staging (staging with an
approver and a confirmed model); prod runs only by approved promotion.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib.data_engineering.incremental import is_incremental


def check_stream(policy: dict[str, Any], model: dict[str, Any], env: str, interval: int, approver: str | None) -> None:
    rules = policy["incremental"]["stream"]
    if env not in rules["environments"]:
        raise PermissionError(f"stream runs only in {rules['environments']}; {env} runs by approved promotion")
    if interval < int(rules["min_interval_seconds"]):
        raise ValueError(f"interval must be at least {rules['min_interval_seconds']} seconds")
    if not any(is_incremental(table) for table in model["tables"]):
        raise ValueError("stream needs at least one incremental table (refine --load TABLE=watermark|cdc,...)")
    if env == "staging":
        if model.get("status") != "confirmed":
            raise PermissionError("stream in staging needs a confirmed model")
        if not (approver or "").strip():
            raise PermissionError("stream in staging needs --approver")


def stream(root: Path, policy: dict[str, Any], quality_policy: dict[str, Any], model: dict[str, Any], target: Any,
           open_source: Callable[[], Any], interval: int, approver: str | None = None, max_cycles: int | None = None,
           sleep: Callable[[float], None] = time.sleep, now: datetime | None = None,
           on_cycle: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    from scripts.synapse_lib.data_engineering.service import build_and_validate  # noqa: PLC0415 - service imports this module's users

    check_stream(policy, model, target.env, interval, approver)
    halt_file = root / policy["outputs"]["halt"]
    cycles: list[dict[str, Any]] = []
    stopped = "max cycles reached"
    try:
        while max_cycles is None or len(cycles) < max_cycles:
            if halt_file.exists() or target.halted() is not None:
                stopped = "halt is active"
                break
            result = build_and_validate(root, policy, quality_policy, model, target, open_source, trigger="stream", now=now)
            run, validation = result["run"], result["validation"]
            summary = {"run_id": run["run_id"], "status": run["status"], "passed": validation["passed"], "changes": run.get("changes"),
                       "backfill_pending": any(stats.get("backfill_pending") for stats in run["tables"].values())}
            cycles.append(summary)
            if on_cycle is not None:
                on_cycle(summary)
            if not validation["passed"]:
                stopped = "a gate failed: " + ", ".join(g["gate"] for g in validation["gates"] if not g["passed"])
                break
            if max_cycles is None or len(cycles) < max_cycles:
                sleep(0 if summary["backfill_pending"] else interval)  # backfill slices run back to back
    except KeyboardInterrupt:
        stopped = "interrupted (Ctrl+C)"
    return {"env": target.env, "interval_seconds": interval, "cycles": cycles, "stopped": stopped}
