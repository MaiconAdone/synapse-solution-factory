"""Fase 9a: solution modules compose a project (all modules, a preset or any subset)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.synapse_lib import module_wiring
from scripts.synapse_lib import universes as registry
from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer

ROOT = Path(__file__).resolve().parents[1]
COMMON = ROOT / "scripts" / "project_factory" / "ProjectFactory.Common.ps1"
JOURNEY = ["data_engineering", "analytics", "ml", "ai", "chatbot"]


def _load(rel: str) -> dict:
    return json.loads((ROOT / rel).read_text(encoding="utf-8-sig"))


def test_module_catalog_follows_the_journey_and_presets_use_it():
    assert registry.module_ids() == JOURNEY
    assert registry.universe_modules("complete") == JOURNEY
    assert registry.universe_modules("data_engineering") == ["data_engineering"]
    for universe in registry.universes():
        assert universe["modules"] and set(universe["modules"]) <= set(JOURNEY), universe["id"]
        composed = registry.compose(universe["modules"])
        assert composed["universe"] == universe["id"]
        assert composed["capabilities"] == universe["capabilities"], universe["id"]


def test_preset_evals_in_the_cicd_policy_match_the_module_catalog():
    cicd = _load("config/cicd_policy.json")
    for universe in registry.universes():
        composed = registry.compose(universe["modules"])
        assert cicd["evals_by_universe"][universe["id"]] == composed["evals"], universe["id"]
        assert set(cicd["smoke"]["evals_by_universe"][universe["id"]]) == set(composed["smoke"]), universe["id"]


def test_every_preset_is_already_wired_into_the_synapse_policies():
    for universe in registry.universes():
        assert module_wiring.plan(ROOT, universe["id"], registry.compose(universe["modules"])) == {}, universe["id"]


def test_parse_modules_accepts_labels_and_rejects_unknown():
    assert registry.parse_modules("Chatbot, engenharia de dados") == ["data_engineering", "chatbot"]
    with pytest.raises(ValueError):
        registry.parse_modules("blockchain")
    with pytest.raises(ValueError):
        registry.parse_modules("")


def test_any_subset_becomes_a_custom_universe_with_union_of_capabilities():
    composed = registry.compose("data_engineering,analytics,chatbot")
    assert composed["universe"] == registry.CUSTOM
    caps = composed["capabilities"]
    assert caps["data_engineering"] and caps["analytics"] and caps["chatbot"] and caps["rag"]
    assert not caps["ml"] and not caps["agents"]
    assert "ml" not in composed["evals"] and {"analytics", "incremental", "rag"} <= set(composed["evals"])
    assert "chatbolt" in composed["spans"] and "analytics" in composed["spans"] and "hybrid" not in composed["spans"]
    only_analytics = registry.compose(["analytics"])
    assert "data_engineering" not in only_analytics["evals"] and only_analytics["capabilities"]["data_engineering"] is False


def test_analyzer_plans_custom_compositions_without_touching_the_synapse_files():
    before = (ROOT / "config/cicd_policy.json").read_bytes()
    analysis = BusinessSolutionAnalyzer(root=ROOT).analyze(
        project_goal="Painel de vendas e chatbot de atendimento",
        business_problem="Vendas caem e o atendimento demora",
        requested_universe="hybrid",
        modules="data_engineering,analytics,chatbot",
    )
    assert analysis["effective_universe"] == registry.CUSTOM
    assert analysis["modules"] == ["data_engineering", "analytics", "chatbot"]
    assert analysis["cicd"]["eval_gates"] == registry.compose(analysis["modules"])["evals"]
    assert analysis["cicd"]["drift_active"] is False
    assert "chatbot" in analysis["solution_stack"] and "mlops" not in analysis["solution_stack"]
    assert analysis["harness_engineering"]["components"]
    assert (ROOT / "config/cicd_policy.json").read_bytes() == before
    complete = BusinessSolutionAnalyzer(root=ROOT).analyze(project_goal="x", business_problem="y", requested_universe="completo")
    assert complete["effective_universe"] == "complete" and complete["recommended_universe"] == "complete"


def test_wire_custom_registers_the_composition_in_a_generated_project(tmp_path):
    project = tmp_path / "proj"
    shutil.copytree(ROOT / "config", project / "config")
    written = module_wiring.wire_custom(project, ["analytics", "ml"])
    assert "config/cicd_policy.json" in written["written"]
    assert module_wiring.wire_custom(project, ["analytics", "ml"])["written"] == {}  # idempotent
    universes = json.loads((project / "config/universes.json").read_text(encoding="utf-8"))
    custom = next(item for item in universes["universes"] if item["id"] == registry.CUSTOM)
    assert custom["modules"] == ["analytics", "ml"] and custom["capabilities"]["ml"] is True
    cicd = json.loads((project / "config/cicd_policy.json").read_text(encoding="utf-8"))
    assert cicd["evals_by_universe"][registry.CUSTOM] == registry.compose(["analytics", "ml"])["evals"]
    assert registry.CUSTOM in cicd["drift"]["applies_to_universes"]
    harness = json.loads((project / "config/harness_engineering_policy.json").read_text(encoding="utf-8"))
    assert any(registry.CUSTOM in component["applies_to"] for component in harness["components"])
    roles = json.loads((project / "config/roles.json").read_text(encoding="utf-8"))
    assert "machine-learning" in roles["by_universe"][registry.CUSTOM]
    original = (ROOT / "config/fine_tuning_policy.json").read_text(encoding="utf-8")
    assert (project / "config/fine_tuning_policy.json").read_text(encoding="utf-8") == original  # no AI module


@pytest.mark.parametrize("module", ["data_engineering", "analytics", "ml", "ai", "chatbot"])
def test_every_single_module_can_be_wired(tmp_path, module):
    """Regression: -Modulos ai failed on lists written one value per line (ai_ml_enterprise_spec.json)."""
    project = tmp_path / "proj"
    shutil.copytree(ROOT / "config", project / "config")
    module_wiring.wire_custom(project, [module])
    assert module_wiring.wire_custom(project, [module])["written"] == {}  # idempotent


def test_multiline_lists_keep_their_layout(tmp_path):
    project = tmp_path / "proj"
    shutil.copytree(ROOT / "config", project / "config")
    module_wiring.wire_custom(project, ["ai"])
    text = (project / "config/ai_ml_enterprise_spec.json").read_text(encoding="utf-8")
    spec = json.loads(text)
    assert registry.CUSTOM in spec["ai_framework_selection"]["enabled_for_universes"]
    assert '"enabled_for_universes": [\n' in text.replace("\r\n", "\n")  # still one value per line


def test_powershell_factory_composes_modules_like_python():
    probes = [
        "data_engineering,analytics,chatbot",
        "Engenharia de Dados",
        "data_engineering,analytics,ml,ai,chatbot",
        "ml,data_engineering",
        "analytics",
    ]
    script = "; ".join(f"Resolve-ProjectModules '{probe}' | ConvertTo-Json -Compress" for probe in probes)
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", f". '{COMMON}'; {script}"],
        cwd=ROOT, capture_output=True, text=True, timeout=60, check=False, encoding="utf-8",
    )
    assert completed.returncode == 0, completed.stderr
    results = [json.loads(line) for line in completed.stdout.splitlines() if line.strip().startswith("{")]
    for probe, result in zip(probes, results, strict=True):
        composed = registry.compose(probe)
        assert result["universe"] == composed["universe"], probe
        assert list(result["modules"]) == composed["modules"], probe
        for capability in ("ml", "ai", "rag", "analytics", "data_engineering", "agents", "chatbot"):
            assert result[f"{capability}_enabled"] == composed["capabilities"][capability], (probe, capability)


def test_projects_generated_before_the_module_catalog_fall_back_to_the_synapse_registry(tmp_path):
    (tmp_path / "config").mkdir()
    old_registry = _load("config/universes.json")
    for universe in old_registry["universes"]:
        universe.pop("modules", None)
    old_registry.pop("modules", None)
    (tmp_path / "config" / "universes.json").write_text(json.dumps(old_registry), encoding="utf-8")
    (tmp_path / "config" / "project_universe.json").write_text(json.dumps({"universe": "chatbolt"}), encoding="utf-8")
    registry._load.cache_clear()
    assert registry.project_profile(tmp_path)["modules"] == ["data_engineering", "chatbot"]
