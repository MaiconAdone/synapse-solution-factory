"""Phase 8b modeling: data marts and data vault proposals, snowflake hierarchy detection, model refinement.

Everything here is a proposal: marts and vault go into the draft model, hierarchies found in
dev silver go into model["proposals"], and every change made by refine() returns the model
to draft so grain, dimensions, hierarchies, SCD and marts are confirmed again in chat.
"""

from __future__ import annotations

import re
from typing import Any

from scripts.synapse_lib.data_engineering.incremental import is_incremental, parse_load, validate_load

NAME = re.compile(r"[a-z][a-z0-9_]{1,30}")


def _q(name: str) -> str:
    return f'"{name}"'


def _id_like(name: str, hints: list[str]) -> bool:
    lowered = name.lower()
    return lowered == "id" or lowered.endswith("_id") or any(lowered.startswith(h) or lowered.endswith(h) for h in hints)


def propose_marts(star: dict[str, Any] | None, policy: dict[str, Any]) -> list[dict[str, Any]]:
    """One mart per business area whose keywords match at least min_dimensions dimensions."""
    if not star:
        return []
    rules = policy["modeling"]["marts"]
    out = []
    for area, words in rules["areas"].items():
        dims = [dim["name"] for dim in star["dimensions"] if any(w in dim["column"].lower() for w in words)]
        if len(dims) < int(rules["min_dimensions"]):
            continue
        measures = [m for m in star["fact"]["measures"] if any(w in m.lower() for w in words)] or list(star["fact"]["measures"])
        out.append({"name": area, "dimensions": dims, "measures": measures,
                    "reason": f"dimensions named like {area}: {', '.join(d.removeprefix('dim_') for d in dims)} (draft: confirm in chat)"})
    return out


def propose_vault(tables: list[dict[str, Any]], id_hints: list[str], recommended: bool, why: str) -> dict[str, Any]:
    """Hubs on identifier-like columns, one link per table with two or more hubs, one satellite per table."""
    hubs: dict[str, dict[str, Any]] = {}
    links, satellites, skipped = [], [], []
    for table in tables:
        live = [c for c in table["columns"] if not c.get("prune") and not c.get("sensitive")]
        keys = [c for c in live if _id_like(c["source"], id_hints) and (c.get("distinct") or c.get("sample_distinct") or 0) > 1]
        if not keys:
            skipped.append(f"{table['name']}: no identifier-like column")
            continue
        for column in keys:
            hubs.setdefault(column["name"], {"name": f"hub_{column['name']}", "column": column["name"],
                                             "reason": f"identifier-like column {column['source']} in {table['name']}"})
        main = max(keys, key=lambda c: c.get("distinct") or c.get("sample_distinct") or 0)
        if len(keys) > 1:
            links.append({"name": f"link_{table['name']}", "table": table["name"], "hubs": sorted(hubs[c["name"]]["name"] for c in keys),
                          "reason": f"{len(keys)} business keys in the same row of {table['name']}"})
        key_names = {c["name"] for c in keys}
        satellites.append({"name": f"sat_{table['name']}", "table": table["name"], "hub": hubs[main["name"]]["name"],
                           "attributes": [c["name"] for c in live if c["name"] not in key_names],
                           "reason": f"descriptive history of {table['name']} on its key {main['source']}"})
    return {"enabled": bool(recommended and hubs), "reason": why, "hubs": sorted(hubs.values(), key=lambda h: h["name"]),
            "links": links, "satellites": satellites, "skipped": skipped}


def detect_hierarchies(target: Any, model: dict[str, Any]) -> list[dict[str, Any]]:
    """Functional dependencies between dimension columns in silver: child -> its closest parent."""
    star = model.get("star")
    if not star:
        return []
    silver = target.q("silver", star["fact"]["from"])
    d = target.dialect
    dims = star["dimensions"]
    distinct = {dim["name"]: int(target.query(f'SELECT COUNT(DISTINCT "{dim["column"]}") FROM {silver}')[0][0] or 0) for dim in dims}
    found: dict[str, dict[str, Any]] = {}
    for child in dims:
        for parent in dims:
            if child is parent or child.get("table") or parent.get("table") or not (distinct[child["name"]] > distinct[parent["name"]] > 1):
                continue
            broken = target.query(f'SELECT COUNT(*) FROM (SELECT {d.text(_q(child["column"]))} AS v FROM {silver} '
                                  f'WHERE "{child["column"]}" IS NOT NULL GROUP BY {d.text(_q(child["column"]))} '
                                  f'HAVING COUNT(DISTINCT {d.text(_q(parent["column"]))}) > 1) z')[0][0]
            if broken:
                continue
            best = found.get(child["name"])
            if best is None or distinct[parent["name"]] > distinct[best["parent"]]:  # closest level: the parent with most values
                found[child["name"]] = {"child": child["name"], "parent": parent["name"],
                                        "evidence": f"each of {distinct[child['name']]} {child['column']} values has one {parent['column']} "
                                                    f"({distinct[parent['name']]} values) in dev silver"}
    return sorted(found.values(), key=lambda h: h["child"])


