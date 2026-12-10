"""Eval for the analytics universe: the shipped templates run on a synthetic curated
dataset; KPIs must reconcile with SQL and with independent arithmetic, charts must
agree with KPIs, design rules must pass on the templates and flag bad charts, and
the dashboard and Power BI kit must be complete and self-contained."""

from __future__ import annotations

import json
import random
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.analytics.design import lint_chart
from scripts.synapse_lib.analytics.kpis import format_value, is_fresh, load_policy
from scripts.synapse_lib.analytics.service import AnalyticsProject
from scripts.synapse_lib.data_layers.store import DatasetStore, load_policy as load_layers_policy

BAD_CHARTS: dict[str, dict[str, Any]] = {
    "pie_too_many_slices": {"id": "pizza", "type": "pie", "title": "Participacao de cada uma das oito regioes", "unit": "percent"},
    "missing_takeaway_title": {"id": "titulo", "type": "bar", "title": "Receita", "unit": "currency_brl"},
    "bars_not_starting_at_zero": {"id": "eixo", "type": "bar", "title": "Sul vende mais que o Norte", "y_min": 100, "unit": "currency_brl"},
    "dual_axis": {"id": "eixos", "type": "line", "title": "Receita e pedidos crescem juntos", "y2": "pedidos", "unit": "currency_brl"},
    "forbidden_chart_type": {"id": "tres_d", "type": "3d", "title": "Receita por regiao em tres dimensoes", "unit": "currency_brl"},
    "missing_unit": {"id": "unidade", "type": "column", "title": "Pedidos sobem no fim do mes"},
    "unsorted_bars": {"id": "ordem", "type": "bar", "title": "Canais com receita muito diferente", "sort": "none", "unit": "currency_brl"},
}


def _rows() -> list[list[Any]]:
    rng = random.Random(5)
    regions, channels = ["Sudeste", "Sul", "Nordeste", "Norte"], ["loja", "site", "app"]
    rows = []
    for i in range(1, 301):
        value = round(rng.uniform(50, 900) * (1.6 if i % 4 == 0 else 1.0), 2)
        rows.append([i, rng.randint(1, 80), regions[min(3, int(rng.random() ** 2 * 4))], channels[i % 3], value, f"2026-0{1 + i % 6}"])
    return rows


def run_scenario(root: Path) -> dict[str, bool]:
    template_dir = root / "templates" / "analytics"
    if not template_dir.exists():
        template_dir = Path(__file__).resolve().parents[3] / "templates" / "analytics"
    kpis = json.loads((template_dir / "kpis.example.json").read_text(encoding="utf-8"))
    dashboard = json.loads((template_dir / "dashboard.example.json").read_text(encoding="utf-8"))
    policy = load_policy(root)
    rows = _rows()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        store = DatasetStore(work, load_layers_policy(root))
        store.write_rows("curated", "vendas", ["id", "cliente_id", "regiao", "canal", "valor", "mes"], rows)
        project = AnalyticsProject(work, policy, kpis, dashboard)
        result = project.run()
        values = {k["id"]: k["value"] for k in result["all_kpis"]}
        total = sum(r[4] for r in rows)
        series = {c["spec"]["id"]: c["series"] for c in result["charts"]}
        html = project.render().read_text(encoding="utf-8")
        files = project.export_powerbi()
        kit = work / policy["outputs"]["powerbi_kit"]
        dax = (kit / "measures.dax").read_text(encoding="utf-8")
        expected = json.loads((kit / "expected_kpis.json").read_text(encoding="utf-8"))
        version = store.current_version("curated", "vendas")
        stale_manifest = {"created_at": (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()}
        bad_codes = {code: {item["code"] for item in lint_chart(chart, 8, policy)} for code, chart in BAD_CHARTS.items()}
        return {
            "kpis_reconcile_with_sql": all(k["reconciled"] for k in result["all_kpis"]),
            "kpis_match_independent_arithmetic": (
                abs(values["receita_total"] - total) < 1e-6 and values["pedidos"] == len(rows)
                and abs(values["ticket_medio"] - total / len(rows)) < 1e-6 and values["clientes_ativos"] == len({r[1] for r in rows})
            ),
            "filters_are_applied": (
                abs(values["receita_loja_fisica"] - sum(r[4] for r in rows if r[3] == "loja")) < 1e-6
                and values["pedidos_grandes"] == sum(1 for r in rows if r[4] > 500)
            ),
            "chart_matches_kpi": abs(sum(v for _, v in series["receita_por_regiao"]) - total) < 1e-6 and series["receita_por_regiao"][0][1] >= series["receita_por_regiao"][-1][1],
            "line_chart_keeps_natural_order": [label for label, _ in series["receita_por_mes"]] == sorted(label for label, _ in series["receita_por_mes"]),
            "templates_follow_design_rules": not result["design_issues"],
            "bad_charts_are_flagged": all(code in found for code, found in bad_codes.items()),
            "dashboard_is_self_contained": "<script" not in html and "http" not in html and "aria-label" in html and f"vendas@{version}" in html
            and format_value(values["receita_total"], "currency_brl") in html,
            "powerbi_kit_is_complete": set(files) == {"README.md", "data/vendas.csv", "expected_kpis.json", "measures.dax", "model.json"}
            and "[Receita total] = SUM('vendas'[valor])" in dax and "CALCULATE(SUM('vendas'[valor]), 'vendas'[canal] IN {\"loja\"})" in dax
            and abs(expected["Receita total"]["value"] - total) < 1e-6,
            "stale_data_is_flagged": not is_fresh(stale_manifest, int(policy["freshness_max_days"])),
            "brazilian_formats": format_value(1234.5, "currency_brl") == "R$ 1.234,50" and format_value(0.125, "percent") == "12,5%",
        }
