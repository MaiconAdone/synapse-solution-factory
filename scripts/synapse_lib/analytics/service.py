"""Analytics project service: reads analytics/kpis.json and analytics/dashboard.json,
computes and reconciles KPIs and series from the curated layer, lints the charts,
checks freshness, renders the local dashboard and exports the Power BI kit."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.analytics.dashboard import render_dashboard
from scripts.synapse_lib.analytics.design import lint_chart
from scripts.synapse_lib.analytics.drafts import data_problems
from scripts.synapse_lib.analytics.kpis import AnalyticsError, CuratedTable, compute_forecast, compute_kpi, compute_series, is_fresh, load_policy
from scripts.synapse_lib.analytics.ml_segments import expired_forecast
from scripts.synapse_lib.analytics.powerbi import export_kit
from scripts.synapse_lib.data_layers.store import DatasetStore


class AnalyticsProject:
    def __init__(self, root: Path, policy: dict[str, Any] | None = None, kpis: dict[str, Any] | None = None, dashboard: dict[str, Any] | None = None) -> None:
        self.root = root.resolve()
        self.policy = policy or load_policy(self.root)
        files = self.policy["project_files"]
        self.kpis_doc = kpis if kpis is not None else self._load(files["kpis"], files["kpis_template"])
        self.dashboard_doc = dashboard if dashboard is not None else self._load(files["dashboard"], files["dashboard_template"])
        self.store = DatasetStore(self.root)
        self._tables: dict[str, CuratedTable] = {}
        self._notes: dict[str, str | None] = {}

    def _load(self, relative: str, template: str) -> dict[str, Any]:
        path = self.root / relative
        if not path.exists():
            raise AnalyticsError(f"{relative} not found; start from {template} (python scripts/synapse_analytics.py init)")
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def table(self, dataset: str) -> CuratedTable:
        if dataset not in self._tables:
            self._tables[dataset] = CuratedTable(self.store, dataset)
        return self._tables[dataset]

    def validate_specs(self) -> list[str]:
        problems = []
        aggregations, operators, formats = set(self.policy["aggregations"]), set(self.policy["filter_operators"]), set(self.policy["formats"])
        ids = [spec.get("id") for spec in self.kpis_doc.get("kpis", [])]
        if len(ids) != len(set(ids)):
            problems.append("duplicate KPI ids")
        for spec in self.kpis_doc.get("kpis", []) + [{**c, "measure": c.get("y", {})} for c in self.dashboard_doc.get("charts", [])]:
            name = spec.get("id", "?")
            if spec.get("measure", {}).get("agg") not in aggregations:
                problems.append(f"{name}: aggregation must be one of {sorted(aggregations)}")
            if spec.get("format", "number") not in formats:
                problems.append(f"{name}: format must be one of {sorted(formats)}")
            problems += [f"{name}: operator {f.get('op')} not allowed" for f in spec.get("filters", []) if f.get("op") not in operators]
        known = set(ids)
        problems += [f"dashboard uses unknown KPI {k}" for k in self.dashboard_doc.get("kpis", []) if k not in known]
        return problems

    def problems(self) -> list[str]:
        """Invalid definitions, or datasets and columns the curated layer does not have."""
        return self.validate_specs() or data_problems(self.root, self.policy, self.kpis_doc, self.dashboard_doc)

    def run(self) -> dict[str, Any]:
        problems = self.problems()
        if problems:
            raise AnalyticsError("; ".join(problems))
        kpis = [compute_kpi(self.table(spec["dataset"]), spec) for spec in self.kpis_doc["kpis"]]
        for kpi in kpis:
            kpi["note"] = self.forecast_note(kpi["dataset"])
        shown = {k["id"]: k for k in kpis}
        charts, issues = [], []
        for chart in self.dashboard_doc.get("charts", []):
            table = self.table(chart["dataset"])
            series = compute_series(table, chart)
            issues += lint_chart(chart, len(series), self.policy)
            charts.append({"spec": chart, "series": series, "forecast": compute_forecast(table, chart), "note": self.forecast_note(chart["dataset"]), "dataset": table.dataset, "version": table.manifest["version"]})
        fresh = {name: is_fresh(table.manifest, int(self.policy["freshness_max_days"])) for name, table in self._tables.items()}
        return {
            "kpis": [shown[k] for k in self.dashboard_doc.get("kpis", [])] or kpis,
            "all_kpis": kpis,
            "charts": charts,
            "design_issues": issues,
            "freshness": fresh,
            "passed": all(k["reconciled"] for k in kpis) and not issues and all(fresh.values()),
        }

    def forecast_note(self, dataset: str) -> str | None:
        if dataset not in self._notes:
            self._notes[dataset] = expired_forecast(DatasetStore(self.root), dataset)
        return self._notes[dataset]

    def spec_hash(self) -> str:
        """Hash of the KPI and dashboard definitions (instructions ignored): approvals are tied to it."""
        docs = [{k: v for k, v in doc.items() if k != "instructions"} for doc in (self.kpis_doc, self.dashboard_doc)]
        return hashlib.sha256(json.dumps(docs, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]

    def validation_record(self, result: dict[str, Any]) -> dict[str, Any]:
        """Aggregated numbers and names only (no rows): evidence for crews and QA."""
        return {
            "schema": "synapse-analytics-validation.v1",
            "validated_at": datetime.now(timezone.utc).isoformat(),
            "spec_hash": self.spec_hash(),
            "passed": result["passed"],
            "kpis": [{"id": k["id"], "title": k.get("title"), "value": k["value"], "format": k.get("format"), "target": k.get("target"),
                      "reconciled": k["reconciled"]} for k in result["all_kpis"]],
            "unreconciled": [k["id"] for k in result["all_kpis"] if not k["reconciled"]],
            "charts": [{"id": c["spec"].get("id"), "type": c["spec"].get("type"), "title": c["spec"].get("title"), "dataset": c["dataset"],
                        "version": c["version"], "points": len(c["series"])} for c in result["charts"]],
            "design_issues": result["design_issues"],
            "warnings": sorted({c["note"] for c in result["charts"] if c.get("note")}),
            "freshness": result["freshness"],
        }

    def write_problems(self, problems: list[str]) -> Path:
        """Evidence of a validation that could not run, so the crew report says why."""
        empty = {"passed": False, "all_kpis": [], "charts": [], "design_issues": [], "freshness": {}}
        return self._write_record({**self.validation_record(empty), "problems": problems})

    def write_validation(self, result: dict[str, Any]) -> Path:
        return self._write_record(self.validation_record(result))

    def _write_record(self, record: dict[str, Any]) -> Path:
        target = self.root / self.policy["outputs"]["validation"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(record, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        return target

    def approval(self) -> dict[str, Any] | None:
        path = self.root / self.policy["approval"]["file"]
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else None

    def approved(self) -> bool:
        current = self.approval()
        return current is not None and current.get("spec_hash") == self.spec_hash()

    def confirm(self, approver: str) -> dict[str, Any]:
        approver = (approver or "").strip()
        if not approver:
            raise AnalyticsError("confirm needs --approver with the name of the business owner")
        result = self.run()
        self.write_validation(result)
        if not result["passed"]:
            raise AnalyticsError("validation must pass before the KPIs are confirmed (python scripts/synapse_analytics.py validate)")
        record = {"confirmed_by": approver, "confirmed_at": datetime.now(timezone.utc).isoformat(), "spec_hash": self.spec_hash(),
                  "kpis": [k["id"] for k in result["all_kpis"]], "charts": [c["spec"].get("id") for c in result["charts"]]}
        path = self.root / self.policy["approval"]["file"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        return record

    def render(self) -> Path:
        result = self.run()
        html = render_dashboard(self.dashboard_doc, result["kpis"], result["charts"], self.policy["dashboard_style"], result["design_issues"])
        target = self.root / self.policy["outputs"]["dashboard_html"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(html, encoding="utf-8")
        return target

    def export_powerbi(self) -> list[str]:
        result = self.run()
        return export_kit(self.root / self.policy["outputs"]["powerbi_kit"], self._tables, self.kpis_doc["kpis"], result["all_kpis"], self.root)