def refine(model: dict[str, Any], *, snowflake: list[str] | None = None, attributes: list[str] | None = None, scd2: list[str] | None = None,
           scd1: list[str] | None = None, marts: list[str] | None = None, drop_marts: list[str] | None = None, vault: str | None = None,
           load: list[str] | None = None, key: list[str] | None = None) -> dict[str, Any]:
    """Apply chat decisions; any change returns the model to draft. Raises ValueError with the problems found."""
    star = model.get("star") or {"dimensions": [], "fact": {"measures": []}}
    by_name = {dim["name"]: dim for dim in star["dimensions"]}

    def dim(name: str) -> dict[str, Any]:
        if name not in by_name:
            raise ValueError(f"unknown dimension {name}; model has {sorted(by_name)}")
        return by_name[name]

    for item in snowflake or []:
        child, _, parent = item.partition(":")
        dim(parent)
        dim(child).setdefault("parents", [])
        if parent not in dim(child)["parents"]:
            dim(child)["parents"].append(parent)
    for item in attributes or []:
        name, _, column = item.partition(":")
        dim(name).setdefault("attributes", [])
        if column and column not in dim(name)["attributes"]:
            dim(name)["attributes"].append(column)
    for name in scd2 or []:
        dim(name)["scd"] = 2
    for name in scd1 or []:
        dim(name)["scd"] = 1
    for spec in marts or []:  # name=measure,measure:dim_x,dim_y
        name, _, rest = spec.partition("=")
        measures, _, dims = rest.partition(":")
        model.setdefault("marts", [])
        model["marts"] = [m for m in model["marts"] if m["name"] != name] + [{
            "name": name, "measures": [m for m in measures.split(",") if m], "dimensions": [x for x in dims.split(",") if x],
            "reason": "defined in chat"}]
    if drop_marts:
        model["marts"] = [m for m in model.get("marts", []) if m["name"] not in set(drop_marts)]
    if vault in {"on", "off"}:
        model.setdefault("vault", {"hubs": [], "links": [], "satellites": []})["enabled"] = vault == "on"
    for spec in load or []:  # TABLE=MODE[,watermark=COL][,key=C1+C2][,lookback=DAYS][,deletes=...] or TABLE=proposal
        name, chosen = parse_load(spec, model)
        table = next(t for t in model["tables"] if t["name"] == name)
        if chosen["mode"] == "full":
            table.pop("load", None)
        else:
            table["load"] = chosen
    for spec in key or []:  # TABLE=COL1+COL2, or TABLE=none when the inferred key is not a key
        name, _, columns = spec.partition("=")
        found = next((t for t in model["tables"] if t["name"] == name.strip()), None)
        if found is None or not columns.strip():
            raise ValueError(f"{spec!r}: use TABLE=COL1+COL2 or TABLE=none; tables: {[t['name'] for t in model['tables']]}")
        if columns.strip() == "none":
            found.pop("unique_key", None)
        else:
            found["unique_key"] = {"columns": [c.strip() for c in columns.split("+") if c.strip()], "reason": "defined in chat"}
    problems = validate_extensions(model)
    if problems:
        raise ValueError("; ".join(problems))
    model.update({"status": "draft", "confirmed_by": None})
    model.pop("confirmed_at", None)
    return model


def _header_problems(star: dict[str, Any], tables: dict[str, dict[str, Any]], columns: dict[str, dict[str, Any]]) -> list[str]:
    fact = star.get("fact") or {}
    header = fact.get("header") or {}
    users = [dim["name"] for dim in star["dimensions"] if dim.get("via")] + (["date"] if fact.get("date_via") else [])
    if not header:
        return [f"{name}: read through a header the fact does not have" for name in users]
    out = [f"{dim['name']}: header is {header['table']}, not {dim['via']}" for dim in star["dimensions"] if dim.get("via", header["table"]) != header["table"]]
    table = tables.get(header["table"])
    own, key = columns.get(fact.get("from", ""), {}).get(header["column"]), columns.get(header["table"], {}).get(header["key"])
    if table is None or own is None or key is None or own["type"] != key["type"]:
        return [*out, f"header {header['table']}: {header['column']} does not match {header['key']} (missing column or other type)"]
    enforced = (table.get("load") or {}).get("key") if is_incremental(table) else (table.get("unique_key") or {}).get("columns")
    if list(enforced or []) != [header["key"]]:  # without one row per key the join would multiply the measures
        out.append(f"header {header['table']}: its key must be {header['key']} (refine --key {header['table']}={header['key']})")
    if fact.get("date_via") and fact.get("date") not in columns[header["table"]]:
        out.append(f"header {header['table']}: date {fact.get('date')} is not a silver column")
    return out


