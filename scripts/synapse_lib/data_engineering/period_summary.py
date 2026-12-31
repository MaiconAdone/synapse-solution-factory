"""One row per month (or week) from the approved gold: what a sales forecast needs.

Monthly, or weekly while the history is shorter than the policy minimum of months. Only
whole periods enter: the month still open would look like a fall in sales. A period without
sales is zero, never a missing row. Everything left out (open periods, sales without date
or dated after the load) is reported, and with the rest it must match the warehouse.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from scripts.synapse_lib.data_engineering.customer_summary import parse_day, sales_measure, order_dimension
from scripts.synapse_lib.data_engineering.incremental import is_incremental

COLUMNS = ["periodo", "total_vendido", "pedidos"]


def period_start(day: date, frequency: str) -> date:
    return day.replace(day=1) if frequency == "month" else day - timedelta(days=day.weekday())


def next_start(start: date, frequency: str) -> date:
    return (start + timedelta(days=32)).replace(day=1) if frequency == "month" else start + timedelta(days=7)


def label(start: date, frequency: str) -> str:
    return start.isoformat()[:7] if frequency == "month" else start.isoformat()


def whole_periods(first: date, last: date, loaded: date, frequency: str, tolerance: int) -> list[date]:
    """Starts of the periods fully covered: closed at the load, and with sales reaching both ends (weekends tolerated)."""
    starts, start = [], period_start(first, frequency)
    while start <= last:
        end = next_start(start, frequency) - timedelta(days=1)
        closed = end < loaded or last >= end
        if closed and first <= start + timedelta(days=tolerance) and last >= end - timedelta(days=tolerance):
            starts.append(start)
        start = next_start(start, frequency)
    return starts


def summarize_periods(target: Any, model: dict[str, Any], policy: dict[str, Any], loaded: date) -> dict[str, Any]:
    """{columns, rows, info} or {skipped: reason}; raises when the totals do not match the warehouse."""
    fact, rules = model["star"]["fact"], policy["period_summary"]
    measure, order = sales_measure(model, policy["customer_summary"]), order_dimension(model, policy["customer_summary"])
    if not fact.get("date"):
        return {"skipped": "o fato nao tem data"}
    if measure is None:
        return {"skipped": "o fato nao tem medida de valor vendido"}
    table = next(t for t in model["tables"] if t["name"] == fact["from"])
    gold, alive = target.q("gold", fact["name"]), ['f."_deleted" = 0'] if is_incremental(table) else []
    where = f" WHERE {' AND '.join(alive)}" if alive else ""
    count, total = target.query(f'SELECT COUNT(*), SUM(f."{measure}") FROM {gold} f{where}')[0]
    days: dict[date, list[float]] = {}  # day -> [value, orders]
    without: dict[str, float] = {"rows": 0, "total": 0.0}
    future: dict[str, float] = {"rows": 0, "total": 0.0}
    for key, lines, value in target.query(f'SELECT f."date_key", COUNT(*), SUM(f."{measure}") FROM {gold} f{where} GROUP BY f."date_key"'):
        day = parse_day(key) if key is not None and int(key) > 0 else None
        if day is None or day > loaded:
            bucket = without if day is None else future
            bucket["rows"], bucket["total"] = bucket["rows"] + int(lines), bucket["total"] + float(value or 0)
        else:
            days[day] = [float(value or 0), 0.0 if order else float(lines)]
    if not days:
        return {"skipped": "nenhuma venda tem data valida"}
    if order:  # an order with items on several days counts once, on its first day
        code = f'f."{order["column"]}_key"'
        rule = " AND ".join([*alive, f"{code} <> -1", 'f."date_key" > 0'])
        for key, orders in target.query(f'SELECT o."first_key", COUNT(*) FROM (SELECT {code} AS "order_key", MIN(f."date_key") AS "first_key" '
                                        f'FROM {gold} f WHERE {rule} GROUP BY {code}) o GROUP BY o."first_key"'):
            day = parse_day(key)
            if day in days:
                days[day][1] = float(orders)
    first, last, tolerance = min(days), max(days), rules["edge_tolerance_days"]
    months = whole_periods(first, last, loaded, "month", tolerance["month"])
    frequency = "month" if len(months) >= int(rules["min_months"]) else "week"
    starts = months if frequency == "month" else whole_periods(first, last, loaded, "week", tolerance["week"])
    if not starts:
        return {"skipped": "nenhum periodo completo de vendas"}
    totals = {start: [0.0, 0.0] for start in starts}
    partial: dict[str, float] = {"periods": 0, "total": 0.0}
    seen: set[date] = set()
    for day, (value, orders) in days.items():
        start = period_start(day, frequency)
        if start in totals:
            totals[start][0] += value
            totals[start][1] += orders
        else:
            seen.add(start)
            partial["total"] += value
    partial["periods"] = len(seen)
    rows: list[list[Any]] = [[label(start, frequency), round(value, 6), int(orders)] for start, (value, orders) in sorted(totals.items())]
    found = sum(r[1] for r in rows) + partial["total"] + without["total"] + future["total"]
    if abs(found - float(total or 0)) > 1e-6 * max(1.0, abs(float(total or 0))):
        raise ValueError(f"sales per period not released, they do not match the warehouse: {measure} {total} != {found}")
    info = {"frequency": frequency, "measure": measure, "orders_by": order["column"] if order else None, "periods": len(rows), "first": rows[0][0], "last": rows[-1][0],
            "total": round(sum(r[1] for r in rows), 6), "empty_periods": sum(1 for r in rows if not r[1] and not r[2]),
            "open_periods": {k: round(v, 6) for k, v in partial.items()}, "without_date": {k: round(v, 6) for k, v in without.items()},
            "after_load": {k: round(v, 6) for k, v in future.items()}, "warehouse_rows": int(count)}
    return {"columns": COLUMNS, "rows": rows, "info": info}
