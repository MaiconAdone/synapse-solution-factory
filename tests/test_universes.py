"""Universe registry (config/universes.json): single source, no regression of the existing universes."""

import json
import re
import subprocess
from pathlib import Path

import pytest

from scripts.synapse_lib import universes as registry
from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer

ROOT = Path(__file__).resolve().parents[1]
COMMON = ROOT / "scripts" / "project_factory" / "ProjectFactory.Common.ps1"

# Snapshot of the four original universes: these values must never change silently.
ORIGINAL = {
    "ml": ("ML", "enterprise-ml-system", "ml", {"ml": True, "ai": False, "rag": False, "data_treatment": True}),
    "ia": ("IA", "enterprise-ai-agentic-system", "agents", {"ml": False, "ai": True, "rag": True, "data_treatment": True}),
    "hybrid": ("ML + IA (Hibrido)", "enterprise-hybrid-ml-ai-system", "ai-ml-agents", {"ml": True, "ai": True, "rag": True, "data_treatment": True}),
    "chatbolt": ("Chatbolt", "enterprise-chatbolt-agentic-system", "chatbots", {"ml": False, "ai": True, "rag": True, "data_treatment": True}),
}
INPUTS = {
    "ML": "ml", "enterprise ml system": "ml", "IA": "ia", "AI": "ia", "agents": "ia",
    "ML + IA (Hibrido)": "hybrid", "ML + IA (Híbrido)": "hybrid", "hybrid": "hybrid", "b2b2c-ai-ml-agentic-saas": "hybrid",
    "Chatbolt": "chatbolt", "chat-bolt": "chatbolt", "Chat Bolt System": "chatbolt",
}


def test_original_universes_are_unchanged():
    for universe_id, (label, project_type, focus, capabilities) in ORIGINAL.items():
        item = registry.get(universe_id)
        assert (item["label"], item["project_type"], item["solution_focus"]) == (label, project_type, focus)
        assert {key: item["capabilities"][key] for key in capabilities} == capabilities
    assert registry.ids_with("ai") >= {"ia", "chatbolt", "hybrid"} and registry.ids_with("ml") >= {"ml", "hybrid"}
    assert registry.default_universe() == "hybrid"


@pytest.mark.parametrize(("text", "expected"), sorted(INPUTS.items()))
def test_python_and_analyzer_resolve_aliases_the_same_way(text, expected):
    assert registry.resolve(text) == expected
    assert BusinessSolutionAnalyzer(root=ROOT)._normalize_universe(text) == expected


def test_powershell_factory_resolves_from_the_same_registry():
    probes = "; ".join(f"(Resolve-ProjectUniverse '{text}').universe" for text in INPUTS)
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", f". '{COMMON}'; {probes}"],
        cwd=ROOT, capture_output=True, text=True, timeout=60, check=False, encoding="utf-8",
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.split() == list(INPUTS.values())


def test_every_universe_is_wired_into_every_layer():
    cicd = json.loads((ROOT / "config/cicd_policy.json").read_text(encoding="utf-8-sig"))
    harness = json.loads((ROOT / "config/harness_engineering_policy.json").read_text(encoding="utf-8-sig"))
    analyzer = BusinessSolutionAnalyzer(root=ROOT)
    for universe_id in registry.universe_ids():
        assert universe_id in cicd["evals_by_universe"] and universe_id in cicd["smoke"]["evals_by_universe"]
        assert any(universe_id in component["applies_to"] for component in harness["components"])
        analysis = analyzer.analyze(project_goal="x", business_problem="y", requested_universe=universe_id)
        assert analysis["effective_universe"] == universe_id


def test_no_module_hardcodes_the_universe_list():
    literal = re.compile(r"\{\s*\"(ml|ia|chatbolt|hybrid)\"\s*,\s*\"(ml|ia|chatbolt|hybrid)\"\s*,\s*\"(ml|ia|chatbolt|hybrid)\"")
    offenders = [
        path.relative_to(ROOT).as_posix()
        for path in [*(ROOT / "scripts/synapse_lib").glob("*.py"), ROOT / "tests/test_book_registry.py"]
        if literal.search(path.read_text(encoding="utf-8-sig"))
    ]
    assert not offenders, offenders
