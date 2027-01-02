"""Model proposal: Medallion (bronze/silver/quarantine) + Gold star schema, from the data QA report.

Every transform carries the reason that justified it (the QA issue). The proposal is a
draft: grain, dimensions, pruning, marts and vault are confirmed by the user in chat before
staging. Snowflake hierarchies and SCD 2 come later from refine() (modeling.py).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.data_engineering.advisor import report_profile
from scripts.synapse_lib.data_engineering.incremental import propose_load
from scripts.synapse_lib.data_engineering.modeling import propose_marts, propose_vault, validate_extensions
from scripts.synapse_lib.data_engineering.structure_watch import structure_of
from scripts.synapse_lib.data_engineering.target import snake
from scripts.synapse_lib.data_quality.profiler import conventional_keys

ISSUE_TRANSFORMS = {
    "numeric_stored_as_text": ("cast_numeric", "QA: numeric values stored as text"),
    "date_stored_as_text": ("parse_date", "QA: dates stored as text"),
    "inconsistent_categories": ("normalize_category", "QA: categories differ only by case or spaces"),
}
EVENT_ROLE = "fato ou evento"  # role written by data_quality/structure.py
PRUNE_ISSUES = {"column_all_null": "QA: every value is null", "constant_column": "QA: one value covers almost every row"}


def _id_like(name: str, hints: list[str]) -> bool:
    lowered = name.lower()
    return lowered == "id" or lowered.endswith("_id") or any(lowered.startswith(h) or lowered.endswith(h) for h in hints)


def _table_model(table: dict[str, Any], max_exceptions: float = 1.0, code_hints: list[str] | None = None) -> dict[str, Any]:
    """max_exceptions: share of values a conversion may reject; above it the column stays text. In a column named like a
    code (filial, cod_) one exception is enough: 123-SP is a valid code, not a wrong number."""
    issues: dict[str, list[str]] = {}
    exceptions = {(i["column"], i["code"]): 1.0 - float(i["metric"]) for i in table.get("issues", []) if i.get("column") and i.get("metric") is not None}
    for issue in table.get("issues", []):
        if issue.get("column"):
            issues.setdefault(issue["column"], []).append(issue["code"])
    used: set[str] = set()
    columns = []
    for name, stats in table.get("columns", {}).items():
        if name.startswith("__"):
            continue
        target = snake(name)
        while target in used or target.startswith("_"):
            target = f"{target}_x"
        used.add(target)
        codes = issues.get(name, [])
        transforms = [{"name": "trim", "reason": "standard text hygiene"}] if stats.get("kind") == "text" else []
        kind = {"numeric": "numeric", "date": "timestamp"}.get(stats.get("kind", "text"), "text")
        for code in codes:
            if code in ISSUE_TRANSFORMS and not stats.get("sensitive"):
                transform, reason = ISSUE_TRANSFORMS[code]
                if transform in {"cast_numeric", "parse_date"} and exceptions.get((name, code), 0.0) > (0.0 if any(h in target for h in code_hints or []) else max_exceptions):
                    continue
                transforms.append({"name": transform, "reason": reason})
                kind = {"cast_numeric": "numeric", "parse_date": "timestamp"}.get(transform, kind)
        if stats.get("sensitive"):  # arrives masked from the read-only connector: keep as text, never cast
            kind, transforms = "text", []
        prune = next((PRUNE_ISSUES[c] for c in codes if c in PRUNE_ISSUES), None)
        columns.append({
            "source": name, "name": target, "type": kind, "transforms": transforms,
            "sensitive": bool(stats.get("sensitive")), "prune": bool(prune), "prune_reason": prune,
            "sample_distinct": stats.get("sample_distinct"), "distinct": stats.get("distinct"), "null_rate": stats.get("null_rate"),
        })
    return {"source_table": table["table"], "name": snake(table["table"].split(".")[-1]), "row_count": table.get("row_count", 0), "columns": columns}


def _unique_key(table: dict[str, Any], model: dict[str, Any], declared: list[str], profiled: dict[str, Any] | None = None,
                id_hints: list[str] | None = None) -> dict[str, Any] | None:
    """Key the full load enforces: declared in the source, primary key of the database, named like the table key and unique
    (or reported duplicated by the QA, unless the profile found the composite key that explains the repetition), or a single
    code the profile proved unique or almost (pedidos.numero)."""
    by_source = {c["source"]: c for c in model["columns"]}
    keys = (profiled or {}).get("keys", [])
    database = next((k["columns"] for k in keys if k["origin"] == "database_primary_key"), None)
    if declared:
        chosen, why = list(declared), "declared in config/data_sources.json primary_keys"
    elif database:
        chosen, why = list(database), "primary key of the source database"
    else:
        issues = {i["column"]: i for i in table.get("issues", []) if i.get("code") in {"key_duplicated", "key_null"} and i.get("column")}
        names = conventional_keys(table["table"], list(by_source))
        flagged = next((n for n in names if n in issues), None)
        rows = model.get("row_count") or 0
        unique = next((n for n in names if rows and by_source[n].get("distinct") == rows and by_source[n].get("null_rate") == 0), None)
        if not flagged and not unique:
            single = next((k for k in [*keys, *(profiled or {}).get("near_keys", [])] if len(k["columns"]) == 1 and _id_like(k["columns"][0], id_hints or [])), None)
            column = by_source.get(single["columns"][0]) if single else None
            if single is None or column is None or column["sensitive"]:
                return None
            state = f"with {single['repeated']} repeated rows" if single["repeated"] else "unique"
            return {"columns": [column["name"]], "reason": f"code {state} in the profile: confirm the grain"}
        composite = next((k["columns"] for k in keys if len(k["columns"]) > 1), None) if flagged and not unique else None
        if composite:
            chosen, why = list(composite), f"{flagged} repeats and {' + '.join(composite)} is unique in the profile: confirm the grain"
            columns = [by_source.get(name) for name in chosen]
            return None if any(c is None or c["sensitive"] for c in columns) else {"columns": [c["name"] for c in columns if c], "reason": why}
        chosen = [str(unique or flagged)]
        why = "named like the table key and unique in the QA" if unique else f"QA: {issues[flagged]['code']} ({issues[flagged].get('detail', '')})"
    columns = [by_source.get(name) for name in chosen]
    if any(c is None or c["sensitive"] for c in columns):  # masked values are all equal: they cannot identify a row
        return None
    return {"columns": [c["name"] for c in columns if c], "reason": why}


def _related_dimensions(fact: dict[str, Any], tables: list[dict[str, Any]], relationships: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One dimension per table the fact points to: its key plus the descriptive text columns."""
    by_source = {t["source_table"]: t for t in tables}
    out: list[dict[str, Any]] = []
    for relation in relationships:
        child, fk = relation["from"].rsplit(".", 1)
        parent, pk = relation["to"].rsplit(".", 1)
        related = by_source.get(parent)
        if child != fact["source_table"] or related is None or parent == child:
            continue
        own = next((c for c in fact["columns"] if c["source"] == fk), None)
        key = next((c for c in related["columns"] if c["source"] == pk), None)
        if own is None or key is None or own["type"] != key["type"] or any(c["prune"] or c["sensitive"] for c in (own, key)):
            continue
        if any(d["column"] == own["name"] for d in out):
            continue
        attributes = [c["name"] for c in related["columns"] if c["type"] == "text" and not c["prune"] and not c["sensitive"]
                      and c["name"] not in (key["name"], own["name"])]
        name = f"dim_{related['name']}"
        if any(d["name"] == name for d in out):  # two links to the same table (buyer and seller): one dimension per role
            name = f"{name}_{own['name']}"
        out.append({"name": name, "column": own["name"], "table": related["name"], "table_key": key["name"],
                    "attributes": attributes, "parents": [], "scd": 1,
                    "reason": f"{relation.get('origin', 'declared')} relationship {relation['from']} -> {relation['to']}"})
    return out


