"""Warehouse -> sales per month or week -> forecast tested on the past -> dashboard."""

import json
import math
import random
import sqlite3
from datetime import date, timedelta

import numpy as np
import pytest

from scripts.synapse_lib.analytics.kpis import CuratedTable, compute_forecast, compute_series
from scripts.synapse_lib.analytics.dashboard import render_dashboard
from scripts.synapse_lib.analytics.design import lint_chart
from scripts.synapse_lib.analytics.ml_segments import proposals
from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer
from scripts.synapse_lib.crews import ml as ml_crew
from scripts.synapse_lib.data_engineering import serving
from scripts.synapse_lib.data_engineering.period_summary import whole_periods
from scripts.synapse_lib.data_layers.store import DatasetStore
from scripts.synapse_lib.ml_workflow import MlError, MlProject
from scripts.synapse_lib.ml_workflow import forecasting as fc
from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError
from tests.test_gold_serving import rows_of, warehouse
from tests.test_header_detail import POLICY, ROOT


def months(n, start=2022):
    return [date(start + i // 12, i % 12 + 1, 1) for i in range(n)]


def curated(tmp_path, values, starts=None, name="vendas_por_mes"):
    (tmp_path / "config").mkdir(exist_ok=True)
    for file in ("ml_policy.json", "analytics_policy.json", "data_layers_policy.json"):
        (tmp_path / "config" / file).write_text((ROOT / "config" / file).read_text(encoding="utf-8-sig"), encoding="utf-8")
    starts = starts or months(len(values))
    DatasetStore(tmp_path).write_rows("curated", name, ["periodo", "total_vendido"], [[s.isoformat()[:7] if s.day == 1 else s.isoformat(), v] for s, v in zip(starts, values)])
    return MlProject(tmp_path)


def growing(n, seed=3):
    rng = random.Random(seed)
    return [round(100_000 * (1 + 0.015 * i) * (1 + 0.3 * math.sin(2 * math.pi * i / 12)) * (1 + rng.gauss(0, 0.03)), 2) for i in range(n)]


# --- which periods are whole ---------------------------------------------------------------------------------
@pytest.mark.parametrize(("last", "loaded", "final"), [
    (date(2026, 6, 30), date(2026, 6, 30), date(2026, 6, 1)),   # sales reach the end of the month
    (date(2026, 6, 28), date(2026, 7, 5), date(2026, 6, 1)),    # closed, the last days were a weekend
    (date(2026, 6, 28), date(2026, 6, 28), date(2026, 5, 1)),   # June is still open
    (date(2026, 6, 15), date(2026, 9, 1), date(2026, 5, 1)),    # the data stops in the middle of June
])
def test_the_open_month_is_not_a_fall_in_sales(last, loaded, final):
    assert whole_periods(date(2026, 1, 2), last, loaded, "month", 3)[-1] == final


def test_first_month_that_started_late_stays_out():
    assert whole_periods(date(2026, 1, 20), date(2026, 4, 30), date(2026, 5, 2), "month", 3)[0] == date(2026, 2, 1)


# --- warehouse -> series ---------------------------------------------------------------------------------------
def spread(days):
    def prepare(shop, model):
        with sqlite3.connect(shop.db) as c:
            for i in range(300):
                c.execute("UPDATE pedidos SET data_pedido = ? WHERE numero = ?", ((date(2026, 6, 30) - timedelta(days=i * days // 300)).isoformat(), 5000 + i))
    return prepare


def test_short_history_is_weekly_and_matches_the_source(tmp_path):
    shop, model, target = warehouse(tmp_path)  # 90 days of sales
    info = serving.serve(tmp_path, POLICY, model, target)["periods"]
    rows, manifest = rows_of(tmp_path, info["dataset"])
    assert info["dataset"].endswith("_por_semana") and manifest["source"]["series"]["frequency"] == "week"
    with sqlite3.connect(shop.db) as c:
        for row in rows:
            start = date.fromisoformat(row["periodo"])
            total, orders = c.execute("SELECT SUM(i.valor), COUNT(DISTINCT i.pedido_id) FROM pedido_itens i WHERE i.pedido_id IN (SELECT numero FROM pedidos WHERE data_pedido BETWEEN ? AND ?)",
                                      (start.isoformat(), (start + timedelta(days=6)).isoformat())).fetchone()
            assert (float(row["total_vendido"]), int(row["pedidos"])) == (total, orders)
    assert info["total"] + info["open_periods"]["total"] == pytest.approx(143550.0) and info["open_periods"]["periods"] >= 1


def test_long_history_is_monthly_and_a_month_without_sales_is_zero(tmp_path):
    def prepare(shop, model):
        spread(900)(shop, model)
        with sqlite3.connect(shop.db) as c:
            c.execute("UPDATE pedidos SET data_pedido = '2025-08-10' WHERE data_pedido LIKE '2025-09%'")

    _, model, target = warehouse(tmp_path, prepare=prepare)
    info = serving.serve(tmp_path, POLICY, model, target)["periods"]
    rows, _ = rows_of(tmp_path, "dw_pedido_itens_por_mes")
    assert info["frequency"] == "month" and info["periods"] == len(rows) >= 24 and info["last"] == "2026-06" and info["empty_periods"] == 1
    assert next(r for r in rows if r["periodo"] == "2025-09")["total_vendido"] in ("0", "0.0")


def test_sale_dated_after_the_load_is_reported_and_stays_out(tmp_path):
    def prepare(shop, model):
        with sqlite3.connect(shop.db) as c:
            c.execute("UPDATE pedidos SET data_pedido = '2099-01-10' WHERE numero = 5010")

    _, model, target = warehouse(tmp_path, prepare=prepare)
    info = serving.serve(tmp_path, POLICY, model, target)["periods"]
    assert info["after_load"] == {"rows": 3, "total": 60.0} and info["last"] < "2026-07"


# --- methods ---------------------------------------------------------------------------------------------------
def test_backtest_never_shows_the_future_to_the_method(monkeypatch):
    seen = []
    monkeypatch.setitem(fc.METHODS, "spy", lambda y, starts, h, s: seen.append((len(y), len(starts))) or np.zeros(h))
    cuts = fc.cutoffs(30, 3, 12, 4)
    errors = fc.backtest("spy", np.arange(30.0), months(30), 3, 12, cuts)
    assert seen == [(c, c) for c in cuts] == [(18, 18), (21, 21), (24, 24), (27, 27)] and errors[-1].tolist() == [27, 28, 29]


def test_trend_and_season_are_learned():
    y = np.array(growing(60))
    truth = [100_000 * (1 + 0.015 * i) * (1 + 0.3 * math.sin(2 * math.pi * i / 12)) for i in range(60, 63)]
    for method in ("exponential_smoothing", "calendar_regression"):
        assert fc.forecast(method, y, months(60), 3, 12) == pytest.approx(truth, rel=0.12)


def test_sales_forecast_is_never_negative():
    falling = np.array([max(0.0, 100.0 - 5 * i) for i in range(30)])
    assert (fc.forecast("exponential_smoothing", falling, months(30), 6, 12) >= 0).all()


# --- workflow ----------------------------------------------------------------------------------------------------
def test_forecast_passes_is_approved_and_reaches_the_dashboard(tmp_path):
    ml = curated(tmp_path, growing(48))
    draft = ml.init("vendas_por_mes", "total_vendido", task="previsao")
    assert (draft["problem_type"], draft["frequency"], draft["horizon"]) == ("forecasting", "month", 3)
    record = ml.train()
    assert record["passed"], record["reasons"]
    assert record["split"]["method"] == "rolling_origin" and record["ml_qa"]["checks"]["moments_tested"] == 12
    assert record["baseline"]["metrics"]["mae"] == min(r["metrics"]["mae"] for r in record["references"])
    assert [f["period"] for f in record["forecast"]] == ["2026-01", "2026-02", "2026-03"]
    assert all(f["low"] <= f["value"] <= f["high"] for f in record["forecast"])
    ml.confirm("Teste")
    card = ml.card().read_text(encoding="utf-8")
    assert "## Previsao" in card and "2026-03" in card and ml.monitor()["rows"] == 48

    result = ml.export()
    assert result["dataset"] == "vendas_por_mes_forecast" and result["analytics"]["added_charts"] == ["vendas_por_mes_forecast_por_periodo"]
    kpis, charts = proposals(tmp_path)
    table = CuratedTable(DatasetStore(tmp_path), result["dataset"])
    series, ahead = compute_series(table, charts[0]), compute_forecast(table, charts[0])
    policy = json.loads((ROOT / "config" / "analytics_policy.json").read_text(encoding="utf-8-sig"))
    assert lint_chart(charts[0], len(series), policy) == []
    assert len(series) == 12 and series[-1][0] == "2025-12" and [a[0] for a in ahead] == ["2026-01", "2026-02", "2026-03"]
    style = json.loads((ROOT / "config" / "analytics_policy.json").read_text(encoding="utf-8-sig"))["dashboard_style"]
    html = render_dashboard({}, [], [{"spec": charts[0], "series": series, "forecast": ahead, "dataset": "d", "version": "v"}], style, [])
    assert "stroke-dasharray" in html and "<polygon" in html and "faixa provavel" in html and ">2026-03<" in html
    assert kpis[0]["measure"] == {"agg": "sum", "column": "previsto"}


def test_noise_without_pattern_is_refused(tmp_path):
    rng = random.Random(1)
    walk = [100_000.0]
    for _ in range(47):
        walk.append(walk[-1] * (1 + rng.gauss(0, 0.08)))
    ml = curated(tmp_path, walk)
    ml.init("vendas_por_mes", "total_vendido")
    record = ml.train()
    assert not record["passed"] and "the minimum is" in record["reasons"][0]
    with pytest.raises(MlError, match="must pass"):
        ml.confirm("Teste")


def test_short_or_broken_series_are_refused_with_the_reason(tmp_path):
    ml = curated(tmp_path, growing(17))
    ml.init("vendas_por_mes", "total_vendido")
    with pytest.raises(UnsupervisedError, match="at least 18"):
        ml.train()
    starts = months(30)
    ml = curated(tmp_path, growing(29), starts[:10] + starts[11:], name="com_buraco")
    ml.init("com_buraco", "total_vendido", task="forecasting", force=True)
    with pytest.raises(UnsupervisedError, match="not one after the other"):
        ml.train()


def test_items_are_not_a_series(tmp_path):
    _, model, target = warehouse(tmp_path)
    serving.serve(tmp_path, POLICY, model, target)
    (tmp_path / "config" / "ml_policy.json").write_text((ROOT / "config" / "ml_policy.json").read_text(encoding="utf-8-sig"), encoding="utf-8")
    with pytest.raises(UnsupervisedError, match="one row per month or week"):
        MlProject(tmp_path).init("dw_pedido_itens", "valor", task="forecasting")
    assert ml_crew.default_params(tmp_path, {"task": "forecasting"})["dataset"] == "dw_pedido_itens_por_semana"
    assert ml_crew.default_params(tmp_path, {"task": "anomaly"})["dataset"] == "dw_pedido_itens"


# --- analyzer ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("problem", "task"), [
    ("Queremos prever as vendas dos próximos meses", "forecasting"), ("previsão de demanda mensal", "forecasting"),
    ("prever quais clientes vão cancelar", "supervised"), ("segmentar os clientes por compra", "clustering"),
])
def test_analyzer_recognizes_a_forecast(problem, task):
    found = BusinessSolutionAnalyzer(root=ROOT).analyze(project_goal=problem, business_problem=problem, requested_universe="ML")["ml_task"]
    assert found["task"] == task
    if task == "forecasting":
        assert "--task forecasting" in found["init_command"] and "confirm_forecast_horizon" in found["pending_user_decisions"]


def test_ml_crew_takes_the_forecast_from_the_project_to_the_plan(tmp_path):
    from scripts.synapse_lib.crews.coordinator import Coordinator

    curated(tmp_path, growing(48))
    (tmp_path / "config" / "business_solution_analysis.json").write_text(json.dumps({"ml_task": {"task": "forecasting"}}), encoding="utf-8")
    crews = json.loads((ROOT / "config" / "crews_policy.json").read_text(encoding="utf-8-sig"))
    plan = Coordinator(ROOT, crews, use_llm=False).plan("ml", tmp_path, {})
    assert plan["defaults_from_project"] == {"task": "forecasting", "dataset": "vendas_por_mes"}


def test_every_task_of_the_ml_policy_is_accepted_by_the_crew():
    import re

    policy = json.loads((ROOT / "config" / "ml_policy.json").read_text(encoding="utf-8-sig"))
    accepted = json.loads((ROOT / "config" / "crews_policy.json").read_text(encoding="utf-8-sig"))["parameters"]["task"]
    for task in [*policy["unsupervised"]["task_aliases"], *policy["forecasting"]["task_aliases"], "supervised"]:
        assert re.match(accepted, task), task


# --- weekly: more moments, and the gain has to show in most of them -----------------------------------------------
def weeks(n):
    return [date(2025, 6, 2) + timedelta(weeks=i) for i in range(n)]


def test_weekly_moments_overlap_and_the_last_one_is_the_most_recent():
    assert fc.cutoffs(82, 12, 26, 8, 4) == [42, 46, 50, 54, 58, 62, 66, 70]
    assert fc.cutoffs(50, 12, 26, 8, 4) == [26, 30, 34, 38]
    assert fc.cutoffs(48, 3, 12, 12, 1) == list(range(34, 46))  # monthly: one moment per month
    assert fc.cutoffs(18, 3, 12, 12, 1) == [12, 13, 14, 15]


def test_moments_that_share_weeks_do_not_vouch_for_each_other():
    errors = np.array([[10.0]] * 2 + [[50.0]] * 5 + [[10.0]] * 2)  # one long bad stretch
    assert fc.coverage(errors, 3) < fc.coverage(errors, 1)
    assert fc.coverage(errors[:4], 3) is None


def test_weekly_forecast_passes_with_eight_moments(tmp_path):
    rng = random.Random(5)
    values = [round(50_000 * 1.01 ** i * (1 + rng.gauss(0, 0.04)), 2) for i in range(82)]
    ml = curated(tmp_path, values, weeks(82), name="vendas_por_semana")
    assert ml.init("vendas_por_semana", "total_vendido")["frequency"] == "week"
    record = ml.train()
    assert record["passed"], record["reasons"]
    assert record["ml_qa"]["checks"]["moments_tested"] == 8 and len(record["forecast"]) == 12


def test_gain_in_few_moments_is_refused_even_when_the_average_is_good(tmp_path, monkeypatch):
    actual = {"last_value": 10.0}

    def backtest(method, y, starts, horizon, season, cuts):
        if method == "seasonal_naive":
            raise ValueError("short")
        rows = [actual["last_value"]] * len(cuts) if method == "last_value" else [11.0] * (len(cuts) - 3) + [1.0] * 3
        return np.array([[r] * horizon for r in rows])

    ml = curated(tmp_path, [1000.0 + i for i in range(82)], weeks(82), name="vendas_por_semana")
    ml.init("vendas_por_semana", "total_vendido")
    monkeypatch.setattr(fc, "backtest", backtest)
    record = ml.train()
    assert record["chosen"]["gain_over_baseline"] >= 0.05 and not record["passed"]
    assert record["reasons"] == ["moving_average is better than last_value in 38% of the 8 moments tested; the minimum is 60%"]


def test_weekly_history_needs_fifty_weeks(tmp_path):
    ml = curated(tmp_path, [1000.0 + i for i in range(49)], weeks(49), name="vendas_por_semana")
    ml.init("vendas_por_semana", "total_vendido")
    with pytest.raises(UnsupervisedError, match="at least 50"):
        ml.train()


def test_the_month_closes_at_local_midnight():
    from datetime import datetime, timezone

    moment = datetime(2026, 7, 1, 0, 30, tzinfo=timezone.utc)
    assert serving._local_day(moment.isoformat()) == moment.astimezone().date()