def validate_extensions(model: dict[str, Any]) -> list[str]:
    """Snowflake, attributes, SCD, marts and vault rules (phase 8b) and incremental loads (phase 8d)."""
    problems: list[str] = validate_load(model)
    star = model.get("star") or {"dimensions": [], "fact": {"measures": []}}
    by_name = {dim["name"]: dim for dim in star["dimensions"]}
    fact_table = next((t for t in model.get("tables", []) if t["name"] == star.get("fact", {}).get("from")), None)
    silver = {c["name"] for c in fact_table["columns"]} if fact_table else set()
    by_table = {t["name"]: {c["name"]: c for c in t["columns"]} for t in model.get("tables", [])}
    for table in model.get("tables", []):
        for name in (table.get("unique_key") or {}).get("columns", []):
            column = by_table[table["name"]].get(name)
            if column is None or column.get("sensitive"):
                problems.append(f"{table['name']}: unique key {name} is not a usable column (missing or masked)")
    problems += _header_problems(star, {t["name"]: t for t in model.get("tables", [])}, by_table)
    for dim in star["dimensions"]:
        related = by_table.get(dim.get("table", ""))
        if dim.get("table"):
            own, key = by_table.get(dim.get("via") or star["fact"].get("from", ""), {}).get(dim["column"]), (related or {}).get(dim.get("table_key", ""))
            if own is None or key is None or own["type"] != key["type"]:
                problems.append(f"{dim['name']}: {dim['column']} does not match {dim['table']}.{dim.get('table_key')} (missing column or other type)")
            if dim.get("parents"):
                problems.append(f"{dim['name']}: a dimension read from a related table has no snowflake parent")
        for parent in dim.get("parents", []):
            if parent not in by_name or parent == dim["name"]:
                problems.append(f"{dim['name']}: parent {parent} is not another dimension")
            elif by_name[parent].get("table"):
                problems.append(f"{dim['name']}: parent {parent} is read from a related table")
            elif by_name[parent].get("scd", 1) == 2:
                problems.append(f"{dim['name']}: parent {parent} is SCD 2; parents must be SCD 1")
        for column in dim.get("attributes", []):
            if column not in (related if dim.get("table") and related is not None else silver) or column == dim["column"]:
                problems.append(f"{dim['name']}: attribute {column} is not a silver column of {dim.get('table') or star['fact'].get('from')}")
        if dim.get("scd", 1) == 2 and not dim.get("attributes"):
            problems.append(f"{dim['name']}: SCD 2 needs at least one attribute to version")
        if dim.get("scd", 1) == 2 and dim.get("parents"):
            problems.append(f"{dim['name']}: SCD 2 with a snowflake parent is not supported in phase 8b")
        if dim.get("scd", 1) not in (1, 2):
            problems.append(f"{dim['name']}: scd must be 1 or 2")

    def cyclic(name: str, path: tuple[str, ...]) -> bool:
        if name in path:
            return True
        return any(cyclic(p, (*path, name)) for p in by_name.get(name, {}).get("parents", []))

    problems += [f"{name}: snowflake hierarchy has a cycle" for name in by_name if cyclic(name, ())]
    for mart in model.get("marts", []):
        if not NAME.fullmatch(mart.get("name", "")):
            problems.append(f"mart {mart.get('name')!r}: name must be lowercase letters, digits and _")
        unknown = [m for m in mart.get("measures", []) if m not in star["fact"]["measures"]] + [x for x in mart.get("dimensions", []) if x not in by_name]
        if unknown:
            problems.append(f"mart {mart.get('name')}: unknown measures or dimensions {unknown}")
        if not mart.get("measures") or not mart.get("dimensions"):
            problems.append(f"mart {mart.get('name')}: needs measures and dimensions")
        if not str(mart.get("reason", "")).strip():
            problems.append(f"mart {mart.get('name')}: has no reason")
    vault = model.get("vault") or {}
    if vault.get("enabled"):
        hubs = {h["name"]: h for h in vault.get("hubs", [])}
        if not hubs:
            problems.append("vault: enabled without hubs")
        for item in [*vault.get("hubs", []), *vault.get("links", []), *vault.get("satellites", [])]:
            if not str(item.get("reason", "")).strip():
                problems.append(f"{item.get('name')}: vault object has no reason")
        for link in vault.get("links", []):
            problems += [f"{link['name']}: unknown hub {h}" for h in link["hubs"] if h not in hubs]
        for sat in vault.get("satellites", []):
            if sat["hub"] not in hubs:
                problems.append(f"{sat['name']}: unknown hub {sat['hub']}")
    return problems
