"""Chained invalidation: a newer profile of the source sends the advice and the data model back to review.

The advice and the model keep the structure (tables, columns, types) they were based on. Every newer quality
report is compared with it, by names and types only, never values:

- ``breaking``: a table or column the model uses is gone. Build, publish and stream stop; the model is designed again.
- ``review``: a column is new or changed type in a table of the model. The confirmation expires: a person looks at the
  change and confirms again; promotion waits for it, the dev build only warns.

Tables outside the model never invalidate it. Without a catalog to compare (no report) nothing is invalidated.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

Structure = dict[str, dict[str, str]]  # table -> column -> type family

FAMILIES = (
    ("numeric", r"^(tiny|small|medium|big|huge|u)?int|^(big|small)?serial|^(number|numeric|decimal|dec|float|double|real|binary_float|binary_double|(small)?money)"),
    ("date", r"^(date|time|year|interval|smalldatetime)"),
    ("text", r"^(n?(var)?char|character|n?text|(tiny|medium|long)text|n?clob|string|enum|uuid|uniqueidentifier)|^varchar2|^nvarchar2"),
)


class StructureChanged(ValueError):
    """The source no longer has something the model uses."""


def type_family(declared: str) -> str:
    """int -> bigint or a longer varchar is the same family; varchar -> numeric is a change."""
    name = re.sub(r"\(.*", "", declared.strip().lower()).strip()
    return next((family for family, pattern in FAMILIES if re.search(pattern, name)), name)


def structure_of(report: dict[str, Any] | None, tables: list[str] | None = None) -> Structure:
    catalog = (report or {}).get("catalog") or {}
    files = (report or {}).get("engine") == "files"  # types of a file are guessed from its content, month by month
    return {
        str(t["table"]): {str(c["column"]): "" if files else type_family(str(c.get("type", ""))) for c in t.get("columns", [])}
        for t in catalog.get("tables", []) if isinstance(t.get("columns"), list) and (tables is None or t["table"] in tables)
    }


def compare(before: Structure, after: Structure) -> dict[str, list[str]]:
    breaking, review = [], []
    for table, columns in before.items():
        if table not in after:
            breaking.append(f"a tabela {table} nao existe mais na fonte")
            continue
        now = after[table]
        breaking += [f"a coluna {table}.{c} nao existe mais na fonte" for c in columns if c not in now]
        review += [f"a coluna {table}.{c} mudou de tipo ({columns[c]} -> {now[c]})" for c in columns if c in now and now[c] != columns[c]]
        review += [f"coluna nova: {table}.{c}" for c in now if c not in columns]
    return {"breaking": breaking, "review": review}


def latest_report(reports_dir: Path, source: str) -> dict[str, Any] | None:
    found = sorted((reports_dir / source).glob("*/quality_report.json"))
    return _read(found[-1]) if found else None


def _read(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _model_tables(model: dict[str, Any]) -> list[str]:
    return [t["source_table"] for t in model.get("tables", []) if t.get("source_table")]


def _baseline(reports_dir: Path, model: dict[str, Any]) -> Structure:
    """What the model was based on; models from before this check use the report that originated them, when it is still there."""
    if model.get("source_structure"):
        return dict(model["source_structure"])
    origin = model.get("data_quality_report_generated_at")
    for path in sorted((reports_dir / str(model.get("source"))).glob("*/quality_report.json")) if origin else []:
        report = _read(path)
        if report and report.get("generated_at") == origin:
            return structure_of(report, _model_tables(model))
    return {}


def review_model(reports_dir: Path, model: dict[str, Any] | None) -> dict[str, list[str]]:
    """Changes of the source since the model was designed or last confirmed."""
    after = structure_of(latest_report(reports_dir, str(model.get("source")))) if model else {}
    if not model or not after:
        return {"breaking": [], "review": []}
    return compare(_baseline(reports_dir, model), after)


def advice_changes(report: dict[str, Any] | None, advice: dict[str, Any] | None) -> list[str]:
    """Changes since the advice was written; a new table counts, because it may change the recommendation."""
    before, after = (advice or {}).get("source_structure") or {}, structure_of(report)
    if not before or not after:
        return []
    changes = compare(before, after)
    return [*changes["breaking"], *changes["review"], *(f"tabela nova: {t}" for t in after if t not in before)]


def redesign_command(model: dict[str, Any]) -> str:
    return (f"python scripts/synapse_de.py design --project {model.get('project')} --source {model.get('source')} "
            f"--target {model.get('target')} --force")


def require_usable(reports_dir: Path, model: dict[str, Any], confirmation: bool = False) -> list[str]:
    """Raises when the model cannot be used as it is; returns the changes a person still has to look at."""
    changes = review_model(reports_dir, model)
    if changes["breaking"]:
        raise StructureChanged(f"a estrutura da fonte mudou e o modelo usa o que nao existe mais: {'; '.join(changes['breaking'][:10])}. "
                               f"Desenhe de novo (a versao atual e guardada): {redesign_command(model)}")
    if confirmation and changes["review"]:
        raise StructureChanged(f"a estrutura da fonte mudou depois da confirmacao: {'; '.join(changes['review'][:10])}. Revise e confirme de novo: "
                               f"python scripts/synapse_de.py confirm --project {model.get('project')} --approver \"<seu nome>\"")
    return changes["review"]


def accept(reports_dir: Path, model: dict[str, Any]) -> list[str]:
    """On confirmation the person accepts the current structure; returns the changes that were accepted."""
    accepted = require_usable(reports_dir, model)
    current = structure_of(latest_report(reports_dir, str(model.get("source"))), _model_tables(model))
    if current:
        model["source_structure"] = current
    return accepted
