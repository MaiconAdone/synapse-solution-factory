"""An approved forecast is compared with what happened; the routine alerts once and stops at the approval."""

import json
from datetime import date

import pytest

from scripts import synapse_ops
from scripts.synapse_lib.analytics import AnalyticsProject, ml_segments
from scripts.synapse_lib.analytics.ml_segments import expired_forecast
from scripts.synapse_lib.data_layers.store import DatasetStore
from scripts.synapse_lib.ml_workflow import MlError, MlProject
from scripts.synapse_lib.ml_workflow.forecast_tracking import period_end
from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError
from scripts.synapse_lib.operations import DataOpsMonitor, follow_up, load_policy
from tests.test_header_detail import ROOT
from tests.test_sales_forecast import curated, growing, weeks


def add(root, sales, name="vendas_por_mes"):
    DatasetStore(root).write_rows("curated", name, ["periodo", "total_vendido"], [[f"{2022 + i // 12}-{i % 12 + 1:02d}", v] for i, v in enumerate(sales)])


def approved(tmp_path, **owner):
    sales = growing(48)
    ml = curated(tmp_path, sales)
    ml.init("vendas_por_mes", "total_vendido", task="previsao")
    spec = {**ml.spec(), **owner}
    ml.spec_path.write_text(json.dumps(spec), encoding="utf-8")
    ahead = [f["value"] for f in ml.train()["forecast"]]
    ml.confirm("Teste")
    return ml, sales, ahead


def kinds(result, key="alerts"):
    return [a["kind"] for a in result[key]]


def test_period_ends():
    assert (period_end("2026-02"), period_end("2026-12")) == (date(2026, 2, 28), date(2026, 12, 31))
    assert period_end("2026-06-01") == date(2026, 6, 7)  # a Monday that is also the first of the month is still a week


def test_forecast_is_current_until_its_first_month_closes(tmp_path):
    ml, sales, ahead = approved(tmp_path)
    fresh = ml.track(date(2026, 1, 20))
    assert fresh["status"] == "current" and fresh["checks"] == [] and fresh["alerts"] == [] and fresh["valid_until"] == "2026-02-10"
    assert kinds(ml.track(date(2026, 2, 11))) == ["forecast_expired"]  # nobody published January
    add(tmp_path, [*sales, ahead[0] * 1.02])
    closed = ml.track(date(2026, 2, 1))
    assert closed["status"] == "expired" and closed["checks"][0] == {**closed["checks"][0], "period": "2026-01", "inside": True, "periods_ahead": 1}
    assert closed["checks"][0]["error"] == pytest.approx(0.02 / 1.02, abs=1e-3)


def test_one_miss_is_silent_and_two_in_a_row_alert(tmp_path):
    ml, sales, ahead = approved(tmp_path)
    add(tmp_path, [*sales, ahead[0] * 0.4])
    assert kinds(ml.track(date(2026, 2, 1))) == ["forecast_expired"]
    add(tmp_path, [*sales, ahead[0] * 0.4, ahead[1], ahead[2] * 0.4])
    assert "forecast_outside_range" not in kinds(ml.track(date(2026, 4, 1)))
    add(tmp_path, [*sales, ahead[0], ahead[1] * 0.4, ahead[2] * 0.4])
    found = ml.track(date(2026, 4, 1))
    assert found["alerts"][0]["kind"] == "forecast_outside_range" and "2026-02, 2026-03" in found["alerts"][0]["detail"]


def test_error_above_the_limit_of_the_owner(tmp_path):
    ml, sales, ahead = approved(tmp_path, acceptable_error=0.02)
    add(tmp_path, [*sales, ahead[0] * 1.04])
    assert "forecast_error_above_limit" not in kinds(ml.track(date(2026, 2, 1)))  # one month is not an average
    add(tmp_path, [*sales, ahead[0] * 1.04, ahead[1] * 1.04])
    assert "forecast_error_above_limit" in kinds(ml.track(date(2026, 3, 1)))


def test_limit_does_not_void_the_approval_but_must_be_a_fraction(tmp_path):
    ml, _, _ = approved(tmp_path)
    ml.spec_path.write_text(json.dumps({**ml.spec(), "acceptable_error": 0.1}), encoding="utf-8")
    assert ml.approval() is not None and ml.track()["acceptable_error"] == 0.1
    ml.spec_path.write_text(json.dumps({**ml.spec(), "acceptable_error": 15}), encoding="utf-8")
    with pytest.raises(UnsupervisedError, match="0.15 means 15%"):
        ml.confirm("Teste")


