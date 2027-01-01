"""Continuous data operation: run data QA, compare with the previous run, raise alerts.

Snapshots keep only statistics (row counts, issue keys, null rates, readiness), never
row values. Serious alerts open quarantined cases in the improvement loop.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib.recommendation.signals import load_policy as load_recommendation_policy, table_signals

ProfileFn = Callable[[str], dict[str, Any]]


class OperationsError(ValueError):
    pass


def load_policy(root: Path) -> dict[str, Any]:
    path = root / "config" / "operations_policy.json"
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / "config" / "operations_policy.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8-sig"))
    return data


def snapshot(report: dict[str, Any], recommendation_policy: dict[str, Any]) -> dict[str, Any]:
    tables = {}
    for table in report.get("tables", []):
        tables[table["table"]] = {
            "row_count": table.get("row_count", 0),
            "score": table.get("score"),
            "issues": sorted({f"{i['severity']}|{i['code']}|{i.get('column') or ''}" for i in table.get("issues", [])}),
            "null_rates": {name: stats.get("null_rate") for name, stats in table.get("columns", {}).items()
                           if not name.startswith("__") and stats.get("null_rate") is not None},
            "readiness": table_signals(table, recommendation_policy)["readiness"],
        }
    return {"source": report.get("source"), "generated_at": report.get("generated_at"), "tables": tables}


def compare(previous: dict[str, Any] | None, current: dict[str, Any], policy: dict[str, Any]) -> list[dict[str, Any]]:
    rules, severity = policy["alert_rules"], policy["alert_severity"]
    source = current["source"]
    alerts: list[dict[str, Any]] = []

    def alert(kind: str, table: str | None, detail: str, metric: float | None = None) -> None:
        alerts.append({"source": source, "table": table, "kind": kind, "severity": severity[kind], "detail": detail, "metric": metric})

    for name, table in current["tables"].items():
        old = (previous or {}).get("tables", {}).get(name)
        for key in table["issues"]:
            level, code, column = key.split("|", 2)
            if level not in rules["new_issue_severities"]:
                continue
            if previous is None and level not in rules["first_run_alerts_only"]:
                continue
            if old is None or key not in old["issues"]:
                alert(f"new_{level}_issue", name, f"{code}{' on ' + column if column else ''}")
        if old is None:
            continue
        before, now = old["row_count"] or 0, table["row_count"] or 0
        if before and now < before * (1 - rules["row_count_drop_ratio"]):
            alert("row_count_drop", name, f"rows went from {before} to {now}", (before - now) / before)
        elif before and now > before * rules["row_count_growth_ratio"]:
            alert("row_count_growth", name, f"rows went from {before} to {now}", now / before)
        for column, rate in table["null_rates"].items():
            old_rate = old["null_rates"].get(column)
            if old_rate is not None and rate - old_rate >= rules["null_rate_increase"]:
                alert("null_rate_increase", name, f"{column}: null rate {old_rate:.1%} -> {rate:.1%}", rate - old_rate)
        if old["readiness"] - table["readiness"] >= rules["readiness_drop"]:
            alert("readiness_drop", name, f"readiness {old['readiness']:.2f} -> {table['readiness']:.2f}", old["readiness"] - table["readiness"])
    for name in (previous or {}).get("tables", {}):
        if name not in current["tables"]:
            alert("table_missing", name, "table monitored before is not readable anymore")
    return alerts


class DataOpsMonitor:
    def __init__(self, root: Path, profile: ProfileFn, policy: dict[str, Any] | None = None,
                 capture: Callable[[dict[str, Any]], Any] | None = None, drift: Callable[[dict[str, Any]], dict[str, Any]] | None = None) -> None:
        self.root = root.resolve()
        self.policy = policy or load_policy(self.root)
        self.recommendation_policy = load_recommendation_policy(self.root)
        self.profile = profile
        self.capture = capture
        self.drift = drift
        outputs = self.policy["outputs"]
        self.history_path = self.root / outputs["history"]
        self.alerts_path = self.root / outputs["alerts"]
        self.status_path = self.root / outputs["status"]

    def previous(self, source: str) -> dict[str, Any] | None:
        if not self.history_path.exists():
            return None
        last = None
        for line in self.history_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                record = json.loads(line)
                if record.get("source") == source:
                    last = record
        return last

    def run(self, sources: list[str], drift_pairs: list[dict[str, Any]] | None = None, trigger: str = "manual",
            forecast: dict[str, Any] | None = None) -> dict[str, Any]:
        started = datetime.now(timezone.utc).isoformat()
        alerts: list[dict[str, Any]] = []
        results: list[dict[str, Any]] = []
        for source in sources:
            try:
                report = self.profile(source)
            except Exception as error:  # noqa: BLE001 - an unreachable source is itself an alert
                alerts.append({"source": source, "table": None, "kind": "source_unreachable",
                               "severity": self.policy["alert_severity"]["source_unreachable"], "detail": type(error).__name__, "metric": None})
                results.append({"source": source, "status": "unreachable"})
                continue
            current = snapshot(report, self.recommendation_policy)
            found = compare(self.previous(source), current, self.policy)
            alerts += found
            self._append(self.history_path, {**current, "trigger": trigger, "recorded_at": started})
            results.append({"source": source, "status": "baseline" if self.previous_count(source) == 1 else "compared",
                            "tables": len(current["tables"]), "alerts": len(found)})
        for pair in drift_pairs or []:
            if self.drift is None:
                break
            report = self.drift(pair)
            if report.get("status") == "drift":
                alerts.append({"source": pair.get("name", pair["reference"]), "table": None, "kind": "drift",
                               "severity": self.policy["alert_severity"]["drift"], "detail": f"drift between {pair['reference']} and {pair['current']}", "metric": None})
        for item in (forecast or {}).get("new_alerts", []):
            alerts.append({"source": (forecast or {}).get("dataset", "forecast"), "table": None, "kind": item["kind"],
                           "severity": self.policy["alert_severity"][item["kind"]], "detail": item["detail"], "metric": None})
        for item in alerts:
            self._append(self.alerts_path, {**item, "trigger": trigger, "raised_at": started})
        captured = self._capture(alerts)
        status = {
            "schema": "synapse-operations-status.v1", "run_at": started, "trigger": trigger, "sources": results,
            "alerts": alerts, "critical": sum(1 for a in alerts if a["severity"] == "critical"),
            "improvement_loop_cases": captured, "passed": not any(a["severity"] == "critical" for a in alerts),
        }
        if forecast:
            status["forecast"] = {k: forecast.get(k) for k in ("status", "dataset", "last_closed_period", "average_error", "inside_range", "checks", "prepared", "dashboard")}
        self.status_path.parent.mkdir(parents=True, exist_ok=True)
        self.status_path.write_text(json.dumps(status, indent=2, ensure_ascii=False), encoding="utf-8")
        return status

    def previous_count(self, source: str) -> int:
        if not self.history_path.exists():
            return 0
        return sum(1 for line in self.history_path.read_text(encoding="utf-8").splitlines() if line.strip() and json.loads(line).get("source") == source)

    def _capture(self, alerts: list[dict[str, Any]]) -> int:
        if self.capture is None:
            return 0
        settings = self.policy["improvement_loop"]
        serious = [a for a in alerts if a["severity"] in settings["capture_severities"]]
        for item in serious:
            self.capture({
                "agent_id": settings["agent_id"], "outcome": f"data_regression:{item['kind']}", "quality_passed": False,
                "findings": [f"{item['source']}.{item['table'] or '*'}: {item['detail']}"],
                "response_excerpt": f"{item['severity']} alert from data operations monitor",
            })
        return len(serious)

    @staticmethod
    def _append(path: Path, record: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
