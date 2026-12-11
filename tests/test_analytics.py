import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib import universes  # noqa: E402
from scripts.synapse_lib.analytics import AnalyticsError, AnalyticsProject, CuratedTable, compute_kpi, format_value, lint_chart, load_policy  # noqa: E402
from scripts.synapse_lib.analytics.evaluation import _rows, run_scenario  # noqa: E402
from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer  # noqa: E402
from scripts.synapse_lib.data_layers.store import DatasetStore, load_policy as load_layers_policy  # noqa: E402

HEADER = ["id", "cliente_id", "regiao", "canal", "valor", "mes"]


def _templates():
    folder = ROOT / "templates" / "analytics"
    return (json.loads((folder / "kpis.example.json").read_text(encoding="utf-8")),
            json.loads((folder / "dashboard.example.json").read_text(encoding="utf-8")))


@pytest.fixture()
def project(tmp_path):
    DatasetStore(tmp_path, load_layers_policy(ROOT)).write_rows("curated", "vendas", HEADER, _rows())
    kpis, dashboard = _templates()
    return AnalyticsProject(tmp_path, load_policy(ROOT), kpis, dashboard)


def test_analytics_universe_is_registered():
    assert universes.resolve("Analise e Visualizacao") == "analytics"
    assert universes.resolve("dashboard") == "analytics"
    assert "analytics" in universes.ids_with("analytics")
    assert set(universes.ids_with("analytics")) == {"analytics", "complete"}


def test_eval_scenario_passes_every_check():
    outcome = run_scenario(ROOT)
    assert all(outcome.values()), [name for name, ok in outcome.items() if not ok]


def test_unreconciled_kpi_fails_validation(project, monkeypatch):
    from scripts.synapse_lib.analytics import kpis as module

    monkeypatch.setitem(module.SQL_AGG, "sum", "SUM({c}) + 1")
    result = project.run()
    assert not result["passed"]
    assert not next(k for k in result["all_kpis"] if k["id"] == "receita_total")["reconciled"]


def test_invalid_specs_are_rejected(tmp_path):
    kpis, dashboard = _templates()
    kpis["kpis"][0]["measure"]["agg"] = "median"
    dashboard["kpis"].append("nao_existe")
    project = AnalyticsProject(tmp_path, load_policy(ROOT), kpis, dashboard)
    problems = project.validate_specs()
    assert any("aggregation" in p for p in problems) and any("nao_existe" in p for p in problems)
    with pytest.raises(AnalyticsError):
        project.run()


def test_kpi_on_unknown_column_fails(project):
    table = project.table("vendas")
    with pytest.raises(AnalyticsError):
        compute_kpi(table, {"id": "x", "title": "x", "dataset": "vendas", "measure": {"agg": "sum", "column": "nao_existe"}})


def test_missing_curated_dataset_is_reported(tmp_path):
    with pytest.raises(Exception):
        CuratedTable(DatasetStore(tmp_path, load_layers_policy(ROOT)), "vendas")


def test_good_chart_has_no_design_issues():
    chart = {"id": "ok", "type": "bar", "title": "Sudeste lidera a receita do trimestre", "sort": "desc", "unit": "currency_brl"}
    assert lint_chart(chart, 4, load_policy(ROOT)) == []


def test_too_many_categories_is_flagged():
    chart = {"id": "muitas", "type": "bar", "title": "Receita por produto em todas as lojas", "sort": "desc", "unit": "currency_brl"}
    assert "too_many_categories" in {i["code"] for i in lint_chart(chart, 40, load_policy(ROOT))}


def test_formats():
    assert format_value(1234567.891, "currency_brl") == "R$ 1.234.567,89"
    assert format_value(1500, "integer") == "1.500"
    assert format_value(0.5, "percent") == "50,0%"


def test_dashboard_and_powerbi_outputs(project):
    html = project.render().read_text(encoding="utf-8")
    assert "<script" not in html and "Vendas - visao executiva" in html
    files = project.export_powerbi()
    assert "measures.dax" in files and "data/vendas.csv" in files


def test_analyzer_routes_dashboard_requests_to_analytics():
    analysis = BusinessSolutionAnalyzer(ROOT).analyze(
        project_goal="acompanhar vendas",
        requested_universe="Analise e Visualizacao",
        business_problem="dashboard de KPIs de vendas com indicadores e metas para a diretoria",
    )
    assert analysis["effective_universe"] == "analytics"
    assert analysis["analytics"]["active"] is True
    assert "kpi_definitions_and_owner" in analysis["analytics"]["pending_user_decisions"]
    assert "tests/test_analytics_contract.py" in analysis["test_strategy"]


def test_run_evals_analytics_mode():
    completed = subprocess.run([sys.executable, str(ROOT / "scripts" / "run_evals.py"), "analytics"], cwd=ROOT, capture_output=True, text=True, timeout=300, check=False)
    assert completed.returncode == 0, completed.stdout + completed.stderr
