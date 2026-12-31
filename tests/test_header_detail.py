"""Header and detail (order and items): the fact stays at the item and reaches customer, seller and date of the order."""

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector, load_policy as load_access_policy
from scripts.synapse_lib.data_engineering.design import propose_model, validate_model
from scripts.synapse_lib.data_engineering.modeling import refine
from scripts.synapse_lib.data_engineering.service import build_and_validate, plan
from scripts.synapse_lib.data_engineering.target import Target, load_policy
from scripts.synapse_lib.data_quality.profiler import DataQualityProfiler

ROOT = Path(__file__).resolve().parents[1]
POLICY = load_policy(ROOT)
QUALITY = json.loads((ROOT / "config/data_quality_policy.json").read_text(encoding="utf-8-sig"))
HINTS = json.loads((ROOT / "config/solution_recommendation_policy.json").read_text(encoding="utf-8-sig"))["id_name_hints"]
NOW = datetime(2026, 7, 1, tzinfo=timezone.utc)
SOURCE = {"id": "erp", "engine": "sqlite", "path": "data/erp.db", "allowed_tables": ["clientes", "vendedores", "produtos", "pedidos", "pedido_itens"]}


class Shop:
    def __init__(self, work: Path, item_dates: bool = False) -> None:
        self.work, self.db = work, work / "data" / "erp.db"
        self.db.parent.mkdir(parents=True)
        day = [(date(2026, 6, 30) - timedelta(days=i % 90)).isoformat() for i in range(300)]
        extra = ", data_entrega DATE" if item_dates else ""
        with sqlite3.connect(self.db) as c:
            c.executescript("CREATE TABLE clientes (cod_cliente INTEGER, razao_social TEXT, cidade TEXT); CREATE TABLE vendedores (id INTEGER PRIMARY KEY, nome TEXT);"
                            "CREATE TABLE produtos (cod_produto TEXT, descricao TEXT);"
                            "CREATE TABLE pedidos (numero INTEGER, cliente_id INTEGER, responsavel INTEGER REFERENCES vendedores, data_pedido DATE, valor_total REAL);"
                            f"CREATE TABLE pedido_itens (pedido_id INTEGER, item INTEGER, cod_produto TEXT, quantidade INTEGER, valor REAL{extra})")
            c.executemany("INSERT INTO clientes VALUES (?,?,?)", [(1000 + i, f"Loja {i}", f"Cidade {i % 6}") for i in range(60)])
            c.executemany("INSERT INTO vendedores VALUES (?,?)", [(i, f"Vendedor {i}") for i in range(1, 13)])
            c.executemany("INSERT INTO produtos VALUES (?,?)", [(f"P{i:03d}", f"Produto {i}") for i in range(40)])
            orders = [(5000 + i, 1000 + i % 60, i % 12 + 1, day[i], 30.0 + 3 * i) for i in range(300)]
            c.executemany("INSERT INTO pedidos VALUES (?,?,?,?,?)", [*orders, *orders[:3]])
            items = [(5000 + i, k, f"P{(i * 3 + k) % 40:03d}", k + i % 7, 10.0 + i) for i in range(300) for k in (1, 2, 3)]
            c.executemany(f"INSERT INTO pedido_itens VALUES (?,?,?,?,?{',?' if item_dates else ''})", [(*r, day[r[0] - 5000]) if item_dates else r for r in items])

    def open(self) -> ReadOnlyConnector:
        return ReadOnlyConnector(SOURCE, load_access_policy(ROOT), self.work)

    def model(self) -> dict:
        connector = self.open()
        report = DataQualityProfiler(connector, ROOT, now=NOW).profile_source()
        connector.close()
        return propose_model("erp", SOURCE, "dw", report, POLICY, HINTS)

    def target(self) -> Target:
        return Target({"id": "dw", "engine": "sqlite", "path": "dw/dw.db"}, self.work, "erp", "dev", POLICY, environ={})

    def build(self, model: dict, target: Target) -> dict:
        return build_and_validate(self.work, POLICY, QUALITY, model, target, self.open, now=NOW)


def by_customer(target: Target) -> dict:
    rows = target.query(f'SELECT d."razao_social", SUM(f."valor") FROM {target.q("gold", "fact_pedido_itens")} f '
                        f'JOIN {target.q("gold", "dim_clientes")} d ON d."cliente_id_key" = f."cliente_id_key" GROUP BY d."razao_social"')
    return {name: round(value, 2) for name, value in rows}


