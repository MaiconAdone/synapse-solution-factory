"""Universe registry (config/universes.json): the single source of universe ids,
aliases and capabilities for the analyzer, harness, CI/CD, solution agents and
project factory. Standard library only.
"""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

REGISTRY = Path("config") / "universes.json"


def normalize_alias(value: str) -> str:
    """Lowercase, strip accents, collapse every non-alphanumeric run into one space."""
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", plain.lower()).strip()


@lru_cache(maxsize=8)
def _load(root: str) -> dict[str, Any]:
    path = Path(root) / REGISTRY
    if not path.exists():
        path = Path(__file__).resolve().parents[2] / REGISTRY
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_registry(root: Path | None = None) -> dict[str, Any]:
    return _load(str((root or Path(__file__).resolve().parents[2]).resolve()))


def universes(root: Path | None = None) -> list[dict[str, Any]]:
    return list(load_registry(root)["universes"])


def universe_ids(root: Path | None = None) -> set[str]:
    return {item["id"] for item in universes(root)}


def ids_with(capability: str, root: Path | None = None) -> set[str]:
    return {item["id"] for item in universes(root) if item["capabilities"].get(capability)}


def default_universe(root: Path | None = None) -> str:
    return load_registry(root)["default_universe"]


def resolve(value: str, root: Path | None = None) -> str | None:
    """Universe id for an id or alias (accent/punctuation insensitive); None when unknown."""
    wanted = normalize_alias(value or "")
    for item in universes(root):
        if wanted == item["id"] or wanted in {normalize_alias(alias) for alias in item["aliases"]}:
            return item["id"]
    return None


def get(universe_id: str, root: Path | None = None) -> dict[str, Any]:
    for item in universes(root):
        if item["id"] == universe_id:
            return item
    raise KeyError(f"unknown universe {universe_id}")
