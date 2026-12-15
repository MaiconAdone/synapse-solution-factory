"""Wire a universe built from solution modules into every policy that lists universes.

Universes are presets of modules (config/universes.json). A preset or a custom
composition must appear wherever the analyzer, harness, CI/CD and QA look a
universe up, so this module derives its entries from the modules it spans:

- universe lists (``applies_to``): added when the list is universal (every
  original universe) or names one of the presets the composition spans;
- ``evals_by_universe`` and the smoke evals: computed from the module catalog;
- dicts of lists keyed by universe (roles, architecture rules): union of the
  spanned presets, plus the roles every universe shares.

Files keep their formatting: pretty JSON is rewritten as is, and files with
compact inline lists are patched line by line. Standard library only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from scripts.synapse_lib import universes as registry

ORIGINAL = ("ml", "ia", "hybrid", "chatbolt", "analytics")
LIST_PATHS: dict[str, list[tuple[str, ...]]] = {
    "config/ai_framework_selection.json": [("selection_policy", "applies_to_universes")],
    "config/ai_ml_enterprise_spec.json": [("ai_framework_selection", "enabled_for_universes")],
    "config/book_registry.json": [("books", "*", "universes")],
    "config/cicd_policy.json": [("applies_to_universes",), ("drift", "applies_to_universes")],
    "config/fine_tuning_policy.json": [("applies_to_universes",)],
    "config/harness_engineering_policy.json": [("applies_to_universes",), ("components", "*", "applies_to")],
    "config/knowledge_graph_policy.json": [("applies_to_universes",)],
    "config/ml_foundations_policy.json": [("applies_to_universes",)],
    "config/rag_scalability_policy.json": [("applies_to_universes",)],
}
EVAL_PATHS = {("evals_by_universe",): "evals", ("smoke", "evals_by_universe"): "smoke"}
UNION_PATHS: dict[str, tuple[str, ...]] = {
    "config/roles.json": ("by_universe",),
    "config/llm_solution_factory_policy.json": ("architecture_rules",),
}
_INLINE = re.compile(r'^(\s*"(?P<key>[^"]+)":\s*)(?P<value>\[.*\])(?P<comma>,?)\s*$')
_OPEN_LIST = re.compile(r'^(?P<indent>\s*)"(?P<key>[^"]+)":\s*\[\s*$')


def _targets(node: Any, path: tuple[str, ...]) -> list[Any]:
    if not path:
        return [node]
    head, rest = path[0], path[1:]
    if head == "*":
        return [found for item in (node or []) for found in _targets(item, rest)]
    if isinstance(node, dict) and head in node:
        return _targets(node[head], rest)
    return []


def _parent(node: Any, path: tuple[str, ...]) -> list[tuple[dict[str, Any], str]]:
    holders = _targets(node, path[:-1])
    return [(holder, path[-1]) for holder in holders if isinstance(holder, dict) and path[-1] in holder]


def _belongs(values: list[str], spans: list[str]) -> bool:
    return set(ORIGINAL) <= set(values) or bool(set(values) & set(spans))


def plan_data(rel: str, data: Any, universe_id: str, profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Changes that wire ``universe_id`` into the already loaded policy ``rel``."""
    spans = list(profile["spans"])
    items: list[dict[str, Any]] = []
    for json_path in LIST_PATHS.get(rel, []):
        for holder, key in _parent(data, json_path):
            values = holder[key]
            if universe_id not in values and _belongs(values, spans):
                items.append({"kind": "list", "key": key, "old": list(values), "new": [*values, universe_id]})
    if rel == "config/cicd_policy.json":
        for json_path, field in EVAL_PATHS.items():
            for holder in _targets(data, json_path):
                if universe_id not in holder:
                    items.append({"kind": "dict", "holder": dict(holder), "key": universe_id, "value": profile[field]})
    if rel in UNION_PATHS:
        for holder in _targets(data, UNION_PATHS[rel]):
            if universe_id in holder:
                continue
            shared = [item for item in holder.get(ORIGINAL[0], []) if all(item in holder.get(other, []) for other in holder)] if rel.endswith("roles.json") else []
            merged = list(dict.fromkeys([*shared, *(item for span in spans for item in holder.get(span, []))]))
            if merged:
                items.append({"kind": "dict", "holder": dict(holder), "key": universe_id, "value": merged})
    return items


def wired(rel: str, data: Any, universe_id: str, profile: dict[str, Any]) -> Any:
    """In-memory copy of a loaded policy with ``universe_id`` wired in (files untouched)."""
    copy = json.loads(json.dumps(data))
    _apply_data(copy, rel, plan_data(rel, copy, universe_id, profile))
    return copy


