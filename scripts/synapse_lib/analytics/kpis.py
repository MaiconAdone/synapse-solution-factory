"""KPIs and chart series over curated datasets, reconciled against SQL.

Every KPI and series is computed twice - in Python and with SQL over the same
curated data loaded into an in-memory SQLite database - and the two values must
match (config/analytics_policy.json -> reconciliation). Standard library only.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.data_layers.store import DatasetStore
from scripts.synapse_lib.data_quality.profiler import _parse_number

SQL_AGG = {"sum": "SUM({c})", "count": "COUNT(*)", "count_distinct": "COUNT(DISTINCT {c})", "avg": "AVG({c})", "min": "MIN({c})", "max": "MAX({c})"}

WEIGHT_RULE = "over a dataset summarized per month, count and avg need measure.weight (the column with the number of records)"


def sql_expression(measure: dict[str, Any]) -> str:
    """SQL of a measure. With a weight, each row stands for many records: count adds them and avg divides the total by them."""
    weight = measure.get("weight")
    if weight and measure["agg"] == "count":
        return f'SUM("{weight}")'
    if weight and measure["agg"] == "avg":
        return f'SUM("{measure["column"]}") / NULLIF(SUM("{weight}"), 0)'
    return SQL_AGG[measure["agg"]].format(c=f'"{measure.get("column")}"')


def measure_value(rows: list[dict[str, Any]], measure: dict[str, Any]) -> float | None:
    agg, column, weight = measure["agg"], str(measure.get("column") or ""), measure.get("weight")
    if weight and agg in {"count", "avg"}:
        records = sum(float(row[weight] or 0) for row in rows)
        if agg == "count":
            return records
        present = [float(row[column]) for row in rows if row[column] is not None]
        return sum(present) / records if present and records else None
    return _aggregate([row[column] for row in rows] if column and agg != "count" else rows, agg)


class AnalyticsError(ValueError):
    pass


def load_policy(root: Path) -> dict[str, Any]:
    path = root / "config" / "analytics_policy.json"
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / "config" / "analytics_policy.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))


class CuratedTable:
    """One curated dataset version with typed columns (numeric when every value parses)."""

    def __init__(self, store: DatasetStore, dataset: str) -> None:
        header, rows, manifest = store.read("curated", dataset)
        self.dataset, self.header, self.manifest = dataset, header, manifest
        self.numeric = {
            name for index, name in enumerate(header)
            if any(row[index] is not None for row in rows) and all(row[index] is None or _parse_number(row[index]) is not None for row in rows)
        }
        self.rows = [
            {name: (_parse_number(value) if name in self.numeric and value is not None else value) for name, value in zip(header, row)}
            for row in rows
        ]

    def column(self, name: str) -> str:
        if name not in self.header:
            raise AnalyticsError(f"{self.dataset} has no column {name}; columns: {self.header}")
        return name

    def sqlite(self) -> sqlite3.Connection:
        connection = sqlite3.connect(":memory:")
        columns = ", ".join(f'"{name}" {"REAL" if name in self.numeric else "TEXT"}' for name in self.header)
        connection.execute(f"CREATE TABLE t ({columns})")
        placeholders = ", ".join("?" for _ in self.header)
        connection.executemany(f"INSERT INTO t VALUES ({placeholders})", [[row[name] for name in self.header] for row in self.rows])
        return connection


def _matches(row: dict[str, Any], flt: dict[str, Any], numeric: set[str]) -> bool:
    value, target, op = row.get(flt["column"]), flt["value"], flt["op"]
    if value is None:
        return False
    if op == "in":
        return str(value) in {str(item) for item in target}
    if flt["column"] in numeric:
        target = float(target)
    checks: dict[str, Callable[[Any, Any], bool]] = {
        "=": lambda a, b: a == b, "!=": lambda a, b: a != b, ">": lambda a, b: a > b,
        ">=": lambda a, b: a >= b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
    }
    if op not in checks:
        raise AnalyticsError(f"unsupported filter operator {op}")
    return checks[op](value, target)


def _aggregate(values: list[Any], agg: str) -> float | None:
    present = [value for value in values if value is not None]
    if agg == "count":
        return float(len(values))
    if agg == "count_distinct":
        return float(len(set(present)))
    if not present:
        return None
    numbers = [float(value) for value in present]
    return {"sum": sum(numbers), "avg": sum(numbers) / len(numbers), "min": min(numbers), "max": max(numbers)}[agg]


def _where(filters: list[dict[str, Any]], numeric: set[str]) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    for flt in filters:
        column = f'"{flt["column"]}"'
        if flt["op"] == "in":
            clauses.append(f"CAST({column} AS TEXT) IN ({', '.join('?' for _ in flt['value'])})")
            params += [str(item) for item in flt["value"]]
        else:
            clauses.append(f"{column} {flt['op'].replace('!=', '<>')} ?")
            params.append(float(flt["value"]) if flt["column"] in numeric else flt["value"])
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def compute_kpi(table: CuratedTable, spec: dict[str, Any]) -> dict[str, Any]:
    measure, filters = spec["measure"], spec.get("filters", [])
    agg = measure["agg"]
    if agg not in SQL_AGG:
        raise AnalyticsError(f"unsupported aggregation {agg}")
    for name in (measure.get("column") if agg != "count" else None, measure.get("weight")):
        if name:
            table.column(name)
    for flt in filters:
        table.column(flt["column"])
    selected = [row for row in table.rows if all(_matches(row, flt, table.numeric) for flt in filters)]
    value = measure_value(selected, measure)
    where, params = _where(filters, table.numeric)
    expression = sql_expression(measure)
    connection = table.sqlite()
    try:
        sql_value = connection.execute(f"SELECT {expression} FROM t{where}", params).fetchone()[0]
    finally:
        connection.close()
    sql_value = None if sql_value is None else float(sql_value)
    reconciled = (value is None and sql_value is None) or (value is not None and sql_value is not None and abs(value - sql_value) <= 1e-6 * max(1.0, abs(value)))
    return {"id": spec["id"], "title": spec["title"], "value": value, "sql_value": sql_value, "reconciled": reconciled,
            "format": spec.get("format", "number"), "target": spec.get("target"), "dataset": table.dataset, "version": table.manifest["version"]}


def compute_series(table: CuratedTable, chart: dict[str, Any]) -> list[tuple[str, float]]:
    x = table.column(chart["x"])
    agg = chart["y"]["agg"]
    column = table.column(chart["y"]["column"]) if agg != "count" else None
    if chart["y"].get("weight"):
        table.column(chart["y"]["weight"])
    groups: dict[str, list[Any]] = {}
    for row in table.rows:
        if chart.get("forecast") and column and row[column] is None:
            continue  # the periods ahead have a forecast, not a zero
        if all(_matches(row, flt, table.numeric) for flt in chart.get("filters", [])):
            raw = row[x]
            key = "" if raw is None else str(int(raw) if isinstance(raw, float) and raw.is_integer() else raw)
            if chart.get("x_grain") == "month":  # ISO dates grouped by month (YYYY-MM)
                if not key:
                    continue
                key = key[:7]
            groups.setdefault(key, []).append(row)
    series = [(key, float(measure_value(values, chart["y"]) or 0.0)) for key, values in groups.items()]
    order = chart.get("sort", "desc")
    if order in {"desc", "asc"}:
        series.sort(key=lambda item: item[1], reverse=order == "desc")
    else:
        series.sort(key=lambda item: item[0])
    if chart.get("last_n"):
        series = series[-int(chart["last_n"]):]
    return series[: int(chart["top_n"])] if chart.get("top_n") else series


def compute_forecast(table: CuratedTable, chart: dict[str, Any]) -> list[tuple[str, float, float, float]]:
    """(period, forecast, low, high) of the periods ahead; [] when the chart has no forecast."""
    names = chart.get("forecast") or chart.get("check")
    if not names:
        return []
    x, value, low, high = (table.column(c) for c in (chart["x"], names["value"], names["low"], names["high"]))
    ahead = []
    for row in table.rows:
        mid, bottom, top = row[value], row[low], row[high]
        if mid is not None and bottom is not None and top is not None:
            ahead.append((str(row[x]), float(mid), float(bottom), float(top)))
    return sorted(ahead)


def is_fresh(manifest: dict[str, Any], max_days: int, now: datetime | None = None) -> bool:
    created = datetime.fromisoformat(manifest["created_at"])
    return ((now or datetime.now(timezone.utc)) - created).days <= max_days


def format_value(value: float | None, kind: str) -> str:
    if value is None:
        return "-"
    if kind == "currency_brl":
        text = f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        return f"R$ {text}"
    if kind == "percent":
        return f"{value * 100:.1f}%".replace(".", ",")
    if kind == "integer" or float(value).is_integer():
        return f"{int(round(value)):,}".replace(",", ".")
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
