"""A fact too big for the curated layer still feeds KPIs and charts: whole history per month and category."""

import json
import shutil
import sqlite3

import pytest

from scripts.synapse_lib.analytics.drafts import data_problems, propose
from scripts.synapse_lib.analytics.kpis import CuratedTable, compute_kpi, compute_series, load_policy
from scripts.synapse_lib.analytics.powerbi import dax_measure
from scripts.synapse_lib.data_engineering import serving
from scripts.synapse_lib.data_layers.store import DatasetStore
from tests.test_gold_serving import rows_of, warehouse
from tests.test_header_detail import POLICY, ROOT

NAME = "dw_pedido_itens_resumo"


def served(tmp_path, limit, prepare=None):
    shop, model, target = warehouse(tmp_path, limit=limit, prepare=prepare)
    return serving.serve(tmp_path, POLICY, model, target), shop, target


def test_month_that_does_not_fit_line_by_line_becomes_a_summary_equal_to_the_warehouse(tmp_path):
    receipt, shop, _ = served(tmp_path, 60)
    rows, manifest = rows_of(tmp_path, NAME)
    assert receipt["dataset"] == NAME and receipt["lines_refused"] and receipt["period"]["complete"]
    assert not (tmp_path / "datasets" / "curated" / "dw_pedido_itens").exists()
    assert len(rows) <= 60 and receipt["totals"]["rows"] == 900 and receipt["totals"]["valor"] == 143550.0
    assert receipt["summary"]["left_out"] and "nome_vendedores" in rows[0]  # the smallest dimension enters, the big ones are reported
    with sqlite3.connect(shop.db) as c:
        by_month = dict(c.execute("SELECT substr(p.data_pedido, 1, 7), SUM(i.valor) FROM pedido_itens i JOIN (SELECT DISTINCT * FROM pedidos) p "
                                  "ON p.numero = i.pedido_id GROUP BY 1").fetchall())
    table = CuratedTable(DatasetStore(tmp_path), NAME)
    series = compute_series(table, {"x": "data_pedido", "x_grain": "month", "sort": "natural", "y": {"agg": "sum", "column": "valor"}})
    assert dict(series) == pytest.approx(by_month)
    assert manifest["source"]["summary"] == {"count": "registros", "weights": {"quantidade": "registros", "valor": "registros"}}


def test_count_and_average_are_those_of_the_records_not_of_the_groups(tmp_path):
    served(tmp_path, 60)
    table = CuratedTable(DatasetStore(tmp_path), NAME)
    count = compute_kpi(table, {"id": "n", "title": "N", "measure": {"agg": "count", "weight": "registros"}})
    mean = compute_kpi(table, {"id": "m", "title": "M", "measure": {"agg": "avg", "column": "valor", "weight": "registros"}})
    assert count["value"] == 900 and mean["value"] == pytest.approx(143550 / 900) and count["reconciled"] and mean["reconciled"]
    assert "DIVIDE(SUM(" in dax_measure({"title": "M", "measure": {"agg": "avg", "column": "valor", "weight": "registros"}}, table)
    assert f"SUM('{NAME}'[registros])" in dax_measure({"title": "N", "measure": {"agg": "count", "weight": "registros"}}, table)


def test_records_without_value_do_not_lower_the_average(tmp_path):
    def prepare(shop, model):
        with sqlite3.connect(shop.db) as c:
            c.execute("UPDATE pedido_itens SET valor = NULL WHERE item = 3")

    _, shop, _ = served(tmp_path, 60, prepare)
    with sqlite3.connect(shop.db) as c:
        expected = c.execute("SELECT AVG(valor) FROM pedido_itens").fetchone()[0]
    table = CuratedTable(DatasetStore(tmp_path), NAME)
    weight = table.manifest["source"]["summary"]["weights"]["valor"]
    assert weight == "valor_registros"
    assert compute_kpi(table, {"id": "m", "title": "M", "measure": {"agg": "avg", "column": "valor", "weight": weight}})["value"] == pytest.approx(expected)


def test_draft_reads_the_whole_history_and_carries_the_weight(tmp_path):
    receipt, _, _ = served(tmp_path, 500)  # the latest months fit line by line, the history does not
    assert receipt["dataset"] == "dw_pedido_itens" and receipt["summary"]["records"] == 900
    policy = load_policy(ROOT)
    draft = propose(tmp_path, policy)
    assert draft["datasets"] == [NAME] and "historico" in draft["skipped"]["dw_pedido_itens"]
    table = CuratedTable(DatasetStore(tmp_path), NAME)
    values = {k["measure"]["agg"]: compute_kpi(table, k)["value"] for k in draft["kpis"] if k["measure"].get("column") in (None, "valor")}
    assert values["count"] == 900 and values["sum"] == 143550 and values["avg"] == pytest.approx(159.5)
    assert not any("registros" == k["measure"].get("column") for k in draft["kpis"])
    assert data_problems(tmp_path, policy, {"kpis": draft["kpis"]}, {"charts": draft["charts"]}) == []


def test_count_without_weight_and_maximum_are_refused(tmp_path):
    served(tmp_path, 60)
    kpis = [{"id": "a", "dataset": NAME, "measure": {"agg": "count"}}, {"id": "b", "dataset": NAME, "measure": {"agg": "max", "column": "valor"}},
            {"id": "c", "dataset": NAME, "measure": {"agg": "sum", "column": "valor"}}]
    shutil.copytree(ROOT / "templates" / "analytics", tmp_path / "templates" / "analytics")
    problems = data_problems(tmp_path, load_policy(ROOT), {"kpis": kpis}, {"charts": []})
    assert len(problems) == 2 and '"weight": "registros"' in problems[0] and "max" in problems[1]


def test_summary_is_not_written_while_the_lines_fit(tmp_path):
    receipt, _, _ = served(tmp_path, 200_000)
    assert receipt["summary"] is None and not (tmp_path / "datasets" / "curated" / NAME).exists()
    json.dumps(receipt)