def test_most_recent_forecast_answers_for_the_month(tmp_path):
    ml, sales, ahead = approved(tmp_path)
    add(tmp_path, [*sales, ahead[0]])
    newer = ml.train()["forecast"]
    ml.confirm("Teste")
    add(tmp_path, [*sales, ahead[0], newer[0]["value"]])
    checks = ml.track(date(2026, 3, 1))["checks"]
    assert [(c["period"], c["periods_ahead"]) for c in checks] == [("2026-01", 1), ("2026-02", 1)]
    assert checks[1]["forecast"] == newer[0]["value"]


def test_month_without_sales_has_no_percentage(tmp_path):
    ml, sales, _ = approved(tmp_path)
    add(tmp_path, [*sales, 0])
    report = ml.track(date(2026, 2, 1))
    assert report["checks"][0]["error"] is None and report["average_error"] is None
    assert ml.write_checks(ml.spec(), report["checks"]) == "vendas_por_mes_forecast_check"


def test_routine_waits_for_the_month_and_prepares_without_approving(tmp_path):
    ml, sales, ahead = approved(tmp_path)
    calls = []

    def refresh(dataset):
        calls.append(dataset)
        add(tmp_path, [*sales, ahead[0]])
        return dataset

    assert follow_up(tmp_path, refresh, today=date(2026, 1, 31))["status"] == "current" and calls == []
    first = follow_up(tmp_path, refresh, today=date(2026, 2, 1))
    assert calls == ["vendas_por_mes"] and first["status"] == "awaiting_approval" and kinds(first, "new_alerts") == ["forecast_expired"]
    assert first["prepared"]["passed"] and first["prepared"]["forecast"][0]["period"] == "2026-02" and "confirm --approver" in first["prepared"]["next"]
    assert ml.approval() is None and len(ml.forecast_history(ml.spec())) == 1
    second = follow_up(tmp_path, refresh, today=date(2026, 2, 2))
    assert second["new_alerts"] == [] and calls == ["vendas_por_mes"]  # February is still open
    ml.confirm("Teste")
    assert follow_up(tmp_path, refresh, today=date(2026, 2, 3))["status"] == "current"


def test_routine_goes_on_when_the_warehouse_does_not_answer(tmp_path):
    approved(tmp_path)

    def broken(_):
        raise ConnectionError("server 10.0.0.1 refused user sa")

    result = follow_up(tmp_path, broken, today=date(2026, 2, 1))
    assert kinds(result, "new_alerts") == ["forecast_refresh_failed"] and "10.0.0.1" not in json.dumps(result)


def test_routine_says_when_the_weekly_series_became_monthly(tmp_path):
    approved(tmp_path)
    result = follow_up(tmp_path, lambda _: "outra_por_mes", today=date(2026, 2, 1))
    assert kinds(result, "new_alerts") == ["forecast_series_changed"]


def test_refused_forecast_is_an_alert_and_the_old_one_stays(tmp_path, monkeypatch):
    ml, sales, ahead = approved(tmp_path)
    add(tmp_path, [*sales, ahead[0]])
    real = MlProject.train

    def refused(self):
        return {**real(self), "passed": False, "reasons": ["no gain"]}

    monkeypatch.setattr(MlProject, "train", refused)
    result = follow_up(tmp_path, lambda d: d, today=date(2026, 2, 1))
    assert kinds(result, "new_alerts") == ["forecast_expired", "forecast_refused"] and result["status"] == "expired" and result["prepared"]["next"] is None


def test_projects_without_an_approved_forecast_are_left_alone(tmp_path):
    ml = curated(tmp_path, growing(48))
    assert follow_up(tmp_path, lambda d: d) is None
    ml.init("vendas_por_mes", "total_vendido", task="previsao")
    assert follow_up(tmp_path, lambda d: d)["status"] == "no_approved_forecast" and not ml.evaluation_path.exists()


