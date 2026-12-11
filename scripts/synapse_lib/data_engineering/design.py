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
from scripts.synapse_lib.data_engineering.target import snake

ISSUE_TRANSFORMS = {
    "numeric_stored_as_text": ("cast_numeric", "QA: numeric values stored as text"),
    "date_stored_as_text": ("parse_date", "QA: dates stored as text"),
    "inconsistent_categories": ("normalize_category", "QA: categories differ only by case or spaces"),
}
PRUNE_ISSUES = {"column_all_null": "QA: every value is null", "constant_column": "QA: one value covers almost every row"}


def _id_like(name: str, hints: list[str]) -> bool:
    lowered = name.lower()
    return lowered == "id" or lowered.endswith("_id") or any(lowered.startswith(h) or lowered.endswith(h) for h in hints)


def _table_model(table: dict[str, Any]) -> dict[str, Any]:
    issues: dict[str, list[str]] = {}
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


def _is_measure(column: dict[str, Any], limits: dict[str, Any], id_hints: list[str]) -> bool:
    """Numeric and additive-looking: not an identifier or code, many distinct values unless named like a measure."""
    name = column["source"].lower()
    if column["type"] != "numeric" or _id_like(name, id_hints):
        return False
    if any(hint in name for hint in limits["measure_name_hints"]):
        return True
    if any(name.startswith(hint) or hint in name for hint in limits["code_name_hints"]):
        return False
    return (column.get("sample_distinct") or 0) >= limits["measure_min_distinct"]


def _star(tables: list[dict[str, Any]], policy: dict[str, Any], id_hints: list[str]) -> dict[str, Any] | None:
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
    categories = sorted(
        (c for c in live if c["type"] in {"text", "numeric"} and c["name"] not in measures and not _id_like(c["source"], id_hints)
         and c.get("sample_distinct") and limits["dimension_min_distinct"] <= c["sample_distinct"] <= limits["dimension_max_distinct"]),
        key=lambda c: (c["type"] != "text", -c["sample_distinct"]),  # business categories first, richest first; flags stay in silver
    )[: limits["max_dimensions"]]
    dates = [c["name"] for c in live if c["type"] == "timestamp"]
    return {
        "fact": {"name": f"fact_{table['name']}", "from": table["name"], "measures": measures, "date": dates[0] if dates else None},
        "dimensions": [{"name": f"dim_{c['name']}", "column": c["name"], "attributes": [], "parents": [], "scd": 1,
                        "reason": f"{'code' if c['type'] == 'numeric' else 'category'} with {c['sample_distinct']} values in the QA sample"} for c in categories],
        "grain": f"one row per row of {table['name']} in silver (draft: confirm in chat)",
        "date_dimension": bool(dates),
    }


def propose_model(project: str, source: dict[str, Any], target_id: str, report: dict[str, Any], policy: dict[str, Any],
                  id_hints: list[str], tables: list[str] | None = None) -> dict[str, Any]:
    chosen = [t for t in report.get("tables", []) if t.get("row_count") and (not tables or t["table"] in tables)]
    chosen = chosen[: policy["limits"]["max_tables_per_run"]]
    models = [_table_model(t) for t in chosen]
    historical = {name.lower() for name in source.get("historical_tables", [])}
    for model in models:
        model["historical"] = model["source_table"].lower() in historical
        model["load_proposal"] = propose_load(model, policy, id_hints)  # decided in chat: refine --load TABLE=proposal
    star = _star(models, policy, id_hints)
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
