"""QA layer: plan from the ADR, defects lifecycle and sync, UAT, traceability, release checks, ML QA, coverage ratchet, perf."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer
from scripts.synapse_lib.cicd import CicdPipeline
from scripts.synapse_lib.eval_service import EvalService
from scripts.synapse_lib.harness_service import HarnessAuditor
from scripts.synapse_lib.qa import QaError, QaWorkspace, build_plan, load_policy, normalize_risk, run_ml_qa, synthetic_case, uat_required

ROOT = Path(__file__).resolve().parents[1]
POLICY = load_policy(ROOT)


def workspace(tmp_path, risk="alto", universe="ML"):
    analysis = BusinessSolutionAnalyzer(root=ROOT).analyze(
        project_goal="previsao de demanda", business_problem="prever demanda mensal por loja com dados do erp",
        requested_universe=universe, success_metric_or_acceptance_criteria="MAPE menor que 10% no mes seguinte", risk_level=risk,
    )
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config/business_solution_analysis.json").write_text(json.dumps(analysis), encoding="utf-8")
    return QaWorkspace(tmp_path, POLICY)


# --- plan -------------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "risk", "uat"), [("baixo", "low", False), ("Médio", "medium", True), ("alto", "high", True), ("", "unknown", True)])
def test_risk_drives_uat(text, risk, uat):
    assert normalize_risk(text, POLICY) == risk and uat_required(risk, POLICY) is uat


def test_plan_is_drafted_from_the_adr_and_confirmed_by_a_person(tmp_path):
    qa = workspace(tmp_path)
    plan = qa.generate_plan()
    assert plan["status"] == "draft_pending_user_confirmation" and plan["uat_required_for_prod"]
    criteria = {item["title"]: item for item in plan["acceptance_criteria"]}
    assert criteria["Metrica de sucesso do negocio"]["then"] == "MAPE menor que 10% no mes seguinte"
    assert "eval:ml_qa" in criteria["Modelo sem vazamento e estavel por segmento"]["verified_by"]
    assert "Agentes governados e respostas seguras" not in criteria  # ML universe has no agents
    assert criteria["Liberacao para producao"]["verified_by"] == ["uat"]
    assert any(risk["section"] == "data_access" for risk in plan["risks"])
    with pytest.raises(QaError):
        qa.approve_plan(" ")
    confirmed = qa.approve_plan("Maicon Adone")
    assert confirmed["status"] == "confirmed" and {c["status"] for c in confirmed["acceptance_criteria"]} == {"confirmed"}
    with pytest.raises(QaError, match="confirmed"):
        qa.generate_plan()
    assert "Dado a versao candidata" in (tmp_path / "qa/qa_plan.md").read_text(encoding="utf-8")


def test_ai_plan_covers_agents_and_capabilities_come_from_the_universe_registry(tmp_path):
    plan = build_plan(json.loads(json.dumps(workspace(tmp_path, universe="IA").analysis())), ROOT, POLICY)
    titles = [item["title"] for item in plan["acceptance_criteria"]]
    assert "Agentes governados e respostas seguras" in titles and "Modelo sem vazamento e estavel por segmento" not in titles
    assert "agent_pass_hat_k" in plan["test_types"] and "ml_qa (leakage, segments, robustness, calibration, fairness, reproducibility)" not in plan["test_types"]


# --- defects, sync, UAT, release checks -----------------------------------------------------

def test_defect_lifecycle_rules(tmp_path):
    qa = workspace(tmp_path)
    defect = qa.add_defect("previsao negativa", "high", "test")
    with pytest.raises(QaError, match="not allowed"):
        qa.move_defect(defect["id"], "closed", "qa")
    qa.move_defect(defect["id"], "in_progress", "qa")
    qa.move_defect(defect["id"], "fixed", "qa")
    with pytest.raises(QaError, match="regression_case"):
        qa.move_defect(defect["id"], "verified", "qa")
    qa.move_defect(defect["id"], "verified", "qa", regression_case="eval:ml_qa")
    assert qa.defects()[defect["id"]]["status"] == "verified" and not qa.open_defects()
    other = qa.add_defect("sem impacto", "low", "review")
    with pytest.raises(QaError, match="reason"):
        qa.move_defect(other["id"], "wont_fix", "qa")
    with pytest.raises(QaError):
        qa.add_defect("x", "urgente", "test")


def test_sync_opens_defects_from_existing_layers_without_duplicates(tmp_path):
    qa = workspace(tmp_path)
    report_dir = tmp_path / "artifacts/data_quality/erp/20261209T000000Z"
    report_dir.mkdir(parents=True)
    issue = {"code": "key_duplicated", "severity": "critical", "column": "id", "detail": "3 duplicated key values"}
    (report_dir / "quality_report.json").write_text(json.dumps({"tables": [{"table": "vendas", "issues": [issue]}]}), encoding="utf-8")
    (tmp_path / "artifacts/cicd").mkdir(parents=True)
    (tmp_path / "artifacts/cicd/retraining_requests.jsonl").write_text(json.dumps({"request_id": "r1", "status": "pending_human_approval", "drifted_features": ["preco"], "max_psi": 0.4}) + "\n", encoding="utf-8")
    first = qa.sync()
    assert {d["origin"] for d in first} == {"data_quality", "drift"}
    qa.sync()
    assert len(qa.defects()) == 2  # same sources, no duplicates
    assert qa.release_checks("v1")["no_open_critical_defects"] is False


def test_uat_and_release_checks(tmp_path):
    qa = workspace(tmp_path, risk="alto")
    assert qa.release_checks("v1") == {"no_open_critical_defects": True, "uat_accepted": False}
    qa.record_uat("v1", "Maicon Adone", "rejected", "previsao errada para loja 12")
    assert qa.open_defects("high")[0]["origin"] == "uat"
    qa.record_uat("v1", "Maicon Adone", "accepted")
    assert qa.release_checks("v1")["uat_accepted"] is True
    low = workspace(tmp_path / "low", risk="baixo")
    assert "uat_accepted" not in low.release_checks("v1")


# --- traceability and report --------------------------------------------------------------

def test_traceability_resolves_ci_evidence_and_report_scores(tmp_path):
    qa = workspace(tmp_path, risk="alto")
    qa.generate_plan()
    run = {"kind": "ci", "run_id": "r1", "passed": True, "steps": [
        {"id": "tests", "status": "passed", "detail": {}},
        {"id": "evals", "status": "failed", "detail": {"modes": ["data_quality", "ml", "ml_qa"], "failed": ["ml_qa"]}},
    ]}
    (tmp_path / "artifacts/cicd").mkdir(parents=True)
    (tmp_path / "artifacts/cicd/runs.jsonl").write_text(json.dumps(run) + "\n", encoding="utf-8")
    trace = {row["title"]: row for row in qa.trace("v1")["criteria"]}
    assert trace["Dados confiaveis antes do uso"]["status"] == "passing"
    assert trace["Modelo sem vazamento e estavel por segmento"]["status"] == "failing"
    assert trace["Liberacao para producao"]["status"] == "not_run"
    qa.record_uat("v1", "Maicon Adone", "accepted")
    report = qa.report("v1")
    assert 0 < report["score"] < 100 and report["uat_status"] == "accepted"
    assert (tmp_path / "artifacts/qa/traceability.md").exists() and (tmp_path / "artifacts/qa/qa_report.md").exists()


# --- ML QA, coverage, perf, CI/CD wiring ----------------------------------------------------

def test_ml_qa_finds_every_planted_defect_and_passes_clean_data():
    thresholds = POLICY["ml_qa"]["thresholds"]
    assert run_ml_qa(synthetic_case(None), thresholds)["issues"] == []
    for defect in ("split_leakage", "target_leakage", "segment_gap", "miscalibration", "fairness_gap", "not_robust", "not_reproducible"):
        assert defect in {issue["code"] for issue in run_ml_qa(synthetic_case(defect), thresholds)["issues"]}, defect
    assert run_ml_qa({}, thresholds) == {"checks": {}, "issues": [], "passed": True}  # missing inputs skip checks
    result = EvalService(root=ROOT).run_ml_qa_eval()
    assert result["passed"] and result["metrics"]["detection_recall"] == 1.0


def test_coverage_ratchet(tmp_path):
    qa = QaWorkspace(tmp_path, POLICY)
    assert qa.coverage_gate(65.0)["passed"] is False  # below the 70% minimum
    assert qa.coverage_gate(92.0) == {"percent": 92.0, "floor": 70.0, "best_before": None, "passed": True}
    assert qa.coverage_gate(91.2)["passed"] is True  # within 1 point of the best
    assert qa.coverage_gate(90.5)["passed"] is False and qa.coverage_gate(93.0)["best_before"] == 92.0


def test_cicd_runs_quality_stages_and_blocks_prod_on_qa(tmp_path):
    assert [stage["id"] for stage in json.loads((ROOT / "config/cicd_policy.json").read_text(encoding="utf-8-sig"))["stages"]] == [
        "validate", "lint", "types", "dependencies", "tests", "coverage", "evals", "build"]
    assert CicdPipeline(ROOT).coverage_target() == "scripts/synapse_lib"
    project = tmp_path / "proj"
    (project / "config").mkdir(parents=True)
    shutil.copy(ROOT / "config/cicd_policy.json", project / "config/cicd_policy.json")
    assert CicdPipeline(project).coverage_target() is None  # generated project without src/ yet
    (project / "src").mkdir()
    (project / "src/modelo.py").write_text("X = 1\n", encoding="utf-8")
    assert CicdPipeline(project).coverage_target() == "src"


def test_perf_check_and_cli():
    completed = subprocess.run([sys.executable, "scripts/synapse_qa.py", "perf"], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert json.loads(completed.stdout)["llm_gateway_overhead"]["passed"] is True


def test_qa_is_wired_into_harness_roles_and_adr():
    for universe in ("ml", "ia", "chatbolt", "hybrid"):
        audit = HarnessAuditor(root=ROOT).audit(universe)
        assert "qa" in {c["id"] for c in audit["components"]} and audit["harness_ready"]
    roles = {role["id"] for role in json.loads((ROOT / "config/roles.json").read_text(encoding="utf-8-sig"))["roles"]}
    assert {"qa-lead", "qc-engineer", "testing-qa"} <= roles
    analysis = BusinessSolutionAnalyzer(root=ROOT).analyze(project_goal="x", business_problem="y", requested_universe="IA", risk_level="alto")
    assert analysis["qa"]["uat_required_for_prod"] is True and analysis["qa"]["risk_level"] == "high"


def test_qa_modules_are_stdlib_only():
    code = "import sys; [sys.modules.__setitem__(m, None) for m in ('numpy', 'pydantic', 'pandas')]; sys.path.insert(0, '.'); import scripts.synapse_lib.qa; print('ok')"
    completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)
    assert completed.returncode == 0, completed.stderr