def _header(fact: dict[str, Any], related: list[dict[str, Any]], tables: list[dict[str, Any]], profiled: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """Header of a detail fact (order of the order items): the event table it points to, inside its key or holding the date it lacks.

    One header row per detail row, or the join would multiply the measures: the header must have its key enforced.
    """
    grain = set(((profiled.get(fact["source_table"]) or {}).get("grain") or {}).get("columns") or [])
    dated = any(c["type"] == "timestamp" and not c["prune"] and not c["sensitive"] for c in fact["columns"])
    by_name, found = {t["name"]: t for t in tables}, []
    for dim in related:
        header = by_name[dim["table"]]
        source = next(c["source"] for c in fact["columns"] if c["name"] == dim["column"])
        if (profiled.get(header["source_table"]) or {}).get("role") != EVENT_ROLE or (header.get("unique_key") or {}).get("columns") != [dim["table_key"]]:
            continue
        if source in grain or not dated:
            found.append((source not in grain, {"table": header["name"], "column": dim["column"], "key": dim["table_key"]}))
    return min(found, key=lambda item: item[0])[1] if found else None


def _is_measure(column: dict[str, Any], limits: dict[str, Any], id_hints: list[str]) -> bool:
    """Numeric and additive-looking: not an identifier or code, many distinct values unless named like a measure."""
    name = column["source"].lower()
    if column["type"] != "numeric" or _id_like(name, id_hints):
        return False
    if any(hint in name for hint in limits["measure_name_hints"]):
        return True
    if any(hint in name or hint in column["name"] for hint in limits["code_name_hints"]):
        return False
    return (column.get("sample_distinct") or 0) >= limits["measure_min_distinct"]


def _star(tables: list[dict[str, Any]], policy: dict[str, Any], id_hints: list[str],
          relationships: list[dict[str, Any]] | None = None, profiled: dict[str, dict[str, Any]] | None = None) -> dict[str, Any] | None:
    profiled = profiled or {}
    limits = policy["advisor_thresholds"]
    best = None
    for table in sorted(tables, key=lambda t: -t["row_count"]):
        live = [c for c in table["columns"] if not c["prune"] and not c["sensitive"]]
        measures = [c["name"] for c in live if _is_measure(c, limits, id_hints)]
        if measures:
            best = (table, live, measures)
            break
    if best is None:
        return None
    table, live, measures = best
    profile = profiled.get(table["source_table"]) or {}
    related = _related_dimensions(table, tables, relationships or [])
    header, header_date = _header(table, related, tables, profiled), None
    inherited: list[dict[str, Any]] = []
    if header:  # customer, seller and date of the order reach the item through the order
        origin = next(t for t in tables if t["name"] == header["table"])
        used = {d["column"] for d in related} | {c["name"] for c in live}
        for dim in _related_dimensions(origin, tables, relationships or []):
            if dim["column"] in used:
                continue
            if any(d["name"] == dim["name"] for d in [*related, *inherited]):
                dim["name"] = f"{dim['name']}_{dim['column']}"
            inherited.append({**dim, "via": header["table"], "reason": f"through {header['table']}: {dim['reason']}"})
        header_date = next((c["name"] for c in origin["columns"] if c["type"] == "timestamp" and not c["prune"] and not c["sensitive"]), None)
        kept = [c["name"] for c in origin["columns"] if not c["prune"] and not c["sensitive"] and _is_measure(c, limits, id_hints)]
        header["reason"] = (f"each row belongs to one {header['table']} row" + (f"; {', '.join(kept)} stay in silver (they would repeat on every row of the fact)" if kept else ""))
    related = [*related, *inherited][: limits["max_dimensions"]]
    taken = {d["name"] for d in related}
    linked = {d["column"] for d in related}  # already a dimension through the table it points to
    categories = sorted(
        (c for c in live if c["type"] in {"text", "numeric"} and f"dim_{c['name']}" not in taken and c["name"] not in measures and c["name"] not in linked and not _id_like(c["source"], id_hints)
         and c["source"] not in profile.get("sequence", [])  # line number: part of the key, not a category
         and c.get("sample_distinct") and limits["dimension_min_distinct"] <= c["sample_distinct"] <= limits["dimension_max_distinct"]),
        key=lambda c: (c["type"] != "text", -c["sample_distinct"]),  # business categories first, richest first; flags stay in silver
    )[: limits["max_dimensions"] - len(related)]
    dates = [c["name"] for c in live if c["type"] == "timestamp"]
    fact: dict[str, Any] = {"name": f"fact_{table['name']}", "from": table["name"], "measures": measures, "date": dates[0] if dates else None}
    if header:
        fact["header"] = header
        if not dates and header_date:
            fact["date"], fact["date_via"] = header_date, header["table"]
    return {
        "fact": fact,
        "dimensions": [*related, *({"name": f"dim_{c['name']}", "column": c["name"], "attributes": [], "parents": [], "scd": 1,
                        "reason": f"{'code' if c['type'] == 'numeric' else 'category'} with {c['sample_distinct']} values in the QA sample"} for c in categories)],
        "grain": f"{(profile['grain']['text'] if (profile.get('grain') or {}).get('columns') else '') or 'one row per row of ' + table['name'] + ' in silver'} (draft: confirm in chat)",
        "date_dimension": bool(fact["date"]),
    }


def propose_model(project: str, source: dict[str, Any], target_id: str, report: dict[str, Any], policy: dict[str, Any],
                  id_hints: list[str], tables: list[str] | None = None) -> dict[str, Any]:
    chosen = [t for t in report.get("tables", []) if t.get("row_count") and (not tables or t["table"] in tables)]
    chosen = chosen[: policy["limits"]["max_tables_per_run"]]
    models = [_table_model(t, float(policy["limits"]["max_quarantine_rate"]), policy["advisor_thresholds"]["code_name_hints"]) for t in chosen]
    historical = {name.lower() for name in source.get("historical_tables", [])}
    for model in models:
        model["historical"] = model["source_table"].lower() in historical
        model["load_proposal"] = propose_load(model, policy, id_hints)  # decided in chat: refine --load TABLE=proposal
    profiled = {t["table"]: t for t in (report.get("structure") or {}).get("tables", [])}
    for table, model in zip(chosen, models):
        key = _unique_key(table, model, source.get("primary_keys", {}).get(table["table"], []), profiled.get(table["table"]), id_hints)
        if key:
            model["unique_key"] = key  # repeated keys go to quarantine; corrected in chat: refine --key TABLE=COL|none
    star = _star(models, policy, id_hints, report.get("catalog", {}).get("relationships", []), profiled)
    profile, limits = report_profile(report), policy["advisor_thresholds"]
    vault_fit = profile["tables_with_rows"] >= limits["vault_min_tables"] and profile["relationships"] == 0
    vault_why = (f"{profile['tables_with_rows']} tables and no declared relationships" if vault_fit
                 else "off: few tables or relationships already declared; turn on in chat if history and lineage per business key matter")
    return {
        "schema": "synapse-data-model.v2",
        "project": project,
        "source": source["id"],
        "target": target_id,
        "data_quality_report_generated_at": report.get("generated_at"),
        "source_structure": structure_of(report, [t["table"] for t in chosen]),  # compared with every newer profile
        "status": "draft",
        "confirmed_by": None,
        "pruning_applies": "only after the model is confirmed",
        "tables": models,
        "star": star,
        "marts": propose_marts(star, policy),
        "vault": propose_vault(models, id_hints, vault_fit, vault_why),
        "proposals": {"hierarchies": []},
        "proposed_at": datetime.now(timezone.utc).isoformat(),
    }


def model_hash(model: dict[str, Any]) -> str:
    keys = ("project", "source", "target", "tables", "star", "marts", "vault")
    stable = {key: model[key] for key in keys if key in model}  # phase 8a models keep their hash
    return hashlib.sha256(json.dumps(stable, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def model_path(root: Path, policy: dict[str, Any], project: str) -> Path:
    return root / policy["project_files"]["models_dir"] / f"{project}.json"


def load_model(root: Path, policy: dict[str, Any], project: str) -> dict[str, Any]:
    path = model_path(root, policy, project)
    if not path.exists():
        raise ValueError(f"no model for {project}; run: python scripts/synapse_de.py design --project {project} --source <id>")
    model: dict[str, Any] = json.loads(path.read_text(encoding="utf-8-sig"))
    return model


def save_model(root: Path, policy: dict[str, Any], model: dict[str, Any]) -> Path:
    path = model_path(root, policy, model["project"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(model, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def validate_model(model: dict[str, Any]) -> list[str]:
    problems = []
    for table in model.get("tables", []):
        for column in table["columns"]:
            for transform in column.get("transforms", []):
                if not str(transform.get("reason", "")).strip():
                    problems.append(f"{table['name']}.{column['name']}: transform {transform.get('name')} has no reason")
            if column.get("prune") and not column.get("prune_reason"):
                problems.append(f"{table['name']}.{column['name']}: pruning has no reason")
    star = model.get("star") or {}
    for dim in star.get("dimensions", []):
        if not str(dim.get("reason", "")).strip():
            problems.append(f"{dim.get('name')}: dimension has no reason")
    return problems + validate_extensions(model)
