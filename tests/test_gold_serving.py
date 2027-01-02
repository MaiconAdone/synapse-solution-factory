"""Gold -> curated: the dataset of the KPIs is the warehouse itself, or it is not released."""

import json
import sqlite3

import pytest

from scripts.synapse_lib.data_engineering import serving
from scripts.synapse_lib.data_engineering.modeling import refine
from scripts.synapse_lib.data_layers.store import DatasetStore
from tests.test_header_detail import POLICY, ROOT, Shop, failed

LAYERS = (ROOT / "config" / "data_layers_policy.json").read_text(encoding="utf-8-sig")


def warehouse(tmp_path, limit=200_000, prepare=None):
    shop = Shop(tmp_path)
    (tmp_path / "config").mkdir()
    layers = json.loads(LAYERS)
    layers["extraction"]["max_rows"] = limit
    (tmp_path / "config" / "data_layers_policy.json").write_text(json.dumps(layers), encoding="utf-8")
    model = shop.model()
    if prepare:
        prepare(shop, model)
    model["status"] = "confirmed"
    target = shop.target()
    result = shop.build(model, target)
    assert result["validation"]["passed"], failed(result)
    return shop, model, target


def rows_of(tmp_path, dataset):
    header, rows, manifest = DatasetStore(tmp_path).read("curated", dataset)
    return [dict(zip(header, row)) for row in rows], manifest


def test_dataset_carries_names_dates_and_the_totals_of_the_warehouse(tmp_path):
    shop, model, target = warehouse(tmp_path)
    receipt = serving.serve(tmp_path, POLICY, model, target)
    rows, manifest = rows_of(tmp_path, "dw_pedido_itens")
    assert receipt["totals"] == {"rows": 900.0, "quantidade": sum(float(r["quantidade"]) for r in rows), "valor": 143550.0}
    assert receipt["period"] == {"since": None, "rows_in_warehouse": 900, "rows_served": 900, "complete": True}
    first = next(r for r in rows if r["pedido_id"] == "5000")
    assert first["data_pedido"] == "2026-06-30" and first["razao_social"] == "Loja 0"
    assert first["nome_vendedores"] == "Vendedor 1" and first["descricao_produtos"].startswith("Produto")  # says whose name it is
    assert manifest["source"]["data_model"] == "erp" and manifest["parents"][0]["layer"] == "raw"
    assert DatasetStore(tmp_path).verify("curated", "dw_pedido_itens")
    assert serving.serve(tmp_path, POLICY, model, target)["version"] == receipt["version"]  # same data, same version


def test_larger_fact_is_served_by_whole_months_and_says_so(tmp_path):
    _, model, target = warehouse(tmp_path, limit=500)
    receipt = serving.serve(tmp_path, POLICY, model, target)
    rows, _ = rows_of(tmp_path, "dw_pedido_itens")
    period = receipt["period"]
    assert not period["complete"] and period["since"].endswith("-01") and period["rows_served"] == len(rows) <= 500 < period["rows_in_warehouse"]
    assert min(r["data_pedido"] for r in rows) >= period["since"]


def test_limit_smaller_than_the_months_is_refused(tmp_path):
    _, model, target = warehouse(tmp_path, limit=2)  # the history has more months than that
    with pytest.raises(ValueError, match="alone passes the limit"):
        serving.serve(tmp_path, POLICY, model, target)


def test_only_an_approved_and_validated_warehouse_is_served(tmp_path):
    _, model, target = warehouse(tmp_path)
    with pytest.raises(ValueError, match="not confirmed"):
        serving.serve(tmp_path, POLICY, {**model, "status": "draft"}, target)
    changed = json.loads(json.dumps(model))
    changed["star"]["grain"] = "outro"
    with pytest.raises(ValueError, match="did not pass"):
        serving.serve(tmp_path, POLICY, changed, target)
    with pytest.raises(ValueError, match="no star schema"):
        serving.serve(tmp_path, POLICY, {**model, "star": None}, target)


def test_dataset_that_does_not_match_the_warehouse_is_not_released(tmp_path, monkeypatch):
    _, model, target = warehouse(tmp_path)
    monkeypatch.setattr(serving, "flat_select", lambda *a: ((r := original(*a))[0], r[1] + ' WHERE f."valor" > 20'))
    with pytest.raises(ValueError, match="not released"):
        serving.serve(tmp_path, POLICY, model, target)
    assert not (tmp_path / "datasets" / "curated").exists() and not serving.receipt_path(tmp_path, POLICY, "erp").exists()


original = serving.flat_select


def test_deleted_rows_of_an_incremental_fact_stay_out(tmp_path):
    def prepare(shop, model):
        with sqlite3.connect(shop.db) as c:
            c.execute("DELETE FROM pedidos WHERE rowid > 300")
        refine(model, load=["pedido_itens=cdc,key=pedido_id+item"])

    shop, model, target = warehouse(tmp_path, prepare=prepare)
    with sqlite3.connect(shop.db) as c:
        c.execute("DELETE FROM pedido_itens WHERE pedido_id = 5000")
    assert shop.build(model, target)["validation"]["passed"]
    receipt = serving.serve(tmp_path, POLICY, model, target)
    assert receipt["totals"]["rows"] == 897 and not any(r["pedido_id"] == "5000" for r in rows_of(tmp_path, "dw_pedido_itens")[0])
