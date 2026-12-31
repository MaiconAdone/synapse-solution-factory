"""One row per customer from the approved gold: what a segmentation model needs.

Total bought, orders, average per order and days since the last purchase, over the whole
history of the warehouse. Days count until the last sale recorded, not until today, so the
same data gives the same dataset. The totals (customers + sales without customer) must
match the warehouse, or nothing is released.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from scripts.synapse_lib.data_engineering.gold import fact_dimensions
from scripts.synapse_lib.data_engineering.incremental import is_incremental
from scripts.synapse_lib.column_names import words

FEATURES = ["total_comprado", "pedidos", "valor_medio_por_pedido", "dias_desde_ultima_compra"]


def parse_day(key: Any) -> date | None:
    text = str(int(key)) if key is not None else ""
    return date(int(text[:4]), int(text[4:6]), int(text[6:])) if len(text) == 8 else None


def _named(options: list[str], *names: str) -> bool:
    return any(set(words(n)) & set(options) for n in names)


def sales_measure(model: dict[str, Any], rules: dict[str, Any]) -> str | None:
    return next((m for m in model["star"]["fact"]["measures"] if _named(rules["money_words"], m) and not _named(rules["not_additive_words"], m)), None)


def order_dimension(model: dict[str, Any], rules: dict[str, Any], *skip: str) -> dict[str, Any] | None:
    linked, dims = (model["star"]["fact"].get("header") or {}).get("column"), fact_dimensions(model["star"])
    return next((d for d in dims if d["column"] == linked), None) or \
        next((d for d in dims if d["name"] not in skip and _named(rules["order_words"], d["column"])), None)


def choose(model: dict[str, Any], rules: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """({customer, measure, order}, "") or (None, why there is no summary)."""
    fact, dims = model["star"]["fact"], fact_dimensions(model["star"])
    customer = next((d for d in dims if _named(rules["customer_words"], d["name"], d["column"])), None)
    if customer is None:
        return None, "o fato nao tem dimensao de cliente"
    if not fact.get("date"):
        return None, "o fato nao tem data para calcular a ultima compra"
    measure = sales_measure(model, rules)
    if measure is None:
        return None, "o fato nao tem medida de valor vendido"
    return {"customer": customer, "measure": measure, "order": order_dimension(model, rules, customer["name"])}, ""


def summarize(target: Any, model: dict[str, Any], rules: dict[str, Any], limit: int) -> dict[str, Any]:
    """{columns, rows, info} or {skipped: reason}; raises when the totals do not match the warehouse."""
    chosen, why = choose(model, rules)
    if chosen is None:
        return {"skipped": why}
    fact, customer, measure, order = model["star"]["fact"], chosen["customer"], chosen["measure"], chosen["order"]
    code, attributes = customer["column"], [a for a in customer.get("attributes", []) if a not in FEATURES]
    table = next(t for t in model["tables"] if t["name"] == fact["from"])
    where = ' WHERE f."_deleted" = 0' if is_incremental(table) else ""
    gold, members = target.q("gold", fact["name"]), target.q("gold", customer["name"])
    orders = f'COUNT(DISTINCT CASE WHEN f."{order["column"]}_key" <> -1 THEN f."{order["column"]}_key" END)' if order else "COUNT(*)"
    who = f'CASE WHEN d."{code}_key" = -1 THEN NULL ELSE d."{code}" END'
    found = target.query(f'SELECT {who}, COUNT(*), SUM(f."{measure}"), {orders}, MAX(CASE WHEN f."date_key" > 0 THEN f."date_key" END) '
                         f'FROM {gold} f LEFT JOIN {members} d ON d."{code}_key" = f."{code}_key"{where} GROUP BY {who}')
    count, total = target.query(f'SELECT COUNT(*), SUM(f."{measure}") FROM {gold} f{where}')[0]
    known = [r for r in found if r[0] is not None]
    unknown = [r for r in found if r[0] is None]
    if len(known) > limit:
        return {"skipped": f"{len(known)} clientes passam do limite de {limit} linhas da camada curada"}
    last = max((d for d in (parse_day(r[4]) for r in known) if d), default=None)
    if last is None:
        return {"skipped": "nenhuma venda tem cliente e data"}
    # the highest key is the current version of a customer with history (SCD 2)
    picked = ", ".join(f'"{c}"' for c in [code, *attributes])
    details = {r[0]: list(r[1:]) for r in target.query(f'SELECT {picked} FROM {members} WHERE "{code}_key" <> -1 ORDER BY "{code}_key"')}
    rows, bought = [], 0.0
    for who_id, _, value, bought_orders, latest in known:
        amount, day = round(float(value or 0), 6), parse_day(latest)
        bought += amount
        rows.append([who_id, *details[who_id], amount, int(bought_orders), round(amount / bought_orders, 6) if bought_orders else None, (last - day).days if day else None])
    without = {"rows": sum(int(r[1]) for r in unknown), "total": round(sum(float(r[2] or 0) for r in unknown), 6)}
    lines = sum(int(r[1]) for r in known) + without["rows"]
    if lines != int(count) or abs(bought + without["total"] - float(total or 0)) > 1e-6 * max(1.0, abs(float(total or 0))):
        raise ValueError(f"customer summary not released, it does not match the warehouse: rows {count} != {lines}, {measure} {total} != {bought + without['total']}")
    rows.sort(key=lambda row: str(row[0]))
    info = {"customer_column": code, "measure": measure, "orders_by": order["column"] if order else None, "customers": len(rows), "last_sale": last.isoformat(),
            "total": round(bought, 6), "without_customer": without, "without_date": sum(1 for r in rows if r[-1] is None)}
    return {"columns": [code, *attributes, *FEATURES], "rows": rows, "info": info}
