"""Readiness of the solution's runtime agents (config/solution_agents.json).

One evidence file joins what the book-based contracts require before agents act:
blueprint contract (agent_blueprint_contract.json), harness readiness
(harness_engineering_policy.json), repeated-trial evals gated by pass^k
(evals/quality_gates.yaml#agent_harness) and the tool inventory of
config/tool_registry.json. The approval of the tool inventory is a person's,
tied to the hash of the agents and the registry.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.eval_service import EvalService
from scripts.synapse_lib.harness_service import HarnessAuditor
from scripts.synapse_lib.solution_agents import validate_solution_agents

EVIDENCE = "artifacts/agents/readiness.json"
APPROVAL = "agents/approval.json"


class AgentReadinessError(ValueError):
    pass


def _read(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


class AgentReadiness:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.agents_path = self.root / "config" / "solution_agents.json"
        self.registry_path = self.root / "config" / "tool_registry.json"
        self.evidence_path = self.root / EVIDENCE
        self.approval_path = self.root / APPROVAL

    def agents(self) -> dict[str, Any]:
        document = _read(self.agents_path)
        if document is None:
            raise AgentReadinessError("missing config/solution_agents.json: run scripts/scaffold_solution_agents.py")
        return document

    def definitions_hash(self) -> str:
        blob = b"".join(path.read_bytes().replace(b"\r\n", b"\n") for path in (self.agents_path, self.registry_path) if path.exists())
        return hashlib.sha256(blob).hexdigest()[:16]

    def inventory(self) -> list[dict[str, Any]]:
        registry = {tool["name"]: tool for tool in (_read(self.registry_path) or {}).get("tools", [])}
        used: dict[str, list[str]] = {}
        for agent in self.agents().get("agents", []):
            for tool in agent.get("tools", []):
                used.setdefault(tool, []).append(agent.get("agent_id", "?"))
        return [{"tool": name, "agents": agents, "status": registry.get(name, {}).get("status", "missing"),
                 "side_effect": registry.get(name, {}).get("side_effect"), "approval_required": registry.get(name, {}).get("approval_required")}
                for name, agents in sorted(used.items())]

    def check(self) -> dict[str, Any]:
        document = self.agents()
        problems = validate_solution_agents(document, self.root)
        harness = HarnessAuditor(root=self.root).audit()
        evaluation = EvalService(self.root).run_agent_eval()
        inventory = self.inventory()
        reasons = [f"blueprint: {p}" for p in problems]
        reasons += [f"harness: {c['id']} missing {', '.join(c['missing'])}" for c in harness["components"] if c["status"] != "ready"]
        gate = float(evaluation["quality_gates"].get("pass_hat_k_min", 0.8))
        if evaluation["metrics"]["pass_hat_k"] < gate:
            reasons.append(f"pass^k {evaluation['metrics']['pass_hat_k']} < {gate}")
        reasons += [f"tool {t['tool']} is not in config/tool_registry.json" for t in inventory if t["status"] == "missing"]
        record = {
            "schema": "synapse-agent-readiness.v1",
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "definitions_hash": self.definitions_hash(),
            "architecture": document.get("architecture"),
            "agents": [{"agent_id": a.get("agent_id"), "owner_role": a.get("owner_role"), "risk_level": a.get("risk_level"),
                        "authority_level": a.get("authority_level"), "tools": a.get("tools", [])} for a in document.get("agents", [])],
            "blueprint_problems": problems,
            "harness": {"universe": harness["universe"], "ready": harness["harness_ready"], "score": harness["score"]},
            "agent_eval": {"runner": evaluation.get("runner"), "metrics": evaluation["metrics"], "gate_pass_hat_k_min": gate},
            "tool_inventory": inventory,
            "example_tools": [t["tool"] for t in inventory if t["status"] == "example"],
            "passed": not reasons,
            "reasons": reasons,
        }
        _write(self.evidence_path, record)
        return record

    def readiness(self) -> dict[str, Any] | None:
        record = _read(self.evidence_path)
        return record if record and self.agents_path.exists() and record.get("definitions_hash") == self.definitions_hash() else None

    def approval(self) -> dict[str, Any] | None:
        record = _read(self.approval_path)
        return record if record and self.agents_path.exists() and record.get("definitions_hash") == self.definitions_hash() else None

    def confirm(self, approver: str) -> dict[str, Any]:
        approver = (approver or "").strip()
        if not approver:
            raise AgentReadinessError("confirm needs --approver (who answers for the tools and permissions)")
        readiness = self.readiness()
        if readiness is None:
            raise AgentReadinessError("no readiness check for the current agents and tool registry: run check first")
        if not readiness["passed"]:
            raise AgentReadinessError("the readiness check must pass before the approval: " + "; ".join(readiness["reasons"]))
        record = {"confirmed_by": approver, "confirmed_at": datetime.now(timezone.utc).isoformat(),
                  "definitions_hash": readiness["definitions_hash"], "tool_inventory": readiness["tool_inventory"],
                  "example_tools_acknowledged": readiness["example_tools"],
                  "note": "example tools stay out of production until replaced by real, confirmed tools"}
        _write(self.approval_path, record)
        return record
