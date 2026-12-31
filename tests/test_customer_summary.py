"""Warehouse -> one row per customer -> segmentation, and the names that decide what a model may use."""

import json
import sqlite3

import pytest

from scripts.synapse_lib.analytics.drafts import propose
from scripts.synapse_lib.column_names import is_sensitive
from scripts.synapse_lib.crews.ml import default_params
from scripts.synapse_lib.data_engineering import serving
from scripts.synapse_lib.data_engineering.customer_summary import FEATURES, choose
from scripts.synapse_lib.data_engineering.modeling import refine
from scripts.synapse_lib.ml_workflow import MlProject
from tests.test_gold_serving import rows_of, warehouse
from tests.test_header_detail import POLICY, ROOT

ML = json.loads((ROOT / "config" / "ml_policy.json").read_text(encoding="utf-8-sig"))
RULES = POLICY["customer_summary"]
NAME = "dw_pedido_itens_por_cliente"


@pytest.mark.parametrize("name", ["idade", "Idade_Cliente", "idadeCliente", "sexo", "raça", "dt_nascimento", "datanascimento", "cpf_cliente", "customer_age", "gênero"])
def test_personal_columns_are_found(name):
    assert is_sensitive(name, ML["data"]["sensitive_column_patterns"])


@pytest.mark.parametrize("name", ["cidade", "quantidade", "unidade", "modalidade", "validade", "percentage", "duração", "operacao", "agencia", "trace_id"])
def test_ordinary_columns_are_not_personal(name):
    assert not is_sensitive(name, ML["data"]["sensitive_column_patterns"])


def test_one_row_per_customer_with_the_numbers_of_the_source(tmp_path):
    shop, model, target = warehouse(tmp_path)
    info = serving.serve(tmp_path, POLICY, model, target)["customers"]
    rows, manifest = rows_of(tmp_path, NAME)
    assert info["dataset"] == NAME and info["customers"] == len(rows) == 60 and info["orders_by"] == "pedido_id" and info["last_sale"] == "2026-06-30"
    with sqlite3.connect(shop.db) as c:
        truth = {str(k): v for k, *v in c.execute(
            "SELECT p.cliente_id, SUM(i.valor), COUNT(DISTINCT p.numero), CAST(julianday('2026-06-30') - julianday(MAX(p.data_pedido)) AS INTEGER) "
            "FROM pedido_itens i JOIN (SELECT DISTINCT * FROM pedidos) p ON p.numero = i.pedido_id GROUP BY p.cliente_id")}
    for row in rows:
        total, orders, days = truth[row["cliente_id"]]
        assert [float(row[f]) for f in FEATURES] == pytest.approx([total, orders, total / orders, days], abs=1e-5)
    assert rows[0]["razao_social"] == "Loja 0" and manifest["source"]["behavior"]["entity"] == "customer"


def test_the_summary_covers_the_whole_history_when_sales_are_cut(tmp_path):
    _, model, target = warehouse(tmp_path, limit=500)
    receipt = serving.serve(tmp_path, POLICY, model, target)
    assert not receipt["period"]["complete"] and receipt["customers"]["total"] == 143550.0


def test_sales_without_customer_are_reported_and_stay_out(tmp_path):
    def prepare(shop, model):
        with sqlite3.connect(shop.db) as c:
            c.execute("UPDATE pedidos SET cliente_id = NULL WHERE numero = 5010")

    _, model, target = warehouse(tmp_path, prepare=prepare)
    info = serving.serve(tmp_path, POLICY, model, target)["customers"]
    assert info["without_customer"] == {"rows": 3, "total": 60.0} and info["total"] == 143490.0


def test_customer_with_history_is_one_row_with_the_current_data(tmp_path):
    shop, model, target = warehouse(tmp_path, prepare=lambda shop, model: refine(model, scd2=["dim_clientes"]))
    with sqlite3.connect(shop.db) as c:
        c.execute("UPDATE clientes SET cidade = 'Nova' WHERE cod_cliente = 1000")
    assert shop.build(model, target)["validation"]["passed"]
    serving.serve(tmp_path, POLICY, model, target)
    rows = [r for r in rows_of(tmp_path, NAME)[0] if r["cliente_id"] == "1000"]
    assert len(rows) == 1 and rows[0]["cidade"] == "Nova"


@pytest.mark.parametrize(("change", "why"), [
    (lambda s: s["dimensions"].remove(next(d for d in s["dimensions"] if d["name"] == "dim_clientes")), "cliente"),
    (lambda s: s["fact"].update(date=None), "data"),
    (lambda s: s["fact"].update(measures=["quantidade", "valor_unitario"]), "valor"),
])
def test_no_summary_without_customer_date_or_sales_and_the_reason_is_given(tmp_path, change, why):
    _, model, _ = warehouse(tmp_path)
    change(model["star"])
    chosen, reason = choose(model, RULES)
    assert chosen is None and why in reason


def test_segmentation_uses_the_customers_and_only_their_behavior(tmp_path):
    _, model, target = warehouse(tmp_path)
    serving.serve(tmp_path, POLICY, model, target)
    for name in ("ml_policy.json", "solution_recommendation_policy.json"):
        (tmp_path / "config" / name).write_text((ROOT / "config" / name).read_text(encoding="utf-8-sig"), encoding="utf-8")
    assert default_params(tmp_path, {"task": "clustering"})["dataset"] == NAME
    assert default_params(tmp_path, {"task": "association"})["dataset"] == "dw_pedido_itens"
    ml = MlProject(tmp_path)
    draft = ml.init(NAME, "", task="clustering")
    assert draft["features"] == FEATURES and draft["categorical_features"] == [] and ml.spec()["id_column"] == "cliente_id"
    items = ml.init("dw_pedido_itens", "", task="anomaly", force=True)
    assert items["features"] == ["quantidade", "valor"] and "responsavel" in items["excluded"]  # seller 7 is a name, not a quantity


def test_kpi_draft_does_not_count_the_sales_twice(tmp_path):
    _, model, target = warehouse(tmp_path)
    serving.serve(tmp_path, POLICY, model, target)
    policy = json.loads((ROOT / "config" / "analytics_policy.json").read_text(encoding="utf-8-sig"))
    draft = propose(tmp_path, policy)
    assert draft["datasets"] == ["dw_pedido_itens"] and "segmentacao" in draft["skipped"][NAME]
