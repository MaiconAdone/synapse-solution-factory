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


# --- solution modules (Fase 9a) -------------------------------------------------------
CUSTOM = "custom"


def modules(root: Path | None = None) -> list[dict[str, Any]]:
    """Module catalog, in journey order (data engineering -> analytics -> ML -> IA -> chatbot)."""
    return sorted(load_registry(root).get("modules", []), key=lambda item: item["order"])


def module_ids(root: Path | None = None) -> list[str]:
    return [item["id"] for item in modules(root)]


def parse_modules(value: str | list[str] | None, root: Path | None = None) -> list[str]:
    """Module ids from 'a,b' or a list, aliases by label, in journey order; ValueError on unknown."""
    raw = value.split(",") if isinstance(value, str) else list(value or [])
    known = {normalize_alias(item["id"]): item["id"] for item in modules(root)}
    known.update({normalize_alias(item["label"]): item["id"] for item in modules(root)})
    chosen = set()
    for token in raw:
        if not token.strip():
            continue
        key = normalize_alias(token)
        if key not in known:
            raise ValueError(f"unknown module: {token.strip()} (use {', '.join(module_ids(root))})")
        chosen.add(known[key])
    if not chosen:
        raise ValueError("choose at least one module")
    return [item for item in module_ids(root) if item in chosen]


def universe_modules(universe_id: str, root: Path | None = None) -> list[str]:
    return list(get(universe_id, root).get("modules", []))


def preset_for(selected: list[str], root: Path | None = None) -> str:
    """The preset universe whose modules are exactly ``selected``; ``custom`` otherwise."""
    wanted = set(selected)
    for item in universes(root):
        if set(item.get("modules", [])) == wanted:
            return item["id"]
    return CUSTOM


def compose(selected: str | list[str] | None, root: Path | None = None) -> dict[str, Any]:
    """Universe profile for a set of modules: capabilities, evals and the presets it spans."""
    chosen = parse_modules(selected, root)
    registry = load_registry(root)
    catalog = {item["id"]: item for item in modules(root)}
    capabilities = {key: False for key in registry["capabilities"]}
    for key in registry.get("base", {}).get("capabilities", []):
        capabilities[key] = True
    evals = list(registry.get("base", {}).get("evals", []))
    smoke: list[str] = []
    for module_id in chosen:
        for key in catalog[module_id]["capabilities"]:
            capabilities[key] = True
        evals += catalog[module_id]["evals"]
        smoke += catalog[module_id]["smoke"]
    if len(chosen) > 1:
        # The data engineering smoke runs only when it is the sole module, as in the original presets.
        drop = set(catalog["data_engineering"]["smoke"]) if "data_engineering" in catalog else set()
        kept = [mode for module_id in chosen if module_id != "data_engineering" for mode in catalog[module_id]["smoke"]]
        smoke = [mode for mode in smoke if mode not in drop or mode in kept]
    universe_id = preset_for(chosen, root)
    # Presets this composition covers: every preset whose modules (data engineering
    # aside, since every original preset carries it) were chosen.
    spans = []
    for item in universes(root):
        core = set(item.get("modules", [])) - {"data_engineering"}
        if item["id"] != universe_id and item.get("modules") and core <= set(chosen) and (core or "data_engineering" in chosen):
            spans.append(item["id"])
    return {
        "universe": universe_id,
        "modules": chosen,
        "capabilities": capabilities,
        "evals": list(dict.fromkeys(evals)),
        "smoke": list(dict.fromkeys(smoke)),
        "spans": spans,
        "labels": [catalog[module_id]["label"] for module_id in chosen],
    }


def project_profile(root: Path) -> dict[str, Any]:
    """config/project_universe.json of a generated project (modules filled for presets)."""
    path = Path(root) / "config" / "project_universe.json"
    profile = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    universe_id = profile.get("universe") or default_universe(root)
    if not profile.get("modules"):
        # Projects generated before the module catalog (Fase 9a) fall back to the Synapse registry.
        for registry_root in (root, None):
            try:
                modules = universe_modules(universe_id, registry_root)
            except KeyError:
                continue
            if modules:
                profile["modules"] = modules
                break
    profile["universe"] = universe_id
    return profile