def test_weekly_forecast_is_followed_by_week(tmp_path):
    values = [round(50_000 * 1.01 ** i, 2) for i in range(82)]
    ml = curated(tmp_path, values, weeks(82), name="vendas_por_semana")
    ml.init("vendas_por_semana", "total_vendido")
    ahead = ml.train()["forecast"]
    ml.confirm("Teste")
    assert ahead[0]["period"] == "2026-12-28" and ml.track(date(2027, 1, 3))["valid_until"] == "2027-01-08"
    assert follow_up(tmp_path, lambda d: pytest.fail("the week is open"), today=date(2027, 1, 3))["status"] == "current"


# --- dashboard ---------------------------------------------------------------------------------------------------
def test_dashboard_warns_about_the_expired_forecast_and_shows_the_hits(tmp_path, monkeypatch):
    monkeypatch.setattr(ml_segments, "date", type("Day", (date,), {"today": classmethod(lambda cls: date(2026, 3, 1))}))
    ml, sales, ahead = approved(tmp_path)
    exported = ml.export()
    assert exported["checks_dataset"] is None
    store = DatasetStore(tmp_path)
    assert expired_forecast(store, exported["dataset"], date(2026, 1, 20)) is None
    assert "sem vendas novas desde 2025-12" in expired_forecast(store, exported["dataset"], date(2026, 3, 1))
    AnalyticsProject(tmp_path).confirm("Teste")
    add(tmp_path, [*sales, ahead[0] * 1.02, ahead[1] * 0.3])
    result = follow_up(tmp_path, lambda d: d, lambda: AnalyticsProject(tmp_path).render(), today=date(2026, 3, 1))
    page = (tmp_path / "artifacts" / "analytics" / "dashboard.html").read_text(encoding="utf-8")
    assert result["dashboard"] == "updated" and "Previsao vencida: 2026-02 ja fechou" in page
    assert AnalyticsProject(tmp_path).approved()  # the warning does not touch what the owner approved

    ml.confirm("Teste")
    again = ml.export()
    assert again["checks_dataset"] == "vendas_por_mes_forecast_check" and len(again["analytics"]["added_kpis"]) == 2
    AnalyticsProject(tmp_path).confirm("Teste")
    AnalyticsProject(tmp_path).render()
    page = (tmp_path / "artifacts" / "analytics" / "dashboard.html").read_text(encoding="utf-8")
    assert "Previsao vencida" not in page and "Previsto e vendido em cada periodo fechado" in page and "#b45309'/>" in page and "50,0%" in page


# --- daily routine -------------------------------------------------------------------------------------------------
def test_monitor_records_the_alerts_and_opens_a_case_for_serious_ones(tmp_path):
    cases = []
    monitor = DataOpsMonitor(tmp_path, lambda s: {}, load_policy(ROOT), capture=cases.append)
    status = monitor.run([], forecast={"status": "expired", "dataset": "v", "new_alerts": [
        {"kind": "forecast_expired", "period": "p", "detail": "d"}, {"kind": "forecast_outside_range", "period": "p", "detail": "d"}]})
    assert [a["severity"] for a in status["alerts"]] == ["medium", "high"] and len(cases) == 1 and status["passed"] and status["forecast"]["status"] == "expired"


def test_every_alert_has_a_severity():
    severities = load_policy(ROOT)["alert_severity"]
    for file in ("ml_workflow/forecast_tracking.py", "operations/forecast_followup.py"):
        text = (ROOT / "scripts" / "synapse_lib" / file).read_text(encoding="utf-8")
        for kind in {part.split('"')[0] for part in text.split('"forecast_')[1:]} - {"made_with_sales_until"}:
            assert f"forecast_{kind}" in severities, kind


def test_ci_and_loads_do_not_train(tmp_path, monkeypatch):
    approved(tmp_path)
    monkeypatch.setattr(synapse_ops, "ROOT", tmp_path)
    monkeypatch.setattr(synapse_ops, "follow_up", lambda *a: {"ran": True})
    policy = load_policy(ROOT)
    assert synapse_ops.forecast_step("ci", policy) is None and synapse_ops.forecast_step("on_load", policy) is None
    assert synapse_ops.forecast_step("scheduled", policy) == {"ran": True}


def test_confirm_is_still_the_only_way_in(tmp_path):
    ml, sales, ahead = approved(tmp_path)
    add(tmp_path, [*sales, ahead[0]])
    follow_up(tmp_path, lambda d: d, today=date(2026, 2, 1))
    with pytest.raises(MlError, match="owner's approval"):
        ml.export()
