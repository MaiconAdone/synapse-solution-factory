"""Runtime agents readiness: blueprint contract, harness, pass^k and the tool inventory approval."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from scripts.synapse_lib.agent_readiness import AgentReadiness, AgentReadinessError

ROOT = Path(__file__).resolve().parents[1]
HARNESS_FILES = ("AGENTS.md", "CLAUDE.md", "ruff.toml")
HARNESS_DIRS = ("config", "evals", "guardrails", "llm_ops", "ml_systems", "templates/mcp", "scripts", "prompts")
LOCAL = ("data_sources.json", "data_targets.json", "data_models", "__pycache__")


def agents_project(tmp_path: Path) -> Path:
    """A project folder with the evidence the harness audit requires."""
    work = tmp_path / "agents_proj"
    for folder in HARNESS_DIRS:
        if (ROOT / folder).exists():
            shutil.copytree(ROOT / folder, work / folder, ignore=shutil.ignore_patterns(*LOCAL))
    for name in HARNESS_FILES:
        shutil.copyfile(ROOT / name, work / name)
    (work / "tests").mkdir(exist_ok=True)
    return work


def test_check_joins_contract_harness_pass_k_and_inventory(tmp_path):
    work = agents_project(tmp_path)
    agents = AgentReadiness(work)
    with pytest.raises(AgentReadinessError, match="run check first"):
        agents.confirm("Ana")
    record = agents.check()
    assert record["passed"], record["reasons"]
    assert record["harness"]["ready"] and record["agent_eval"]["metrics"]["pass_hat_k"] >= record["agent_eval"]["gate_pass_hat_k_min"]
    assert {t["tool"] for t in record["tool_inventory"]} >= {"hybrid_retrieve", "delegate_to_specialist"}

    with pytest.raises(AgentReadinessError, match="approver"):
        agents.confirm("")
    approval = agents.confirm("Ana")
    assert approval["definitions_hash"] == record["definitions_hash"] and agents.approval() is not None

    document = json.loads(agents.agents_path.read_text(encoding="utf-8"))
    document["agents"][0]["tools"].append("refund_order")
    agents.agents_path.write_text(json.dumps(document), encoding="utf-8")
    assert agents.approval() is None and agents.readiness() is None  # changed tools: check and approve again
    second = agents.check()
    assert "refund_order" in second["example_tools"]


def test_unknown_tool_fails_and_blocks_the_approval(tmp_path):
    work = agents_project(tmp_path)
    agents = AgentReadiness(work)
    document = json.loads(agents.agents_path.read_text(encoding="utf-8"))
    document["agents"][0]["tools"].append("send_bank_transfer")
    agents.agents_path.write_text(json.dumps(document), encoding="utf-8")
    record = agents.check()
    assert not record["passed"] and any("send_bank_transfer" in r for r in record["reasons"])
    with pytest.raises(AgentReadinessError, match="must pass"):
        agents.confirm("Ana")


def test_missing_agents_file(tmp_path):
    with pytest.raises(AgentReadinessError, match="scaffold_solution_agents"):
        AgentReadiness(tmp_path).agents()
