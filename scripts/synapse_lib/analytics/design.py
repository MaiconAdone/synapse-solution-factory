"""Chart design rules from config/analytics_policy.json (Wilke, Knaflic).

A chart spec is linted before rendering; violations are reported with the rule
code so the dashboard can be fixed before anyone reads a misleading chart.
"""

from __future__ import annotations

from typing import Any


def lint_chart(chart: dict[str, Any], categories: int, policy: dict[str, Any]) -> list[dict[str, str]]:
    rules = policy["design_rules"]["rules"]
    found: list[dict[str, str]] = []

    def flag(code: str, detail: str) -> None:
        found.append({"chart": chart.get("id", "?"), "code": code, "detail": detail})

    kind = chart.get("type", "")
    if kind in rules["forbidden_chart_types"] or (kind not in rules["allowed_chart_types"] and kind != "pie"):
        flag("forbidden_chart_type", f"{kind} is not allowed; use {rules['allowed_chart_types']}")
    if kind == "pie" and categories > rules["pie_max_slices"]:
        flag("pie_too_many_slices", f"{categories} slices; use a sorted bar chart")
    if len(str(chart.get("title", "")).split()) < 4:
        flag("missing_takeaway_title", "state the message in the title (e.g. 'Sul vende o dobro do Norte')")
    if categories > rules["max_categories"] and not chart.get("top_n"):
        flag("too_many_categories", f"{categories} categories; use top_n or group the tail")
    if kind in {"bar", "column"} and chart.get("y_min", 0) != 0:
        flag("bars_not_starting_at_zero", "bar lengths must start at zero")
    if kind in {"bar", "column"} and chart.get("sort", "desc") not in {"desc", "asc"} and not chart.get("natural_order"):
        flag("unsorted_bars", "sort categorical bars by value or declare natural_order")
    if chart.get("y2"):
        flag("dual_axis", "split into two charts instead of two y-axes")
    if not chart.get("unit"):
        flag("missing_unit", "declare the unit shown in the labels")
    return found