def plan(root: Path, universe_id: str, profile: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Changes per file to wire ``universe_id`` (profile from ``universes.compose``)."""
    changes: dict[str, list[dict[str, Any]]] = {}
    for rel in dict.fromkeys([*LIST_PATHS, "config/cicd_policy.json", *UNION_PATHS]):
        path = root / rel
        if path.exists():
            items = plan_data(rel, json.loads(path.read_text(encoding="utf-8-sig")), universe_id, profile)
            if items:
                changes[rel] = items
    return changes


def _pretty(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _apply_data(data: Any, rel: str, items: list[dict[str, Any]]) -> None:
    for item in items:
        if item["kind"] == "list":
            for json_path in LIST_PATHS[rel]:
                for holder, key in _parent(data, json_path):
                    if key == item["key"] and holder[key] == item["old"]:
                        holder[key] = list(item["new"])
        else:
            json_paths = [UNION_PATHS[rel]] if rel in UNION_PATHS else list(EVAL_PATHS)
            for json_path in json_paths:
                for holder in _targets(data, json_path):
                    if holder == item["holder"]:
                        holder[item["key"]] = item["value"]


def _patch_multiline_lists(lines: list[str], item: dict[str, Any]) -> None:
    """Rewrite a list written one value per line ("key": [ ... ]) keeping its indentation."""
    index = 0
    while index < len(lines):
        opened = _OPEN_LIST.match(lines[index])
        if not opened or opened["key"] != item["key"]:
            index += 1
            continue
        end = next((i for i in range(index + 1, len(lines)) if lines[i].strip() in {"]", "],"}), None)
        if end is None:
            return
        try:
            values = json.loads("[" + "".join(lines[index + 1:end]) + "]")
        except ValueError:
            index = end + 1
            continue
        if values == item["old"]:
            inner = lines[index + 1][: len(lines[index + 1]) - len(lines[index + 1].lstrip())] if end > index + 1 else opened["indent"] + "  "
            body = [f"{inner}{json.dumps(value, ensure_ascii=False)}," for value in item["new"]]
            if body:
                body[-1] = body[-1][:-1]
            lines[index + 1:end] = body
            end = index + 1 + len(body)
        index = end + 1


def _patch_text(text: str, items: list[dict[str, Any]]) -> str:
    lines = text.split("\n")
    for item in items:
        if item["kind"] == "list":
            for index, line in enumerate(lines):
                match = _INLINE.match(line)
                if match and match["key"] == item["key"] and json.loads(match["value"]) == item["old"]:
                    lines[index] = f"{match.group(1)}{json.dumps(item['new'], ensure_ascii=False)}{match['comma']}"
            _patch_multiline_lists(lines, item)
            continue
        last_key, last_value = list(item["holder"].items())[-1]
        expected = f'"{last_key}": {json.dumps(last_value, ensure_ascii=False)}'
        for index, line in enumerate(lines):
            if line.strip() == expected:
                indent = line[: len(line) - len(line.lstrip())]
                lines[index] = line + ","
                lines.insert(index + 1, f'{indent}"{item["key"]}": {json.dumps(item["value"], ensure_ascii=False)}')
                break
        else:
            raise ValueError(f"could not place {item['key']} after {expected[:60]}")
    return "\n".join(lines)


def apply(root: Path, universe_id: str, profile: dict[str, Any]) -> dict[str, int]:
    """Write the wiring planned for ``universe_id``; returns changes per file."""
    written: dict[str, int] = {}
    for rel, items in plan(root, universe_id, profile).items():
        path = root / rel
        raw = path.read_bytes().decode("utf-8-sig")
        crlf = "\r\n" in raw
        text = raw.replace("\r\n", "\n")
        data = json.loads(text)
        if _pretty(data) == text:
            _apply_data(data, rel, items)
            new_text = _pretty(data)
        else:
            new_text = _patch_text(text, items)
            expected = json.loads(text)
            _apply_data(expected, rel, items)
            if json.loads(new_text) != expected:
                raise ValueError(f"textual wiring of {rel} diverged from the planned data")
        path.write_text(new_text.replace("\n", "\r\n") if crlf else new_text, encoding="utf-8", newline="")
        written[rel] = len(items)
    return written


def wire_custom(root: Path, modules: list[str]) -> dict[str, Any]:
    """Register the ``custom`` universe of a generated project and wire it everywhere."""
    profile = registry.compose(modules, root)
    path = root / "config" / "universes.json"
    raw = path.read_bytes().decode("utf-8-sig")
    data = json.loads(raw.replace("\r\n", "\n"))
    data["universes"] = [item for item in data["universes"] if item["id"] != registry.CUSTOM]
    data["universes"].append(
        {
            "id": registry.CUSTOM,
            "label": "Composto: " + " + ".join(profile["labels"]),
            "project_type": "enterprise-custom-solution-system",
            "solution_focus": "custom",
            "aliases": ["custom", "composto"],
            "capabilities": profile["capabilities"],
            "modules": profile["modules"],
            "description": "Projeto composto pelos modulos escolhidos pelo cliente: " + ", ".join(profile["labels"]) + ".",
        }
    )
    text = _pretty(data)
    path.write_text(text.replace("\n", "\r\n") if "\r\n" in raw else text, encoding="utf-8", newline="")
    registry._load.cache_clear()
    return {"profile": profile, "written": apply(root, registry.CUSTOM, profile)}