def source_by_customer(shop: Shop) -> dict:
    with sqlite3.connect(shop.db) as c:
        rows = c.execute("SELECT c.razao_social, SUM(i.valor) FROM pedido_itens i JOIN (SELECT DISTINCT * FROM pedidos) p ON p.numero = i.pedido_id "
                         "JOIN clientes c ON c.cod_cliente = p.cliente_id GROUP BY c.razao_social").fetchall()
    return {name: round(value, 2) for name, value in rows}


def failed(result: dict) -> list:
    return [(g["gate"], g["detail"]) for g in result["validation"]["gates"] if not g["passed"]] or result["run"].get("error")


def test_item_fact_reaches_customer_seller_and_date_of_the_order(tmp_path):
    shop = Shop(tmp_path)
    model = shop.model()
    fact, dims = model["star"]["fact"], {d["name"]: d for d in model["star"]["dimensions"]}
    assert {k: fact["header"][k] for k in ("table", "column", "key")} == {"table": "pedidos", "column": "pedido_id", "key": "numero"}
    assert "valor_total stay in silver" in fact["header"]["reason"] and "valor_total" not in fact["measures"]
    assert (fact["date"], fact["date_via"]) == ("data_pedido", "pedidos") and model["star"]["date_dimension"]
    assert dims["dim_clientes"]["via"] == dims["dim_vendedores"]["via"] == "pedidos" and "via" not in dims["dim_produtos"]
    assert "dim_item" not in dims  # the line number is part of the key, not a category
    assert validate_model(model) == []
    target = shop.target()
    result = shop.build(model, target)
    assert result["validation"]["passed"], failed(result)
    assert target.query(f'SELECT COUNT(*), SUM("valor") FROM {target.q("gold", "fact_pedido_itens")}')[0] == (900, 143550.0)  # the 3 repeated orders do not multiply items
    assert by_customer(target) == source_by_customer(shop)
    assert target.query(f'SELECT COUNT(*) FROM {target.q("gold", "fact_pedido_itens")} WHERE "date_key" = -1')[0][0] == 0
    assert all(s["guard"] == "ok" for s in plan(POLICY, model, "sqlserver", "dev", 1000)["statements"])


def test_items_with_their_own_date_keep_it(tmp_path):
    fact = Shop(tmp_path, item_dates=True).model()["star"]["fact"]
    assert fact["date"] == "data_entrega" and "date_via" not in fact and fact["header"]["table"] == "pedidos"


@pytest.mark.parametrize("header_load", ["pedidos=cdc,key=numero", None])
def test_changed_order_moves_its_items_in_an_incremental_fact(tmp_path, header_load):
    shop = Shop(tmp_path)
    with sqlite3.connect(shop.db) as c:  # incremental loads need one row per key
        c.execute("DELETE FROM pedidos WHERE rowid > 300")
    model = shop.model()
    refine(model, load=["pedido_itens=cdc,key=pedido_id+item", *([header_load] if header_load else [])])
    assert validate_model(model) == []
    target = shop.target()
    first = shop.build(model, target)
    assert first["validation"]["passed"], failed(first)
    with sqlite3.connect(shop.db) as c:
        c.execute("UPDATE pedidos SET cliente_id = 1059 WHERE numero = 5000")
    second = shop.build(model, target)
    assert second["validation"]["passed"], failed(second)
    assert by_customer(target) == source_by_customer(shop)
    assert target.query(f'SELECT COUNT(*) FROM {target.q("gold", "fact_pedido_itens")}')[0][0] == 900


def test_header_without_an_enforced_key_is_refused(tmp_path):
    model = Shop(tmp_path).model()
    next(t for t in model["tables"] if t["name"] == "pedidos").pop("unique_key")
    assert any("its key must be numero" in p for p in validate_model(model))
    model["star"]["fact"].pop("header")
    assert any("through a header the fact does not have" in p for p in validate_model(model))


def test_statements_with_parameters_have_no_stray_percent(tmp_path):
    from types import SimpleNamespace

    from scripts.synapse_lib.data_engineering.dialects import DIALECTS
    from scripts.synapse_lib.data_engineering.gold import gold_objects

    model = Shop(tmp_path).model()
    refine(model, load=["pedido_itens=cdc,key=pedido_id+item"])
    for engine in ("mysql", "postgresql"):  # these drivers format the SQL text when there are parameters
        dialect = DIALECTS[engine]()
        names = SimpleNamespace(dialect=dialect, q=lambda layer, table, d=dialect: d.qualify(layer, table))
        upsert = next(o["upsert"] for o in gold_objects(names, model, NOW) if o.get("upsert"))
        for sql in (upsert["select_run"], upsert["keys_run"]):
            assert sql.count("%") == sql.count("%s") == upsert["params"]
