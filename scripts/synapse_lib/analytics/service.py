"""Analytics project service: reads analytics/kpis.json and analytics/dashboard.json,
computes and reconciles KPIs and series from the curated layer, lints the charts,
checks freshness, renders the local dashboard and exports the Power BI kit."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scripts.synapse_lib.analytics.dashboard import render_dashboard
from scripts.synapse_lib.analytics.design import lint_chart
from scripts.synapse_lib.analytics.kpis import AnalyticsError, CuratedTable, compute_kpi, compute_series, is_fresh, load_policy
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

    def run(self) -> dict[str, Any]:
        problems = self.validate_specs()
        if problems:
            raise AnalyticsError("; ".join(problems))
        kpis = [compute_kpi(self.table(spec["dataset"]), spec) for spec in self.kpis_doc["kpis"]]
        shown = {k["id"]: k for k in kpis}
        charts, issues = [], []
        for chart in self.dashboard_doc.get("charts", []):
            table = self.table(chart["dataset"])
            series = compute_series(table, chart)
            issues += lint_chart(chart, len(series), self.policy)
            charts.append({"spec": chart, "series": series, "dataset": table.dataset, "version": table.manifest["version"]})
        fresh = {name: is_fresh(table.manifest, int(self.policy["freshness_max_days"])) for name, table in self._tables.items()}
        return {
            "kpis": [shown[k] for k in self.dashboard_doc.get("kpis", [])] or kpis,
            "all_kpis": kpis,
            "charts": charts,
            "design_issues": issues,
            "freshness": fresh,
            "passed": all(k["reconciled"] for k in kpis) and not issues and all(fresh.values()),
        }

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
