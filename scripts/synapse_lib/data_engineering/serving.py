"""Gold -> curated layer: the bridge between the warehouse and KPIs, charts and models.

The approved star is flattened into one dataset (one row per fact row, with the date and
the names of its dimensions) and written to datasets/curated with its lineage. The data was
already cleaned in silver and passed the 12 gates, so no statistical treatment runs here:
the KPIs must match the warehouse. Rows and totals are compared before the dataset is
released. A fact larger than the extraction limit is served by its latest whole months (for
models that need the lines) and, for KPIs and charts, by a summary of the whole history per
month and category (month_summary.py). The period is always reported - never a silent cut.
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
from scripts.synapse_lib.data_engineering.month_summary import COUNT, choose_dimensions, grouped_source, largest
from scripts.synapse_lib.data_engineering.period_summary import summarize_periods
from scripts.synapse_lib.data_engineering.service import latest_validation
from scripts.synapse_lib.data_layers.store import DatasetStore

GENERIC = {"nome", "descricao", "name", "description", "tipo", "status", "codigo"}  # say whose name it is


class TooLarge(ValueError):
    """Not even the latest month fits the curated layer line by line."""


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


def flat_select(names: Any, model: dict[str, Any], since_key: int | None = None, grouped: str | None = None,
                left_out: list[str] | None = None) -> tuple[list[str], str]:
    """Column names and the SELECT that flattens the fact (or its summary per month) and its dimensions."""
    star = model["star"]
    if left_out:
        gone = {d["name"] for d in fact_dimensions(star) if d["column"] in left_out}
        star = {**star, "dimensions": [d for d in star["dimensions"] if d["name"] not in gone]}
        reached = {p for d in star["dimensions"] for p in d.get("parents", [])}
        was_parent = {p for d in model["star"]["dimensions"] for p in d.get("parents", [])}
        star["dimensions"] = [d for d in star["dimensions"] if d["name"] not in was_parent or d["name"] in reached]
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
    own = [COUNT, *(c for m in fact["measures"] for c in (m, f"{m}_{COUNT}"))] if grouped else fact["measures"]
    columns += own
    picks += [f'f."{m}"' for m in own]
    if len(set(columns)) != len(columns):
        raise ValueError(f"two columns with the same name in the served dataset: {sorted({c for c in columns if columns.count(c) > 1})}")
    source, where = (grouped, "") if grouped else (names.q("gold", fact["name"]), _where(model, since_key))
    return columns, f'SELECT {", ".join(picks)} FROM {source} f {" ".join(joins)}{where}'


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
        raise TooLarge(f"{fact['name']} has {total} rows (limit {limit}) and no date to serve a period; build a mart or raise the limit", total)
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
        raise TooLarge(f"the latest month of {fact['name']} alone passes the limit of {limit} rows; build a mart or raise the limit", total)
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


def _write_summary(store: DatasetStore, policy: dict[str, Any], model: dict[str, Any], target: Any, dataset: str, source: dict[str, Any]) -> dict[str, Any]:
    """The whole history per month and category, with the totals compared with the warehouse."""
    rule, fact, where = policy["month_summary"], model["star"]["fact"], _where(model, None)
    limit = min(int(rule["max_rows"]), int(store.policy["extraction"]["max_rows"]))
    taken = {c for dim, _ in _served_dimensions(model["star"]) for c in [dim["column"], *dim.get("attributes", [])]} | {*fact["measures"], str(fact.get("date"))}
    if COUNT in taken:
        return {"skipped": f"o fato ja tem uma coluna chamada {COUNT}"}
    kept, left, count = choose_dimensions(target, model, where, limit)
    if count > limit:
        return {"skipped": f"nem por mes o fato cabe em {limit} linhas"}
    columns, select = flat_select(target, model, grouped=grouped_source(target, model, kept, where), left_out=left)
    rows = [[_value(v) for v in row] for row in target.query(select)]
    if fact.get("date"):
        rows = [[_date(int(row[0]) + 1) if int(row[0] or -1) > 0 else None, *row[1:]] for row in rows]
    sums = ", ".join(["COUNT(*)", *(f'SUM(f."{m}")' for m in fact["measures"])])
    expected = [float(v or 0) for v in target.query(f'SELECT {sums} FROM {target.q("gold", fact["name"])} f{where}')[0]]
    found = [sum(float(row[columns.index(name)] or 0) for row in rows) for name in [COUNT, *fact["measures"]]]
    wrong = [f"{name}: warehouse {a} != summary {b}" for name, a, b in zip(["rows", *fact["measures"]], expected, found) if abs(a - b) > 1e-6 * max(1.0, abs(a))]
    if wrong:
        raise ValueError("summary per month not released, it does not match the warehouse: " + "; ".join(wrong))
    weights = {}
    for measure in fact["measures"]:  # its own number of records only when some record has no value
        own, total = columns.index(f"{measure}_{COUNT}"), columns.index(COUNT)
        if all(float(row[own]) == float(row[total]) for row in rows):
            rows = [[v for i, v in enumerate(row) if i != own] for row in rows]
            columns = [c for i, c in enumerate(columns) if i != own]
            weights[measure] = COUNT
        else:
            weights[measure] = f"{measure}_{COUNT}"
    rows.sort(key=lambda row: [str(v) for v in row])
    months = sorted(str(row[0]) for row in rows if row[0]) if fact.get("date") else []
    name = f"{dataset[:52]}_resumo"
    source = {**source, "period": {"since": months[0] if months else None, "until": months[-1] if months else None, "rows_in_warehouse": int(expected[0]), "complete": True},
              "dimension_columns": [d["column"] for d in kept], "summary": {"count": COUNT, "weights": weights}}
    raw = store.write_rows("raw", name, columns, rows, source=source)
    done = store.write_rows("curated", name, columns, rows, source=source, parents=[{k: raw[k] for k in ("dataset", "layer", "version", "sha256")}],
                            transformations=[{"step": "serve_summary", "reason": "one row per month and category over the whole history; totals compared with the warehouse"}])
    return {"dataset": name, "version": done["version"], "columns": columns, "rows": len(rows), "records": int(expected[0]), "left_out": left,
            "first": months[0][:7] if months else None, "last": months[-1][:7] if months else None, "totals": dict(zip(["rows", *fact["measures"]], found))}


def concentrated(values: list[float], rule: dict[str, Any], total: float | None = None, count: int | None = None) -> dict[str, Any] | None:
    """Few rows holding most of the total: usually a typing error in the source (an amount without the decimal point)."""
    sizes = sorted((abs(v) for v in values), reverse=True)
    total = sum(sizes) if total is None else total
    if (len(sizes) if count is None else count) < int(rule["min_rows"]) or not total:
        return None
    held = 0.0
    for count, size in enumerate(sizes[: int(rule["top_rows"])], start=1):
        held += size
        if held / total >= float(rule["share"]):
            return {"rows": count, "share": round(held / total, 4)}
    return None


def _write_lines(store: DatasetStore, model: dict[str, Any], target: Any, dataset: str, source: dict[str, Any], total: int, since: int | None) -> dict[str, Any]:
    """One row per fact row (the latest whole months when the fact passes the limit)."""
    star = model["star"]
    fact = star["fact"]
    columns, select = flat_select(target, model, since)
    rows = [[_value(v) for v in row] for row in target.query(select)]
    if fact.get("date"):
        rows = [[_date(row[0]), *row[1:]] for row in rows]
    rows.sort(key=lambda row: [str(v) for v in row])  # same data, same version, whatever order the engine returns
    sums = ", ".join(["COUNT(*)", *(f'SUM(f."{m}")' for m in fact["measures"])])
    expected = [float(v or 0) for v in target.query(f'SELECT {sums} FROM {target.q("gold", fact["name"])} f{_where(model, since)}')[0]]
    start = len(columns) - len(fact["measures"])
    values = {m: [float(r[start + i] or 0) for r in rows] for i, m in enumerate(fact["measures"])}
    found = [float(len(rows)), *(sum(v) for v in values.values())]
    wrong = [f"{name}: warehouse {a} != dataset {b}" for name, a, b in zip(["rows", *fact["measures"]], expected, found) if abs(a - b) > 1e-6 * max(1.0, abs(a))]
    if wrong:
        raise ValueError("dataset not released, it does not match the warehouse: " + "; ".join(wrong))
    period = {"since": _date(since) if since else None, "rows_in_warehouse": total, "rows_served": len(rows), "complete": since is None}
    source = {**source, "period": period, "dimension_columns": sorted({c for dim, _ in _served_dimensions(star) for c in columns if c == dim["column"]})}
    raw = store.write_rows("raw", dataset, columns, rows, source=source)
    done = store.write_rows("curated", dataset, columns, rows, source=source, parents=[{k: raw[k] for k in ("dataset", "layer", "version", "sha256")}],
                            transformations=[{"step": "serve_gold", "reason": "cleaned in silver and approved by the 12 gates; no statistical treatment, so the KPIs match the warehouse"}])
    return {"dataset": dataset, "version": done["version"], "columns": columns, "totals": dict(zip(["rows", *fact["measures"]], found)), "period": period, "values": values}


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
    limit = int(store.policy["extraction"]["max_rows"])
    source = {"source_id": model["target"], "engine": target.dialect.name, "data_model": model["project"], "model_hash": model_hash(model),
              "env": target.env, "table": target.q("gold", fact["name"]).replace('"', ""), "truncated": False, "masked_columns": []}
    too_large: TooLarge | None = None
    total, since = 0, None
    try:
        total, since = _window(target, model, limit)
    except TooLarge as error:
        too_large, total = error, int(error.args[1])
    summary = _write_summary(store, policy, model, target, dataset, source) if too_large or since is not None else None
    if too_large and (summary is None or "skipped" in summary):
        raise ValueError(too_large.args[0])
    rule = policy["serving_checks"]["concentration"]
    if too_large and summary:
        served = {"dataset": summary["dataset"], "version": summary["version"], "columns": summary["columns"], "totals": summary["totals"],
                  "period": {"since": None, "rows_in_warehouse": total, "rows_served": total, "complete": True}}
    else:
        served = _write_lines(store, model, target, dataset, source, total, since)
    values = served.pop("values", {})
    if summary:  # the KPIs read the whole history, so the check does too
        checks = {}
        for m in fact["measures"]:
            sizes, size_total, count = largest(target, model, m, _where(model, None), int(rule["top_rows"]))
            checks[m] = concentrated(sizes, rule, size_total, count)
    else:
        checks = {m: concentrated(v, rule) for m, v in values.items()}
    customers = summarize(target, model, policy["customer_summary"], limit)
    periods = summarize_periods(target, model, policy, _local_day(str(validation["validated_at"])))
    receipt = {"project": model["project"], "env": target.env, "run_id": validation["run_id"], **served, "matches_warehouse": True,
               "summary": summary, "lines_refused": str(too_large.args[0]) if too_large else None,
               "concentrated": {m: c for m, c in checks.items() if c}, "customers": _write_customers(store, dataset, customers, source),
               "periods": _write_periods(store, dataset, periods, source), "at": datetime.now(timezone.utc).isoformat()}
    path = receipt_path(root, policy, model["project"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf-8")
    return receipt
