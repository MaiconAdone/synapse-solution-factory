import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer  # noqa: E402
from scripts.synapse_lib.operations import compare, load_policy as load_ops_policy, schedule_commands, snapshot  # noqa: E402
from scripts.synapse_lib.recommendation import LADDER, RecommendationError, latest_report, load_policy, recommend, table_signals  # noqa: E402
from scripts.synapse_lib.recommendation.evaluation import SCENARIOS, run_scenario  # noqa: E402

POLICY = load_policy(ROOT)
OPS = load_ops_policy(ROOT)


def _table(columns, rows=5000, issues=None):
    return {"table": "t", "row_count": rows, "columns": columns, "issues": issues or []}


def test_ladder_order_is_simplest_first():
    assert LADDER == ["analytics", "ml", "chatbolt", "ia", "hybrid"]
    assert [step["universe"] for step in POLICY["ladder"]] == LADDER


@pytest.mark.parametrize("case", SCENARIOS, ids=[c["id"] for c in SCENARIOS])
def test_recommendation_scenarios(case):
    assert run_scenario(case, ROOT)["passed"]


def test_signals_ignore_sensitive_and_identifier_columns():
    signals = table_signals(_table({
        "cpf": {"kind": "text", "sensitive": True, "sample_distinct": 2, "top_share": 0.5},
        "cliente_id": {"kind": "numeric", "sample_distinct": 2, "top_share": 0.5},
        "status": {"kind": "text", "sample_distinct": 3, "top_share": 0.6},
        "valor": {"kind": "numeric", "sample_distinct": 900, "top_share": 0.01},
    }), POLICY)
    assert [label["column"] for label in signals["label_candidates"]] == ["status"]
    assert signals["measures"] == ["valor"] and signals["sensitive_columns"] == 1


def test_readiness_counts_degraded_columns():
    issues = [{"severity": "high", "code": "null_rate_high", "column": "a", "detail": "x"}]
    signals = table_signals(_table({"a": {"kind": "numeric"}, "b": {"kind": "numeric"}}, issues=issues), POLICY)
    assert signals["readiness"] == 0.5


def test_never_steps_up_alone_and_flags_confirmation():
    signals = [table_signals(_table({"regiao": {"kind": "text", "sample_distinct": 4, "top_share": 0.3}}, rows=200), POLICY)]
    result = recommend(signals, POLICY, "chatbot de atendimento", requested="chatbolt")
    assert result["recommended_universe"] == "analytics" and result["status"] == "insufficient_data"
    assert "confirm the universe" in result["universe_confirmation"]


def test_latest_report_requires_a_quality_run(tmp_path):
    with pytest.raises(RecommendationError, match="synapse_data.py quality"):
        latest_report(tmp_path, "erp")


def test_analyzer_records_data_driven_recommendation(tmp_path):
    report = {"tables": [_table({"churn": {"kind": "numeric", "sample_distinct": 2, "top_share": 0.8},
                                 "mensalidade": {"kind": "numeric", "sample_distinct": 500, "top_share": 0.01}})]}
    path = ROOT / "artifacts" / "cicd" / "test_quality_report.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report), encoding="utf-8")
    try:
        analysis = BusinessSolutionAnalyzer(ROOT).analyze(project_goal="reduzir perdas", business_problem="prever churn de clientes",
                                                          requested_universe="Analise e Visualizacao",
                                                          data_quality_report=path.relative_to(ROOT).as_posix())
    finally:
        path.unlink()
    assert analysis["data_driven_recommendation"]["recommended_universe"] == "ml"
    assert "analytics" in analysis["universe_confirmation"] and analysis["operations"]["active"] is True
    without = BusinessSolutionAnalyzer(ROOT).analyze(project_goal="x", business_problem="y", requested_universe="ML")
    assert without["data_driven_recommendation"]["active"] is False


def _report(rows, issues, null_rate):
    return {"source": "erp", "generated_at": "now", "tables": [{"table": "t", "row_count": rows, "issues": issues, "score": 90,
                                                                 "columns": {"a": {"kind": "numeric", "null_rate": null_rate}}}]}


def test_snapshot_and_compare_raise_only_regressions():
    rec = load_policy(ROOT)
    base = snapshot(_report(100, [], 0.0), rec)
    assert compare(None, base, OPS) == [] and compare(base, base, OPS) == []
    worse = snapshot(_report(50, [{"severity": "high", "code": "null_rate_high", "column": "a", "detail": "x"}], 0.5), rec)
    kinds = {alert["kind"] for alert in compare(base, worse, OPS)}
    assert {"row_count_drop", "null_rate_increase", "new_high_issue", "readiness_drop"} <= kinds
    assert "values" not in json.dumps(worse)


def test_first_run_only_alerts_critical():
    rec = load_policy(ROOT)
    current = snapshot(_report(10, [{"severity": "critical", "code": "key_null", "column": "a", "detail": "x"},
                                    {"severity": "high", "code": "null_rate_high", "column": "a", "detail": "x"}], 0.0), rec)
    assert [alert["kind"] for alert in compare(None, current, OPS)] == ["new_critical_issue"]


def test_schedule_is_only_printed_and_validated(tmp_path):
    commands = schedule_commands(tmp_path, "proj", OPS, "HOURLY", "00:15", python="python")
    assert "/SC HOURLY" in commands["windows"] and "/ST" not in commands["windows"] and commands["cron"].startswith("15 * * * *")
    with pytest.raises(ValueError):
        schedule_commands(tmp_path, "proj", OPS, "YEARLY")


@pytest.mark.parametrize("mode", ["recommendation", "operations"])
def test_eval_modes_pass(mode):
    completed = subprocess.run([sys.executable, "scripts/run_evals.py", mode], cwd=ROOT, capture_output=True, text=True, timeout=300, check=False)
    assert completed.returncode == 0, completed.stdout[-2000:] + completed.stderr[-2000:]


def test_ops_cli_schedule_and_status_without_runs():
    completed = subprocess.run([sys.executable, "scripts/synapse_ops.py", "schedule"], cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)
    assert completed.returncode == 0 and "schtasks /Create" in completed.stdout


def test_operations_scenario_end_to_end():
    from scripts.synapse_lib.operations.evaluation import run_scenario as run_operations

    outcome = run_operations(ROOT)
    assert all(outcome.values()), [name for name, ok in outcome.items() if not ok]
