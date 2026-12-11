"""Gold layer: star or snowflake dimensions (SCD 1 or 2), date dimension, fact, and data marts as views.

SCD 1 dimensions are rebuilt from silver on every run. SCD 2 dimensions are insert-only:
a new version (higher key, _valid_from) only when an attribute changes, and the fact points
to the current version. In a snowflake the fact references only the lowest level and the
child dimension stores its parent key. Marts are views over gold: they hold no data.
"""

from __future__ import annotations

from typing import Any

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


def _grouped(names: Any, dim: dict[str, Any], by_name: dict[str, dict[str, Any]], silver: str) -> str:
    d, col = names.dialect, dim["column"]
    picks = [f"MAX({d.text(_q(a))}) AS a_{i}" for i, a in enumerate(dim.get("attributes", []))]
    picks += [f'MAX({d.text(_q(by_name[p]["column"]))}) AS p_{i}' for i, p in enumerate(dim.get("parents", []))]
    return (f"SELECT {d.text(_q(col))} AS v{''.join(', ' + pick for pick in picks)} FROM {silver} "
            f"WHERE {_q(col)} IS NOT NULL GROUP BY {d.text(_q(col))}")


def gold_objects(names: Any, model: dict[str, Any], load_ts: Any) -> list[dict[str, Any]]:
    """{name, kind, columns, loads [(sql, params)], persistent, unknown} for every gold table, in load order."""
    star = model.get("star")
    if not star:
        return []
    fact = star["fact"]
    silver = names.q("silver", fact["from"])
    d = names.dialect
    by_name = dimensions(star)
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
                    f"d.v{''.join(f', d.a_{i}' for i in range(len(attrs)))}, {d.param} FROM ({_grouped(names, dim, by_name, silver)}) d "
                    f'WHERE NOT EXISTS (SELECT 1 FROM {table} c WHERE c."{col}" = d.v '
                    f'AND c."{col}_key" = (SELECT MAX(x."{col}_key") FROM {table} x WHERE x."{col}" = d.v) AND {same})')
            out.append({"name": dim["name"], "kind": "dimension", "columns": columns, "loads": [(load, [d.adapt("timestamp", load_ts)])],
                        "persistent": True, "unknown": [-1, UNKNOWN, *([None] * len(attrs)), None]})
            continue
        parents = dim.get("parents", [])
        joins = "".join(f' LEFT JOIN {names.q("gold", p)} p{i} ON p{i}."{by_name[p]["column"]}" = d.p_{i}' for i, p in enumerate(parents))
        select = (f"ROW_NUMBER() OVER (ORDER BY d.v), d.v{''.join(f', d.a_{i}' for i in range(len(attrs)))}"
                  f"""{''.join(f', COALESCE(p{i}."{by_name[p]["column"]}_key", -1)' for i, p in enumerate(parents))}""")
        load = f"INSERT INTO {table} ({names_sql}) SELECT {select} FROM ({_grouped(names, dim, by_name, silver)}) d{joins}"
        out.append({"name": dim["name"], "kind": "dimension", "columns": columns, "loads": [(load, [])], "persistent": False,
                    "unknown": [-1, UNKNOWN, *([None] * len(attrs)), *([-1] * len(parents))]})
    if fact.get("date"):
        key = d.date_key(_q(fact["date"]))
        month = f"({d.idiv('k', '100')}) % 100"
        out.append({"name": "dim_date", "kind": "date", "persistent": False, "unknown": [-1, None, None, None, None],
                    "columns": [("date_key", "integer"), ("year", "integer"), ("month", "integer"), ("day", "integer"), ("quarter", "integer")],
                    "loads": [(f'INSERT INTO {names.q("gold", "dim_date")} ("date_key", "year", "month", "day", "quarter") '
                               f"SELECT k, {d.idiv('k', '10000')}, {month}, k % 100, {d.idiv(f'({month} - 1)', '3')} + 1 "
                               f'FROM (SELECT DISTINCT {key} AS k FROM {silver} WHERE "{fact["date"]}" IS NOT NULL) d', [])]})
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
        fact_joins.append(f'LEFT JOIN {source} d{i} ON d{i}."{col}" = {d.text("s." + _q(col))}')
    if fact.get("date"):
        fact_columns.append(("date_key", "integer"))
        fact_select.append(f"COALESCE({d.date_key('s.' + _q(fact['date']))}, -1)")
    fact_columns += [(m, "numeric") for m in fact["measures"]] + [("_row_hash", "text")]
    fact_select += [f's."{m}"' for m in fact["measures"]] + ['s."_row_hash"']
    out.append({"name": fact["name"], "kind": "fact", "persistent": False, "unknown": None, "columns": fact_columns,
                "loads": [(f'INSERT INTO {names.q("gold", fact["name"])} ({", ".join(_q(c) for c, _ in fact_columns)}) '
                           f'SELECT {", ".join(fact_select)} FROM {silver} s {" ".join(fact_joins)}', [])]})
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
        out.append({"name": f"{mart['name']}_fact", "columns": columns,
                    "select": f'SELECT {", ".join(_q(c) for c in columns)} FROM {names.q("gold", star["fact"]["name"])}'})
        shown = list(mart["dimensions"]) + (["dim_date"] if star["fact"].get("date") else [])
        for name in shown:
            dim_columns = [c for c, _ in dimension_columns(by_name[name], by_name)] if name in by_name else ["date_key", "year", "month", "day", "quarter"]
            out.append({"name": f"{mart['name']}_{name}", "columns": dim_columns,
                        "select": f'SELECT {", ".join(_q(c) for c in dim_columns)} FROM {names.q("gold", name)}'})
    return out
