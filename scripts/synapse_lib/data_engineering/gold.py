"""Gold layer: star or snowflake dimensions (SCD 1 or 2), date dimension, fact, and data marts as views.

SCD 1 dimensions are rebuilt from silver on every run. SCD 2 dimensions are insert-only:
a new version (higher key, _valid_from) only when an attribute changes, and the fact points
to the current version. In a snowflake the fact references only the lowest level and the
child dimension stores its parent key. Marts are views over gold: they hold no data.

Incremental facts (phase 8d): SCD 1 dimensions keep their keys (new values get new keys,
changed attributes replace the row with the same key), and the fact is upserted by the
source key for the rows changed in the run; deleted rows stay with _deleted = 1 and the
marts show only live rows. Facts point to the dimension version current at load time.

Header and detail (order and items): the fact stays at the item, the lowest grain, and reaches
the customer, seller and date of the order through fact.header; order totals stay in silver.
"""

from __future__ import annotations

from typing import Any

from scripts.synapse_lib.data_engineering.dialects import column_text
from scripts.synapse_lib.data_engineering.incremental import is_incremental

UNKNOWN = "(desconhecido)"


def _q(name: str) -> str:
    return f'"{name}"'


def dimensions(star: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {dim["name"]: dim for dim in star.get("dimensions", [])}


def parent_names(star: dict[str, Any]) -> set[str]:
    return {parent for dim in star.get("dimensions", []) for parent in dim.get("parents", [])}


def fact_dimensions(star: dict[str, Any]) -> list[dict[str, Any]]:
    """Dimensions referenced by the fact: in a snowflake, only the lowest level."""
    parents = parent_names(star)
    return [dim for dim in star.get("dimensions", []) if dim["name"] not in parents]


def ordered_dimensions(star: dict[str, Any]) -> list[dict[str, Any]]:
    """Parents before children (the model validator rejects cycles)."""
    by_name, done, out = dimensions(star), set(), []

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in done or name in path or name not in by_name:
            return
        for parent in by_name[name].get("parents", []):
            visit(parent, (*path, name))
        done.add(name)
        out.append(by_name[name])

    for dim in star.get("dimensions", []):
        visit(dim["name"], ())
    return out


def dimension_columns(dim: dict[str, Any], by_name: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    col = dim["column"]
    columns = [(f"{col}_key", "integer"), (col, "text"), *((a, "text") for a in dim.get("attributes", []))]
    if dim.get("scd", 1) == 2:
        return [*columns, ("_valid_from", "timestamp")]
    return [*columns, *((f'{by_name[p]["column"]}_key', "integer") for p in dim.get("parents", []))]


def silver_source(model: dict[str, Any], dim: dict[str, Any]) -> tuple[str, str]:
    """(silver table, key column) a dimension is read from: a related table when it names one, else the fact table."""
    return str(dim.get("table") or model["star"]["fact"]["from"]), str(dim.get("table_key") or dim["column"])


def header_join(names: Any, model: dict[str, Any]) -> str:
    """Join of a detail fact to its header (h): one row per key, so it never multiplies the measures."""
    header = model["star"]["fact"].get("header")
    if not header:
        return ""
    return f' LEFT JOIN {names.q("silver", header["table"])} h ON h."{header["key"]}" = s."{header["column"]}"'


def _grouped(names: Any, model: dict[str, Any], dim: dict[str, Any], by_name: dict[str, dict[str, Any]]) -> str:
    table, col = silver_source(model, dim)
    d, silver = names.dialect, names.q("silver", table)
    picks = [f"MAX({column_text(d, model, table, a)}) AS a_{i}" for i, a in enumerate(dim.get("attributes", []))]
    picks += [f'MAX({column_text(d, model, table, by_name[p]["column"])}) AS p_{i}' for i, p in enumerate(dim.get("parents", []))]
    return (f"SELECT {column_text(d, model, table, col)} AS v{''.join(', ' + pick for pick in picks)} FROM {silver} "
            f"WHERE {_q(col)} IS NOT NULL GROUP BY {column_text(d, model, table, col)}")


def gold_objects(names: Any, model: dict[str, Any], load_ts: Any) -> list[dict[str, Any]]:
    """{name, kind, columns, loads [(sql, params)], persistent, unknown} for every gold table, in load order."""
    star = model.get("star")
    if not star:
        return []
    fact = star["fact"]
    silver = names.q("silver", fact["from"])
    d = names.dialect
    by_name = dimensions(star)
    inc = incremental_fact(model)
    out: list[dict[str, Any]] = []
    for dim in ordered_dimensions(star):
        col, table = dim["column"], names.q("gold", dim["name"])
        columns = dimension_columns(dim, by_name)
        attrs = dim.get("attributes", [])
        names_sql = ", ".join(_q(c) for c, _ in columns)
        if dim.get("scd", 1) == 2:
            same = " AND ".join(f'(c."{a}" = d.a_{i} OR (c."{a}" IS NULL AND d.a_{i} IS NULL))' for i, a in enumerate(attrs)) or "1 = 1"
            load = (f"INSERT INTO {table} ({names_sql}) "
                    f'SELECT (SELECT COALESCE(MAX(m."{col}_key"), 0) FROM {table} m WHERE m."{col}_key" > 0) + ROW_NUMBER() OVER (ORDER BY d.v), '
                    f"d.v{''.join(f', d.a_{i}' for i in range(len(attrs)))}, {d.param} FROM ({_grouped(names, model, dim, by_name)}) d "
                    f'WHERE NOT EXISTS (SELECT 1 FROM {table} c WHERE c."{col}" = d.v '
                    f'AND c."{col}_key" = (SELECT MAX(x."{col}_key") FROM {table} x WHERE x."{col}" = d.v) AND {same})')
            out.append({"name": dim["name"], "kind": "dimension", "columns": columns, "loads": [(load, [d.adapt("timestamp", load_ts)])],
                        "persistent": True, "unknown": [-1, UNKNOWN, *([None] * len(attrs)), None]})
            continue
        parents = dim.get("parents", [])
        if inc:  # stable keys: merged in Python against the grouped silver (see merge_scd1)
            out.append({"name": dim["name"], "kind": "dimension", "columns": columns, "loads": [], "persistent": True, "merge": dim["name"],
                        "unknown": [-1, UNKNOWN, *([None] * len(attrs)), *([-1] * len(parents))]})
            continue
        joins = "".join(f' LEFT JOIN {names.q("gold", p)} p{i} ON p{i}."{by_name[p]["column"]}" = d.p_{i}' for i, p in enumerate(parents))
        select = (f"ROW_NUMBER() OVER (ORDER BY d.v), d.v{''.join(f', d.a_{i}' for i in range(len(attrs)))}"
                  f"""{''.join(f', COALESCE(p{i}."{by_name[p]["column"]}_key", -1)' for i, p in enumerate(parents))}""")
        load = f"INSERT INTO {table} ({names_sql}) SELECT {select} FROM ({_grouped(names, model, dim, by_name)}) d{joins}"
        out.append({"name": dim["name"], "kind": "dimension", "columns": columns, "loads": [(load, [])], "persistent": False,
                    "unknown": [-1, UNKNOWN, *([None] * len(attrs)), *([-1] * len(parents))]})
    if fact.get("date"):
        key = d.date_key(_q(fact["date"]))
        month = f"({d.idiv('k', '100')}) % 100"
        out.append({"name": "dim_date", "kind": "date", "persistent": False, "unknown": [-1, None, None, None, None],
                    "columns": [("date_key", "integer"), ("year", "integer"), ("month", "integer"), ("day", "integer"), ("quarter", "integer")],
                    "loads": [(f'INSERT INTO {names.q("gold", "dim_date")} ("date_key", "year", "month", "day", "quarter") '
                               f"SELECT k, {d.idiv('k', '10000')}, {month}, k % 100, {d.idiv(f'({month} - 1)', '3')} + 1 "
                               f'FROM (SELECT DISTINCT {key} AS k FROM {names.q("silver", fact.get("date_via") or fact["from"])} WHERE "{fact["date"]}" IS NOT NULL) d', [])]})
    fact_columns: list[tuple[str, str]] = []
    fact_select: list[str] = []
    fact_joins: list[str] = []
    for i, dim in enumerate(fact_dimensions(star)):
        col = dim["column"]
        fact_columns.append((f"{col}_key", "integer"))
        fact_select.append(f'COALESCE(d{i}."{col}_key", -1)')
        source = names.q("gold", dim["name"])
        if dim.get("scd", 1) == 2:  # current version: the highest key of the value
            source = f'(SELECT "{col}", MAX("{col}_key") AS "{col}_key" FROM {source} WHERE "{col}_key" > 0 GROUP BY "{col}")'
        fact_joins.append(f'LEFT JOIN {source} d{i} ON d{i}."{col}" = {column_text(d, model, dim.get("via") or fact["from"], col, "h." if dim.get("via") else "s.")}')
    if fact.get("date"):
        fact_columns.append(("date_key", "integer"))
        fact_select.append(f"COALESCE({d.date_key(('h.' if fact.get('date_via') else 's.') + _q(fact['date']))}, -1)")
    fact_columns += [(m, "numeric") for m in fact["measures"]] + [("_row_hash", "text")]
    fact_select += [f's."{m}"' for m in fact["measures"]] + ['s."_row_hash"']
    if inc:
        fact_columns += [("_key_hash", "key"), ("_deleted", "integer")]
        fact_select += ['s."_key_hash"', 's."_deleted"']
        select_all = f'SELECT {", ".join(fact_select)} FROM {silver} s{header_join(names, model)} {" ".join(fact_joins)}'
        changed = f's."_batch_id" = {d.param}'
        if fact.get("header"):  # the order changed (another customer or date): its items are written again
            header = fact["header"]
            changed = f'({changed} OR s."{header["column"]}" IN (SELECT "{header["key"]}" FROM {names.q("silver", header["table"])} WHERE "_batch_id" = {d.param}))'
        out.append({"name": fact["name"], "kind": "fact", "persistent": True, "unknown": None, "columns": fact_columns, "loads": [],
                    "index": "_key_hash", "upsert": {"key": "_key_hash", "select_all": select_all,
                                                     "select_run": f'{select_all} WHERE {changed}', "params": 2 if fact.get("header") else 1,
                                                     "keys_run": f'SELECT s."_key_hash" FROM {silver} s WHERE {changed}'}})
        return out
    out.append({"name": fact["name"], "kind": "fact", "persistent": False, "unknown": None, "columns": fact_columns,
                "loads": [(f'INSERT INTO {names.q("gold", fact["name"])} ({", ".join(_q(c) for c, _ in fact_columns)}) '
                           f'SELECT {", ".join(fact_select)} FROM {silver} s{header_join(names, model)} {" ".join(fact_joins)}', [])]})
    return out


def mart_views(names: Any, model: dict[str, Any]) -> list[dict[str, Any]]:
    """{name, columns, select} for every view of every mart."""
    star = model.get("star")
    if not star:
        return []
    by_name = dimensions(star)
    fact_dims = {dim["name"] for dim in fact_dimensions(star)}
    out = []
    for mart in model.get("marts", []):
        keys = [f'{by_name[n]["column"]}_key' for n in mart["dimensions"] if n in fact_dims]
        if star["fact"].get("date"):
            keys.append("date_key")
        columns = keys + list(mart["measures"])
        live = ' WHERE "_deleted" = 0' if incremental_fact(model) else ""
        out.append({"name": f"{mart['name']}_fact", "columns": columns,
                    "select": f'SELECT {", ".join(_q(c) for c in columns)} FROM {names.q("gold", star["fact"]["name"])}{live}'})
        shown = list(mart["dimensions"]) + (["dim_date"] if star["fact"].get("date") else [])
        for name in shown:
            dim_columns = [c for c, _ in dimension_columns(by_name[name], by_name)] if name in by_name else ["date_key", "year", "month", "day", "quarter"]
            out.append({"name": f"{mart['name']}_{name}", "columns": dim_columns,
                        "select": f'SELECT {", ".join(_q(c) for c in dim_columns)} FROM {names.q("gold", name)}'})
    return out


def incremental_fact(model: dict[str, Any]) -> bool:
    star = model.get("star") or {}
    table = next((t for t in model.get("tables", []) if t["name"] == star.get("fact", {}).get("from")), None)
    return is_incremental(table)


def merge_scd1(names: Any, model: dict[str, Any], dim_name: str) -> int:
    """SCD 1 with stable keys: new values get the next keys, changed attributes or parents replace the row (same key).

    Values that disappear from silver stay (facts of deleted rows still point to them). Returns rows written.
    """
    star = model["star"]
    by_name = dimensions(star)
    dim = by_name[dim_name]
    col, attrs, parents = dim["column"], dim.get("attributes", []), dim.get("parents", [])
    columns = [c for c, _ in dimension_columns(dim, by_name)]
    parent_keys = []
    for parent in parents:
        pcol = by_name[parent]["column"]
        rows = names.query(f'SELECT "{pcol}", "{pcol}_key" FROM {names.q("gold", parent)} WHERE "{pcol}_key" > 0')
        parent_keys.append({str(v): int(k) for v, k in rows})
    wanted: dict[str, list[Any]] = {}
    for row in names.query(_grouped(names, model, dim, by_name)):
        value, rest = str(row[0]), list(row[1:])
        found: list[Any] = [None if v is None else str(v) for v in rest[:len(attrs)]]
        found += [parent_keys[i].get(str(v), -1) if v is not None else -1 for i, v in enumerate(rest[len(attrs):])]
        wanted[value] = found
    current = {}
    for row in names.query(f'SELECT {", ".join(_q(c) for c in columns)} FROM {names.q("gold", dim_name)} WHERE "{col}_key" > 0'):
        current[str(row[1])] = (int(row[0]), [None if v is None else (int(v) if i >= len(attrs) else str(v)) for i, v in enumerate(row[2:])])
    next_key = max((key for key, _ in current.values()), default=0) + 1
    rows_out = []
    for value in sorted(wanted):
        if value in current:
            key, have = current[value]
            if have == wanted[value]:
                continue
        else:
            key, next_key = next_key, next_key + 1
        rows_out.append([key, value, *wanted[value]])
    names.upsert_rows("gold", dim_name, f"{col}_key", columns, rows_out)
    return len(rows_out)
