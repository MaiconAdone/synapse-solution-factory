"""Signals the data quality profile gives about which solution the data supports.

Reads only column statistics from quality_report.json (no row values): readiness,
volume, dated history, label candidates and free-text columns.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any


class RecommendationError(ValueError):
    pass


def load_policy(root: Path) -> dict[str, Any]:
    path = root / "config" / "solution_recommendation_policy.json"
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / "config" / "solution_recommendation_policy.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8-sig"))
    return data


def normalize(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", plain)


def latest_report(root: Path, source: str, reports_dir: str = "artifacts/data_quality") -> Path:
    folder = root / reports_dir / source
    runs = sorted(path for path in folder.glob("*/quality_report.json")) if folder.exists() else []
    if not runs:
        raise RecommendationError(f"no data quality report for {source}; run: python scripts/synapse_data.py quality --source {source}")
    return runs[-1]


def _has_hint(name: str, hints: list[str]) -> bool:
    lowered = normalize(name)
    return any(hint in lowered for hint in hints)


def table_signals(table: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    limits = policy["thresholds"]
    columns = {name: stats for name, stats in table.get("columns", {}).items() if not name.startswith("__")}
    rows = int(table.get("row_count") or 0)
    degrading = set(limits["degrading_severities"])
    blocking = set(limits["blocking_severities"])
    issues = table.get("issues", [])
    bad_columns = {issue["column"] for issue in issues if issue.get("column") and issue["severity"] in degrading and issue.get("code") != "sensitive_column"}
    usable = [name for name, stats in columns.items() if not stats.get("sensitive")]
    readiness = 1 - len(bad_columns & set(usable)) / len(usable) if usable else 0.0
    blockers = [{"code": i["code"], "column": i.get("column"), "detail": i["detail"]} for i in issues if i["severity"] in blocking]

    measures, categories, labels, texts, dates = [], [], [], [], []
    spans: list[int] = []
    for name, stats in columns.items():
        if stats.get("sensitive"):
            continue
        kind = stats.get("parsed_as") or stats.get("kind")
        distinct = stats.get("sample_distinct")
        identifier = _has_hint(name, policy["id_name_hints"]) and not _has_hint(name, policy["label_name_hints"])
        if kind == "date":
            dates.append(name)
            if stats.get("date_min") and stats.get("date_max"):
                spans.append((date.fromisoformat(stats["date_max"]) - date.fromisoformat(stats["date_min"])).days)
            continue
        if kind == "numeric" and not identifier and (distinct is None or distinct > limits["label_max_classes"]):
            measures.append(name)
        if kind == "text" and (stats.get("avg_length") or 0) >= limits["free_text_min_avg_length"]:
            texts.append({"column": name, "avg_length": stats["avg_length"]})
            continue
        if identifier or distinct is None or distinct < 2:
            continue
        if distinct <= limits["label_max_classes"]:
            categories.append(name)
            top = stats.get("top_share") or 0
            if top <= limits["label_max_top_share"]:
                classes = int(distinct)
                minority_rows = rows * (1 - top) / max(1, classes - 1)
                labels.append({
                    "column": name, "classes": classes, "top_share": top,
                    "named_like_target": _has_hint(name, policy["label_name_hints"]),
                    "enough_rows_per_class": minority_rows >= limits["min_rows_per_class"],
                })
    labels.sort(key=lambda item: (not item["named_like_target"], not item["enough_rows_per_class"], item["classes"]))
    history = max(spans) if spans else 0
    open_columns = [name for name, stats in columns.items() if not stats.get("sensitive") and name not in dates]
    basket = {role: [c for c in open_columns if _has_hint(c, hints)] for role, hints in policy.get("basket_column_hints", {}).items()}
    return {
        "table": table["table"], "rows": rows, "columns": len(columns), "readiness": round(readiness, 3), "blockers": blockers,
        "measures": measures, "categories": categories, "label_candidates": labels[:5], "free_text": texts, "date_columns": dates,
        "history_days": history, "basket_columns": basket, "sensitive_columns": sum(1 for stats in columns.values() if stats.get("sensitive")),
    }


def report_signals(report: dict[str, Any], policy: dict[str, Any]) -> list[dict[str, Any]]:
    return [table_signals(table, policy) for table in report.get("tables", [])]
