"""Gold -> curated layer: the bridge between the warehouse and KPIs, charts and models.

The approved star is flattened into one dataset (one row per fact row, with the date and
the names of its dimensions) and written to datasets/curated with its lineage. The data was
already cleaned in silver and passed the 12 gates, so no statistical treatment runs here:
the KPIs must match the warehouse. Rows and totals are compared before the dataset is
released. A fact larger than the extraction limit is served by its latest whole months,
and the period is always reported - never a silent cut.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from scripts.synapse_lib.data_engineering.customer_summary import FEATURES, summarize
from scripts.synapse_lib.data_engineering.design import model_hash
from scripts.synapse_lib.data_engineering.gold import dimensions, fact_dimensions
from scripts.synapse_lib.data_engineering.incremental import is_incremental
from scripts.synapse_lib.data_engineering.period_summary import summarize_periods
from scripts.synapse_lib.data_engineering.service import latest_validation
from scripts.synapse_lib.data_layers.store import DatasetStore

GENERIC = {"nome", "descricao", "name", "description", "tipo", "status", "codigo"}  # say whose name it is


def _q(name: str) -> str:
    return f'"{name}"'


def _served_dimensions(star: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
    """(dimension, alias of the row holding its key): the fact for its own, the child for snowflake parents."""
    by_name = dimensions(star)
    out: list[tuple[dict[str, Any], str]] = []
    pending = [(dim, "f") for dim in fact_dimensions(star)]
    while pending:
        dim, holder = pending.pop(0)
        if any(dim is seen for seen, _ in out):
            continue
        out.append((dim, holder))
        pending += [(by_name[p], f"d{len(out) - 1}") for p in dim.get("parents", []) if p in by_name]
    return out


def flat_select(names: Any, model: dict[str, Any], since_key: int | None = None) -> tuple[list[str], str]:
    """Column names and the SELECT that flattens the fact and its dimensions."""
    star = model["star"]
    fact, dims = star["fact"], _served_dimensions(star)
    used = [c for dim, _ in dims for c in [dim["column"], *dim.get("attributes", [])]] + list(fact["measures"])
    columns, picks, joins = [], [], []
    if fact.get("date"):
        columns.append(fact["date"])
        picks.append('f."date_key"')
    for i, (dim, holder) in enumerate(dims):
        joins.append(f'LEFT JOIN {names.q("gold", dim["name"])} d{i} ON d{i}."{dim["column"]}_key" = {holder}."{dim["column"]}_key"')
        for column in [dim["column"], *dim.get("attributes", [])]:
            name = f"{column}_{dim['name'].removeprefix('dim_')}" if column in GENERIC or used.count(column) > 1 and column != dim["column"] else column
            columns.append(name)
            picks.append(f'CASE WHEN d{i}."{dim["column"]}_key" = -1 THEN NULL ELSE d{i}."{column}" END')
    columns += fact["measures"]
    picks += [f'f."{m}"' for m in fact["measures"]]
    if len(set(columns)) != len(columns):
        raise ValueError(f"two columns with the same name in the served dataset: {sorted({c for c in columns if columns.count(c) > 1})}")
    return columns, f'SELECT {", ".join(picks)} FROM {names.q("gold", fact["name"])} f {" ".join(joins)}{_where(model, since_key)}'


def _where(model: dict[str, Any], since_key: int | None) -> str:
    table = next(t for t in model["tables"] if t["name"] == model["star"]["fact"]["from"])
    rules = (['f."_deleted" = 0'] if is_incremental(table) else []) + ([f'f."date_key" >= {int(since_key)}'] if since_key else [])
    return f" WHERE {' AND '.join(rules)}" if rules else ""


def _window(target: Any, model: dict[str, Any], limit: int) -> tuple[int, int | None]:
    """(rows of the fact, first date_key served): the latest whole months that fit the limit."""
    fact = model["star"]["fact"]
    base = f'FROM {target.q("gold", fact["name"])} f{_where(model, None)}'
    total = int(target.query(f"SELECT COUNT(*) {base}")[0][0])
    if total <= limit:
        return total, None
    if not fact.get("date"):
        raise ValueError(f"{fact['name']} has {total} rows (limit {limit}) and no date to serve a period; build a mart or raise the limit")
    months: dict[int, int] = {}
    for key, rows in target.query(f'SELECT f."date_key", COUNT(*) {base} GROUP BY f."date_key"'):
        if int(key) > 0:
            months[int(key) // 100] = months.get(int(key) // 100, 0) + int(rows)
    first, kept = None, 0
    for month in sorted(months, reverse=True):
        if kept + months[month] > limit:
            break
        first, kept = month, kept + months[month]
    if first is None:
        raise ValueError(f"the latest month of {fact['name']} alone passes the limit of {limit} rows; build a mart or raise the limit")
    return total, first * 100 + 1


def _value(value: Any) -> Any:
    if isinstance(value, Decimal):  # DECIMAL(38,10) comes padded: 10.5000000000
        return format(value.normalize(), "f") if value else "0"
    return value


def _date(key: Any) -> str | None:
    text = str(int(key)) if key is not None else ""
    return f"{text[:4]}-{text[4:6]}-{text[6:]}" if len(text) == 8 else None


def _local_day(moment: str) -> date:
    """The day where the company is: in UTC a month would close hours before its last sales."""
    return datetime.fromisoformat(moment).astimezone().date()


def receipt_path(root: Path, policy: dict[str, Any], project: str) -> Path:
    return root / policy["outputs"]["served"] / f"{project}.json"


def _write_customers(store: DatasetStore, dataset: str, summary: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    if "skipped" in summary:
        return summary
    name, info = f"{dataset[:52]}_por_cliente", summary["info"]
    rows = [[_value(v) for v in row] for row in summary["rows"]]
    source = {**source, "period": {"since": None, "until": info["last_sale"], "complete": True}, "dimension_columns": [info["customer_column"]],
              "behavior": {"entity": "customer", "id_column": info["customer_column"], "features": FEATURES}}
    raw = store.write_rows("raw", name, summary["columns"], rows, source=source)
    done = store.write_rows("curated", name, summary["columns"], rows, source=source, parents=[{k: raw[k] for k in ("dataset", "layer", "version", "sha256")}],
                            transformations=[{"step": "serve_customers", "reason": "one row per customer over the whole history; totals compared with the warehouse"}])
    return {"dataset": name, "version": done["version"], "columns": summary["columns"], **info}


def _write_periods(store: DatasetStore, dataset: str, summary: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    if "skipped" in summary:
        return summary
    info = summary["info"]
    name = f"{dataset[:52]}_{'por_mes' if info['frequency'] == 'month' else 'por_semana'}"
    source = {**source, "period": {"since": info["first"], "until": info["last"], "complete": True}, "dimension_columns": [],
              "series": {"time_column": "periodo", "target": "total_vendido", "frequency": info["frequency"]}}
    raw = store.write_rows("raw", name, summary["columns"], summary["rows"], source=source)
    done = store.write_rows("curated", name, summary["columns"], summary["rows"], source=source, parents=[{k: raw[k] for k in ("dataset", "layer", "version", "sha256")}],
                            transformations=[{"step": "serve_periods", "reason": "one row per whole period, zero when nothing was sold; totals compared with the warehouse"}])
    return {"dataset": name, "version": done["version"], **info}


def concentrated(values: list[float], rule: dict[str, Any]) -> dict[str, Any] | None:
    """Few rows holding most of the total: usually a typing error in the source (an amount without the decimal point)."""
    sizes = sorted((abs(v) for v in values), reverse=True)
    total = sum(sizes)
    if len(sizes) < int(rule["min_rows"]) or not total:
        return None
    held = 0.0
    for count, size in enumerate(sizes[: int(rule["top_rows"])], start=1):
        held += size
        if held / total >= float(rule["share"]):
            return {"rows": count, "share": round(held / total, 4)}
    return None


def serve(root: Path, policy: dict[str, Any], model: dict[str, Any], target: Any, dataset: str | None = None) -> dict[str, Any]:
    """Write the curated dataset of a confirmed model whose last run passed the gates; raises when the totals do not match."""
    star = model.get("star")
    if model.get("status") != "confirmed":
        raise ValueError("the model is not confirmed: only an approved warehouse feeds the KPIs")
    if not star:
        raise ValueError("the model has no star schema to serve")
    validation = latest_validation(target, model)
    if not (validation or {}).get("passed"):
        raise ValueError(f"the last run in {target.env} for this model did not pass the 12 gates")
    assert validation is not None
    fact, store = star["fact"], DatasetStore(root)
    dataset = dataset or f"dw_{fact['from']}"  # never the name of a dataset extracted from the company database
    total, since = _window(target, model, int(store.policy["extraction"]["max_rows"]))
    columns, select = flat_select(target, model, since)
    rows = [[_value(v) for v in row] for row in target.query(select)]
    if fact.get("date"):
        rows = [[_date(row[0]), *row[1:]] for row in rows]
    rows.sort(key=lambda row: [str(v) for v in row])  # same data, same version, whatever order the engine returns
    sums = ", ".join(["COUNT(*)", *(f'SUM(f."{m}")' for m in fact["measures"])])
    expected = [float(v or 0) for v in target.query(f'SELECT {sums} FROM {target.q("gold", fact["name"])} f{_where(model, since)}')[0]]
    found = [float(len(rows)), *(sum(float(r[len(columns) - len(fact["measures"]) + i] or 0) for r in rows) for i in range(len(fact["measures"])))]
    wrong = [f"{name}: warehouse {a} != dataset {b}" for name, a, b in zip(["rows", *fact["measures"]], expected, found) if abs(a - b) > 1e-6 * max(1.0, abs(a))]
    if wrong:
        raise ValueError("dataset not released, it does not match the warehouse: " + "; ".join(wrong))
    customers = summarize(target, model, policy["customer_summary"], int(store.policy["extraction"]["max_rows"]))
    periods = summarize_periods(target, model, policy, _local_day(str(validation["validated_at"])))
    period = {"since": _date(since) if since else None, "rows_in_warehouse": total, "rows_served": len(rows), "complete": since is None}
    source = {"source_id": model["target"], "engine": target.dialect.name, "data_model": model["project"], "model_hash": model_hash(model),
              "env": target.env, "table": target.q("gold", fact["name"]).replace('"', ""), "truncated": False, "masked_columns": [], "period": period,
              "dimension_columns": sorted({c for dim, _ in _served_dimensions(star) for c in columns if c == dim["column"]})}
    raw = store.write_rows("raw", dataset, columns, rows, source=source)
    done = store.write_rows("curated", dataset, columns, rows, source=source, parents=[{k: raw[k] for k in ("dataset", "layer", "version", "sha256")}],
                            transformations=[{"step": "serve_gold", "reason": "cleaned in silver and approved by the 12 gates; no statistical treatment, so the KPIs match the warehouse"}])
    start = len(columns) - len(fact["measures"])
    checks = {m: concentrated([float(r[start + i] or 0) for r in rows], policy["serving_checks"]["concentration"]) for i, m in enumerate(fact["measures"])}
    receipt = {"project": model["project"], "env": target.env, "run_id": validation["run_id"], "dataset": dataset, "version": done["version"], "columns": columns,
               "totals": dict(zip(["rows", *fact["measures"]], found)), "matches_warehouse": True, "concentrated": {m: c for m, c in checks.items() if c}, "period": period, "customers": _write_customers(store, dataset, customers, source),
               "periods": _write_periods(store, dataset, periods, source), "at": datetime.now(timezone.utc).isoformat()}
    path = receipt_path(root, policy, model["project"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf-8")
    return receipt
