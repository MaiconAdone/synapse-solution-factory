"""What happened to each approved forecast: kept at the approval, compared when the period closes.

Mixed into MlProject. The history holds totals per period only. Nothing here approves a
model: the daily routine (operations/forecast_followup.py) prepares and the owner decides.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

from scripts.synapse_lib.ml_workflow import forecasting as fc
from scripts.synapse_lib.ml_workflow.forecasting_project import parse_period
from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError

CHECK_COLUMNS = ["periodo", "realizado", "previsto", "minimo", "maximo", "erro", "na_faixa"]


def period_end(label: str) -> date:
    """Last day of a month (2026-07) or of a week (its Monday)."""
    start = parse_period(label)
    assert start is not None
    return fc._following(start, [start if len(label) == 7 else date(2024, 1, 2)]) - timedelta(days=1)


def acceptable_error(spec: dict[str, Any]) -> float | None:
    """The owner's limit as a fraction (0.15 = 15%); None while the owner has not set it."""
    value = spec.get("acceptable_error")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < 1:
        raise UnsupervisedError("acceptable_error in ml/model_spec.json is a fraction between 0 and 1 (0.15 means 15%)")
    return float(value)


class TrackingMixin:
    """Needs the attributes and helpers of MlProject and ForecastMixin."""

    policy: dict[str, Any]
    store: Any
    root: Any

    @property
    def tracking(self) -> dict[str, Any] | None:
        rules: dict[str, Any] | None = self.policy.get("forecasting", {}).get("tracking")
        return rules

    def forecast_history(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        """Approved forecasts of this series, from the one that knew less to the one that knew more."""
        path = self.root / (self.tracking or {}).get("history", "-")
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        kept = [e for e in (json.loads(line) for line in lines if line.strip()) if (e["dataset"], e["target"]) == (spec["dataset"], spec["target"])]
        return sorted(kept, key=lambda e: (e["last_period"], e["approved_at"]))

    def valid_until(self, spec: dict[str, Any], evaluation: dict[str, Any]) -> str:
        days = (self.tracking or {}).get("grace_days", {}).get(spec["frequency"], 0)
        return (period_end(evaluation["forecast"][0]["period"]) + timedelta(days=int(days))).isoformat()

    def remember_forecast(self, spec: dict[str, Any], evaluation: dict[str, Any], approval: dict[str, Any]) -> None:
        known = {(e["model_id"], e["dataset_version"]) for e in self.forecast_history(spec)}  # the id alone repeats within a second
        if not self.tracking or (approval["model_id"], approval["dataset_version"]) in known:
            return
        _, _, labels, _ = self.series_of(spec)  # type: ignore[attr-defined]
        path = self.root / self.tracking["history"]
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "model_id": approval["model_id"], "approved_by": approval["confirmed_by"], "approved_at": approval["confirmed_at"],
                "dataset": spec["dataset"], "target": spec["target"], "frequency": spec["frequency"], "dataset_version": approval["dataset_version"],
                "algorithm": approval["algorithm"], "last_period": labels[-1], "valid_until": self.valid_until(spec, evaluation),
                "periods": evaluation["forecast"]}, ensure_ascii=False) + "\n")

    def forecast_checks(self, spec: dict[str, Any], history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """One line per closed period that some approved forecast had announced; the most recent one answers for it."""
        y, _, labels, _ = self.series_of(spec)  # type: ignore[attr-defined]
        announced = {f["period"]: (entry, step, f) for entry in history for step, f in enumerate(entry["periods"], 1)}
        checks = []
        for index, (label, value) in enumerate(zip(labels, y)):
            if label in announced:
                entry, step, f = announced[label]
                actual = float(value)
                checks.append({"index": index, "period": label, "actual": round(actual, 2), "forecast": f["value"], "low": f["low"], "high": f["high"],
                               "error": round(abs(actual - f["value"]) / abs(actual), 4) if actual else None,
                               "inside": bool(f["low"] <= actual <= f["high"]), "periods_ahead": step, "model_id": entry["model_id"]})
        return checks

    def track(self, today: date | None = None) -> dict[str, Any]:
        """Closed periods against the approved forecasts, whether the current one expired, and what deserves an alert."""
        spec, rules = self.spec(), self.tracking  # type: ignore[attr-defined]
        if not spec.get("frequency") or not rules:
            raise UnsupervisedError("track is for an approved sales forecast (init --task forecasting)")
        approval, evaluation = self.approval(), self.evaluation()  # type: ignore[attr-defined]
        if approval and evaluation:
            self.remember_forecast(spec, evaluation, approval)  # also covers forecasts approved before the history existed
        history = self.forecast_history(spec)
        if not history:
            return {"status": "no_approved_forecast", "dataset": spec["dataset"], "checks": [], "alerts": []}
        checks, limit, current = self.forecast_checks(spec, history), acceptable_error(spec), history[-1]
        _, _, labels, _ = self.series_of(spec)  # type: ignore[attr-defined]
        alerts: list[dict[str, str]] = []

        def alert(kind: str, period: str, detail: str) -> None:
            alerts.append({"kind": kind, "period": period, "detail": detail})

        run = int(rules["misses_in_a_row"])
        recent = checks[-run:]
        if len(recent) == run and not any(c["inside"] for c in recent) and recent[-1]["index"] - recent[0]["index"] == run - 1:
            alert("forecast_outside_range", recent[-1]["period"], f"sales left the range in {run} periods in a row: {', '.join(c['period'] for c in recent)}")
        window = [c["error"] for c in checks[-int(rules["error_window"][spec["frequency"]]):] if c["error"] is not None]
        average = round(sum(window) / len(window), 4) if window else None
        if limit is not None and average is not None and len(window) >= int(rules["min_periods_for_error"]) and average > limit:
            alert("forecast_error_above_limit", checks[-1]["period"], f"average error of {average:.1%} in the last {len(window)} closed periods; the owner accepts {limit:.0%}")
        closed = labels[-1] > current["last_period"]
        late = (today or date.today()).isoformat() > current["valid_until"]
        if closed or late:
            why = f"{labels[-1]} closed after the approval" if closed else f"no newer sales reached the series since {current['last_period']}"
            alert("forecast_expired", labels[-1] if closed else f"{current['last_period']}+", f"{why}; the forecast in use was approved with sales until {current['last_period']}")
        return {"status": "expired" if closed or late else "current", "dataset": spec["dataset"], "frequency": spec["frequency"], "model_id": current["model_id"],
                "last_closed_period": labels[-1], "forecast_made_with_sales_until": current["last_period"], "valid_until": current["valid_until"],
                "checks": [{k: v for k, v in c.items() if k != "index"} for c in checks], "average_error": average, "periods_in_average": len(window),
                "inside_range": sum(c["inside"] for c in checks), "acceptable_error": limit, "alerts": alerts}

    def write_checks(self, spec: dict[str, Any], checks: list[dict[str, Any]]) -> str | None:
        """The comparison as a curated dataset, for the dashboard; None while no announced period has closed."""
        if not checks:
            return None
        layer = self.policy["data"]["layer"]
        version = self.store.current_version(layer, spec["dataset"])
        rows = [[c["period"], c["actual"], c["forecast"], c["low"], c["high"], "" if c["error"] is None else c["error"], int(c["inside"])] for c in checks]
        written = self.store.write_rows(layer, f"{spec['dataset'][:48]}_forecast_check", CHECK_COLUMNS, rows,
                                        parents=[{"layer": layer, "dataset": spec["dataset"], "version": version}],
                                        transformations=[{"step": "ml_forecast_check", "reason": "approved forecasts compared with the closed periods", "model_id": checks[-1]["model_id"]}])
        return str(written["dataset"])
