"""Journey of a generated project: which stages apply (by module) and which are done.

A stage is done when its evidence exists in the project (files the factory
CLIs already write); stages of modules the client did not take are skipped.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from scripts.synapse_lib import universes as registry

PROJECT_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def projects_root(policy: dict[str, Any]) -> Path:
    raw = os.getenv(policy.get("projects_root_env", "SYNAPSE_PROJECTS_ROOT")) or policy["projects_root_default"]
    return Path(os.path.expanduser(raw)).resolve()


def project_path(root: Path, name: str) -> Path:
    """Project folder inside ``root``; ValueError for names that escape it."""
    if not PROJECT_NAME.match(name or ""):
        raise ValueError("invalid project name")
    path = (root / name).resolve()
    if path.parent != root.resolve():
        raise ValueError("invalid project name")
    return path


def list_projects(root: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if not root.exists():
        return found
    for path in sorted(root.iterdir()):
        profile_path = path / "config" / "project_universe.json"
        if path.is_dir() and PROJECT_NAME.match(path.name) and profile_path.exists():
            profile = registry.project_profile(path)
            found.append(
                {
                    "name": path.name,
                    "universe": profile.get("universe"),
                    "label": profile.get("universe_label") or profile.get("universe"),
                    "modules": profile.get("modules", []),
                }
            )
    return found


def _evidence(project: Path, item: dict[str, Any]) -> bool:
    if "glob" in item:
        # Placeholders such as .gitkeep are not evidence of work done.
        return any(not path.name.startswith(".") for path in project.glob(item["glob"]))
    if "jsonl_last" in item:
        path = project / item["jsonl_last"]
        if not path.exists():
            return False
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return bool(lines) and json.loads(lines[-1]).get(item["field"]) == item["equals"]
    path = project / item["path"]
    if not path.exists():
        return False
    if "field" not in item:
        return True
    try:
        return json.loads(path.read_text(encoding="utf-8-sig")).get(item["field"]) == item["equals"]
    except (ValueError, AttributeError):
        return False


def journey(project: Path, policy: dict[str, Any]) -> dict[str, Any]:
    profile = registry.project_profile(project)
    modules = set(profile.get("modules", []))
    stages = []
    for stage in policy["journey"]:
        applies = "module" not in stage or stage["module"] in modules
        done = applies and all(_evidence(project, item) for item in stage["evidence"])
        stages.append(
            {
                "id": stage["id"],
                "label": stage["label"],
                "module": stage.get("module"),
                "status": "done" if done else ("pending" if applies else "not_contracted"),
                "actions": [
                    {"id": action, "label": policy["actions"][action]["label"], "permission": policy["actions"][action]["permission"],
                     "params": sorted(set(re.findall(r"\{(source|target)\}", " ".join(policy["actions"][action]["argv"]))))}
                    for action in stage["actions"]
                ] if applies else [],
            }
        )
    pending = [stage["id"] for stage in stages if stage["status"] == "pending"]
    return {
        "project": project.name,
        "universe": profile.get("universe"),
        "label": profile.get("universe_label") or profile.get("universe"),
        "modules": profile.get("modules", []),
        "stages": stages,
        "next_stage": pending[0] if pending else None,
        "progress": round(sum(stage["status"] == "done" for stage in stages) / (sum(stage["status"] != "not_contracted" for stage in stages) or 1), 2),
    }


def summary_text(state: dict[str, Any]) -> str:
    """Short plain-text journey summary used as LLM context (no data, no secrets)."""
    lines = [f"Projeto {state['project']} ({state['label']}); modulos: {', '.join(state['modules'])}."]
    for stage in state["stages"]:
        lines.append(f"- {stage['label']}: {stage['status']}")
    lines.append(f"Proxima etapa: {state['next_stage'] or 'nenhuma'}.")
    return "\n".join(lines)
