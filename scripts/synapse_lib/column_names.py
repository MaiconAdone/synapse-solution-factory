"""Which columns are personal, and which are codes: shared by every kind of model.

A name is compared word by word (idade_cliente -> idade, cliente), so "idade" is never
found inside cidade, quantidade or unidade. A code (seller 7, category 12) is a name
written with digits, not a quantity: it never enters a model as a number.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any


def words(name: str) -> list[str]:
    text = "".join(c for c in unicodedata.normalize("NFKD", str(name)) if not unicodedata.combining(c))
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text)  # IdadeCliente
    return [w for w in re.split(r"[^a-z0-9]+", text.lower()) if w]


def is_sensitive(name: str, patterns: list[str]) -> bool:
    """`=word` is a whole word, `^word` starts a word, anything else may be anywhere in the name."""
    found = words(name)
    for pattern in patterns:
        if pattern[0] == "=" and pattern[1:] in found:
            return True
        if pattern[0] == "^" and any(w.startswith(pattern[1:]) for w in found):
            return True
        if pattern[0] not in "=^" and any(pattern in w for w in found):
            return True
    return False


def code_columns(header: list[str], manifest: dict[str, Any], code_words: list[str]) -> set[str]:
    """Codes by name, plus the dimension keys the warehouse declared in the lineage of the dataset."""
    declared = set((manifest.get("source") or {}).get("dimension_columns") or [])
    return {c for c in header if c in declared or set(words(c)) & set(code_words)}


def behavior(manifest: dict[str, Any]) -> dict[str, Any]:
    """{entity, id_column, features} when each row of the dataset summarizes one customer; {} otherwise."""
    return (manifest.get("source") or {}).get("behavior") or {}


def series(manifest: dict[str, Any]) -> dict[str, Any]:
    """{time_column, target, frequency} when each row of the dataset is one month or week; {} otherwise."""
    return (manifest.get("source") or {}).get("series") or {}
