"""Loading and validating config/crews_policy.json (single source of the crews)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]


def crew_module(crew_id: str) -> Any:
    """The module with the Workspace, analyses and evidence of an active crew."""
    from scripts.synapse_lib.crews import ai, analytics, chatbot, data_engineering, ml  # noqa: PLC0415 - avoid import cycles

    modules = {"data_engineering": data_engineering, "analytics": analytics, "ml": ml, "ai": ai, "chatbot": chatbot}
    if crew_id not in modules:
        raise ValueError(f"crew {crew_id} has no implementation yet")
    return modules[crew_id]


def load_policy(root: Path | None = None) -> dict[str, Any]:
    return json.loads(((root or ROOT) / "config" / "crews_policy.json").read_text(encoding="utf-8-sig"))


def crew(policy: dict[str, Any], crew_id: str) -> dict[str, Any]:
    for item in policy["crews"]:
        if item["id"] == crew_id:
            if item.get("status") != "active":
                raise ValueError(f"crew {crew_id} is {item.get('status')}; order: {', '.join(policy['order'])}")
            return item
    raise ValueError(f"unknown crew {crew_id}; crews: {', '.join(c['id'] for c in policy['crews'])}")


def autonomy_of(policy: dict[str, Any], tool_id: str | None) -> str:
    return "analysis" if tool_id is None else str(policy["tools"][tool_id]["autonomy"])


def is_auto(policy: dict[str, Any], tool_id: str | None) -> bool:
    return tool_id is None or autonomy_of(policy, tool_id) in policy["autonomy"]["auto"]


def validate(policy: dict[str, Any], root: Path | None = None) -> list[str]:
    """Problems in the policy: unknown tools/roles/tiers, cycles, approvals marked as auto, free commands."""
    base = root or ROOT
    roles = {item["id"] for item in json.loads((base / "config" / "roles.json").read_text(encoding="utf-8-sig"))["roles"]}
    universes = json.loads((base / "config" / "universes.json").read_text(encoding="utf-8-sig"))
    modules = {item["id"] for item in universes["modules"]}
    autonomy = policy["autonomy"]
    known_autonomy = set(autonomy["auto"]) | set(autonomy["requires_approval"])
    problems = []
    if set(autonomy["auto"]) & set(autonomy["requires_approval"]):
        problems.append("an autonomy level is both auto and requires_approval")
    for tool_id, tool in policy["tools"].items():
        if tool["autonomy"] not in known_autonomy:
            problems.append(f"tool {tool_id}: unknown autonomy {tool['autonomy']}")
        if not tool["argv"] or tool["argv"][0] != "{python}" or not str(tool["argv"][1]).startswith("scripts/"):
            problems.append(f"tool {tool_id}: argv must run a Synapse script with {{python}}, never a free command")
        for name in [*tool.get("optional_args", {}), *tool.get("needs_one_of", [])]:
            if name not in policy["parameters"]:
                problems.append(f"tool {tool_id}: optional parameter {name} is not declared in parameters")
    if policy["order"] != [item["id"] for item in policy["crews"]]:
        problems.append("order must list the crews in the journey order")
    for item in policy["crews"]:
        if item["module"] not in modules:
            problems.append(f"crew {item['id']}: unknown module {item['module']}")
        if item.get("status") != "active":
            continue
        coordinator = item["coordinator"]
        if coordinator["owner_role"] not in roles:
            problems.append(f"{coordinator['id']}: unknown owner_role {coordinator['owner_role']}")
        ids = [s["id"] for s in item["specialists"]]
        if len(ids) != len(set(ids)):
            problems.append(f"crew {item['id']}: duplicated specialist ids")
        try:
            module = crew_module(item["id"])
        except ValueError as error:
            problems.append(str(error))
            continue
        seen: set[str] = set()
        for spec in item["specialists"]:
            step = spec["step"]
            if spec["owner_role"] not in roles:
                problems.append(f"{spec['id']}: unknown owner_role {spec['owner_role']}")
            if spec["tier"] not in policy["claude_code"]["models"]:
                problems.append(f"{spec['id']}: unknown tier {spec['tier']}")
            if spec["analysis"] not in module.ANALYSES or step["done"] not in module.EVIDENCE:
                problems.append(f"{spec['id']}: unknown analysis or evidence")
            for tool_id in spec["tools"] + ([step["tool"]] if step["tool"] else []):
                if tool_id not in policy["tools"]:
                    problems.append(f"{spec['id']}: unknown tool {tool_id}")
            if step["tool"] and step["tool"] not in spec["tools"]:
                problems.append(f"{spec['id']}: step tool {step['tool']} is not in its tool list")
            for dependency in step["requires"]:
                if dependency not in seen:
                    problems.append(f"{spec['id']}: requires {dependency}, which is not an earlier specialist (order or cycle)")
            seen.add(spec["id"])
    return problems
