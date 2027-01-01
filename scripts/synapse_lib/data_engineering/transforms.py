"""Silver transforms (pure functions). A failing transform sends the row to quarantine with a reason."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from scripts.synapse_lib.data_quality.profiler import _parse_date, is_no_date


class TransformFailed(ValueError):
    def __init__(self, rule: str, column: str) -> None:
        super().__init__(f"{rule} failed on {column}")
        self.rule, self.column = rule, column


def row_hash(values: list[Any]) -> str:
    return hashlib.sha256(json.dumps(values, default=str, ensure_ascii=False).encode("utf-8")).hexdigest()


def _number(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value))
    text = str(value).strip()
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", text):  # 1.234,56 (pt-BR)
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", ".")
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _naive_utc(value: datetime) -> datetime:
    """One representation for every source: UTC without tzinfo (a typed date and the same date as text are equal)."""
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def apply(column: dict[str, Any], value: Any) -> Any:
    names = [t["name"] for t in column.get("transforms", [])]
    if value is None:
        return None
    if isinstance(value, str):
        if "trim" in names or "normalize_category" in names:
            value = " ".join(value.split())
        if "normalize_category" in names:
            value = value.upper()
        if value == "":
            return None
    kind = column["type"]
    if kind == "numeric":
        number = _number(value)
        if number is None or not number.is_finite():
            raise TransformFailed("cast_numeric", column["name"])
        return number
    if kind == "timestamp":
        if isinstance(value, datetime):
            return _naive_utc(value)
        if isinstance(value, date):
            return datetime(value.year, value.month, value.day)
        if is_no_date(value):
            return None
        parsed = _parse_date(value)
        if parsed is None:
            raise TransformFailed("parse_date", column["name"])
        return _naive_utc(parsed)
    return value if isinstance(value, str) else str(value)


def silver_row(columns: list[dict[str, Any]], values: dict[str, Any], prune: bool) -> list[Any]:
    """Transformed values for the silver columns (pruned ones removed only when the model is confirmed)."""
    return [apply(column, values.get(column["source"])) for column in columns if not (prune and column.get("prune"))]
