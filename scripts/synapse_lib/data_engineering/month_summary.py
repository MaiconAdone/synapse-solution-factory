"""Whole history of a big fact for KPIs and charts: one row per month and category.

A fact above the row limit of the curated layer cannot be published line by line. The warehouse
groups it by month and by the dimensions that fit: total of each measure and number of records.
Counts and averages over this dataset need the number of records as weight (see WEIGHT_RULE in
analytics/kpis.py); min and max of a measure no longer exist here.
"""

from __future__ import annotations

from typing import Any

from scripts.synapse_lib.data_engineering.gold import fact_dimensions

COUNT = "registros"


def _month(names: Any) -> str:
    """First day of the month as YYYYMM00, or -1 without a date (no % sign: some drivers read it as a parameter)."""
    key = 'f."date_key"'
    return f'CASE WHEN {key} > 0 THEN {names.dialect.whole(f"{key} / 100.0")} * 100 ELSE -1 END'


def choose_dimensions(target: Any, model: dict[str, Any], where: str, limit: int) -> tuple[list[dict[str, Any]], list[str], int]:
    """(dimensions kept, columns left out, rows): the smallest ones first, while the groups fit the limit."""
    star = model["star"]
    fact, dims = star["fact"], fact_dimensions(star)
    gold = target.q("gold", fact["name"])
    sizes = [0] * len(dims)
    if dims:
        sizes = [int(v or 0) for v in target.query("SELECT " + ", ".join(f'COUNT(DISTINCT f."{d["column"]}_key")' for d in dims) + f" FROM {gold} f{where}")[0]]
    month = [_month(target)] if fact.get("date") else []
    kept: list[dict[str, Any]] = []
    left: list[str] = []
    rows = int(target.query(f"SELECT COUNT(DISTINCT {month[0]}) FROM {gold} f{where}")[0][0]) if month else 1
    for size, dim in sorted(zip(sizes, dims), key=lambda item: item[0]):
        if size > limit:
            left.append(dim["column"])
            continue
        keys = [*month, *(f'f."{d["column"]}_key"' for d in [*kept, dim])]
        found = int(target.query(f"SELECT COUNT(*) FROM (SELECT COUNT(*) AS n FROM {gold} f{where} GROUP BY {', '.join(keys)}) g")[0][0])
        if found <= limit:
            kept.append(dim)
            rows = found
        else:
            left.append(dim["column"])
    return [d for d in dims if d in kept], left, rows


def grouped_source(target: Any, model: dict[str, Any], kept: list[dict[str, Any]], where: str) -> str:
    """Subquery that stands for the fact: same key and measure names, one row per month and category."""
    fact = model["star"]["fact"]
    keys = [f'f."{d["column"]}_key"' for d in kept]
    picks = list(keys)
    if fact.get("date"):
        month = _month(target)
        picks.insert(0, f'{month} AS "date_key"')
        keys.insert(0, month)
    picks += [f'COUNT(*) AS "{COUNT}"']
    for measure in fact["measures"]:
        picks += [f'SUM(f."{measure}") AS "{measure}"', f'COUNT(f."{measure}") AS "{measure}_{COUNT}"']
    group = f" GROUP BY {', '.join(keys)}" if keys else ""
    return f"(SELECT {', '.join(picks)} FROM {target.q('gold', fact['name'])} f{where}{group})"


def largest(target: Any, model: dict[str, Any], measure: str, where: str, top: int) -> tuple[list[float], float, int]:
    """(largest values, sum of the sizes, records) of a measure, read from the warehouse."""
    d, gold = target.dialect, target.q("gold", model["star"]["fact"]["name"])
    present = f'{where} AND f."{measure}" IS NOT NULL' if where else f' WHERE f."{measure}" IS NOT NULL'
    values = [float(r[0]) for r in target.query(f'SELECT {d.top(top)}ABS(f."{measure}") AS size FROM {gold} f{present} ORDER BY size DESC{d.limit(top)}')]
    total, count = target.query(f'SELECT SUM(ABS(f."{measure}")), COUNT(*) FROM {gold} f{where}')[0]
    return values, float(total or 0), int(count or 0)
