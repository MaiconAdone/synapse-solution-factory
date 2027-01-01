"""Daily step of an approved sales forecast: when a period closes, refresh the series, compare, prepare the next one.

It stops at the approval: training leaves a candidate, and only the owner's confirm
puts it in use. Each alert is raised once per period, however often the routine runs.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Callable

Refresh = Callable[[str], "str | None"]
NEXT = ('python scripts/synapse_ml.py track; python scripts/synapse_ml.py confirm --approver "<dono do modelo>"; '
        "python scripts/synapse_ml.py export; python scripts/synapse_analytics.py dashboard")


def _reason(error: Exception) -> str:
    return str(error) if isinstance(error, ValueError) else type(error).__name__  # a driver's message may carry the server's address


def follow_up(root: Path, refresh: Refresh, render: Callable[[], Any] | None = None, today: date | None = None) -> dict[str, Any] | None:
    """None when the project has no forecast. refresh(dataset) republishes the series and names it; None when the warehouse does not feed it."""
    from scripts.synapse_lib.ml_workflow import MlError, MlProject  # noqa: PLC0415
    from scripts.synapse_lib.ml_workflow.forecast_tracking import period_end  # noqa: PLC0415
    from scripts.synapse_lib.ml_workflow.forecasting import _following  # noqa: PLC0415
    from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError  # noqa: PLC0415

    today = today or date.today()
    project = MlProject(root)
    if not project.spec_path.exists() or not project.tracking or not project.spec().get("frequency"):
        return None
    spec = project.spec()
    report = project.track(today)
    if report["status"] == "no_approved_forecast":
        return {"status": report["status"], "alerts": []}
    problems: list[dict[str, str]] = []
    _, starts, labels, _ = project.series_of(spec)
    upcoming = _following(starts[-1], starts).isoformat()[: len(labels[-1])]
    if period_end(upcoming) < today:  # only then the warehouse may have something new to say
        try:
            served = refresh(spec["dataset"])
            if served and served != spec["dataset"]:
                problems.append({"kind": "forecast_series_changed", "period": upcoming, "detail": f"the warehouse now writes {served}: redo the forecast with init --force --dataset {served} --task forecasting"})
        except Exception as error:  # noqa: BLE001 - the comparison goes on with the sales already published
            problems.append({"kind": "forecast_refresh_failed", "period": upcoming, "detail": _reason(error)})
        report = project.track(today)
    prepared: dict[str, Any] | None = None
    if report["last_closed_period"] > report["forecast_made_with_sales_until"]:
        try:
            evaluation = project.evaluation() or project.train()
            prepared = {"passed": evaluation["passed"], "algorithm": evaluation["chosen"]["algorithm"], "error_in_tests": evaluation["chosen"]["metrics"]["wape"],
                        "forecast": evaluation["forecast"], "reasons": evaluation["reasons"], "next": NEXT if evaluation["passed"] else None}
            refused = "; ".join(evaluation["reasons"])
        except (MlError, UnsupervisedError) as error:
            refused = str(error)
        if refused:
            problems.append({"kind": "forecast_refused", "period": report["last_closed_period"], "detail": f"no new forecast to approve: {refused}"})
    alerts = [*report["alerts"], *problems]
    path = root / project.tracking["report"]
    before = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    raised = list(before.get("raised", []))
    fresh = [a for a in alerts if f"{a['kind']}:{a['period']}" not in raised]
    raised += [f"{a['kind']}:{a['period']}" for a in fresh]
    status = "awaiting_approval" if prepared and prepared["passed"] else report["status"]
    result = {**report, "schema": "synapse-forecast-tracking.v1", "checked_on": today.isoformat(), "status": status, "alerts": alerts, "new_alerts": fresh, "prepared": prepared}
    project.write_checks(spec, report["checks"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**result, "raised": raised[-200:]}, indent=2, ensure_ascii=False), encoding="utf-8")
    if render and (fresh or report["checks"] != before.get("checks", [])):
        try:
            render()
            result["dashboard"] = "updated"
        except Exception as error:  # noqa: BLE001 - the dashboard is a view; the comparison is already saved
            result["dashboard"] = f"not updated: {_reason(error)}"
    return result
