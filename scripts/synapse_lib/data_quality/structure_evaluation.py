"""Eval for the structural profile: a legacy-like invented SQLite database whose real structure is known.

Traps: keys without constraints, composite and historical grain, a repeated key, a name that
points to the wrong table, a foreign key only in the catalog, a child column with another name
and small sequential ids that match by chance.
"""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector, load_policy as load_access_policy
from scripts.synapse_lib.data_quality.profiler import DataQualityProfiler

TABLES = ["clientes", "produtos", "vendedores", "pedidos", "pedido_itens", "estoque_mensal", "produto_fornecedor", "fornecedores", "visitas", "regioes"]


def build_legacy(path: Path) -> None:
    cities = [("Curitiba", "PR"), ("Londrina", "PR"), ("Joinville", "SC"), ("Santos", "SP"), ("Campinas", "SP")]
    db = sqlite3.connect(path)
    try:
        db.executescript(
            "CREATE TABLE clientes (id_cliente INTEGER, nome TEXT, cidade TEXT, uf TEXT);"
            "CREATE TABLE produtos (cod_produto TEXT, descricao TEXT, preco REAL);"
            "CREATE TABLE vendedores (id INTEGER PRIMARY KEY, nome TEXT);"
            "CREATE TABLE fornecedores (id INTEGER, razao TEXT);"
            "CREATE TABLE regioes (id INTEGER, nome TEXT);"
            "CREATE TABLE pedidos (numero INTEGER, cliente_id INTEGER, responsavel INTEGER REFERENCES vendedores, data_pedido DATE, total REAL, regiao_id INTEGER);"
            "CREATE TABLE pedido_itens (pedido_id INTEGER, item INTEGER, cod_produto TEXT, quantidade INTEGER, valor REAL);"
            "CREATE TABLE estoque_mensal (cod_produto TEXT, mes DATE, saldo REAL);"
            "CREATE TABLE produto_fornecedor (cod_produto TEXT, fornecedor_id INTEGER);"
            "CREATE TABLE visitas (id INTEGER, id_cliente INTEGER, canal TEXT);"
        )
        db.executemany("INSERT INTO clientes VALUES (?,?,?,?)", [(1000 + i, f"Cliente {i}", *cities[i % 5]) for i in range(60)])
        db.executemany("INSERT INTO produtos VALUES (?,?,?)", [(f"P{i:03d}", f"Produto {i}", 5.5 + i) for i in range(30)])
        db.executemany("INSERT INTO vendedores VALUES (?,?)", [(i, f"Vendedor {i}") for i in range(1, 26)])
        db.executemany("INSERT INTO fornecedores VALUES (?,?)", [(700 + i, f"Fornecedor {i}") for i in range(20)])
        db.executemany("INSERT INTO regioes VALUES (?,?)", [(9000 + i, f"Regiao {i}") for i in range(20)])
        orders = [(5000 + i, 1000 + i * 7 % 60, i % 25 + 1, f"2026-{i % 6 + 1:02d}-{i % 27 + 1:02d}", 10.5 * (i % 40 + 1), i % 30 + 1) for i in range(400)]
        db.executemany("INSERT INTO pedidos VALUES (?,?,?,?,?,?)", [*orders, *orders[:3]])  # the order number repeats in three rows
        items = [(5000 + i, n, f"P{(i + n * 11) % 30:03d}", n, 3.25 * n) for i in range(400) for n in range(1, i % 3 + 2)]
        db.executemany("INSERT INTO pedido_itens VALUES (?,?,?,?,?)", items)
        db.executemany("INSERT INTO estoque_mensal VALUES (?,?,?)", [(f"P{p:03d}", f"2026-{m:02d}-01", 100.5 + p % 4) for p in range(30) for m in range(1, 13)])
        db.executemany("INSERT INTO produto_fornecedor VALUES (?,?)", [(f"P{p:03d}", 700 + (p + k * 3) % 20) for p in range(30) for k in range(3)])
        visits = [(i, 1000 + i % 60, ["loja", "site"][i % 2]) for i in range(1, 301)]
        db.executemany("INSERT INTO visitas VALUES (?,?,?)", [*visits, *visits[:3]])  # three repeated rows
        db.commit()
    finally:
        db.close()


def profile_legacy(root: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "data").mkdir()
        build_legacy(work / "data" / "legado.db")
        connector = ReadOnlyConnector({"id": "legado", "engine": "sqlite", "path": "data/legado.db", "allowed_tables": TABLES}, load_access_policy(root), work)
        try:
            return DataQualityProfiler(connector, root).profile_source()
        finally:
            connector.close()


def structure_checks(report: dict[str, Any]) -> dict[str, bool]:
    structure = report["structure"]
    tables = {t["table"]: t for t in structure["tables"]}
    relations = {(r["from"], r["to"]): r for r in structure["relationships"]}
    trusted = {pair for pair, r in relations.items() if r["confidence"] in {"high", "medium"}}

    def grain(name: str) -> set[str]:
        return set(tables[name]["grain"]["columns"])

    return {
        "simple_keys": grain("clientes") == {"id_cliente"} and grain("produtos") == {"cod_produto"} and grain("pedidos") == {"numero"},
        "composite_key": grain("pedido_itens") == {"pedido_id", "item"} and grain("produto_fornecedor") == {"cod_produto", "fornecedor_id"},
        "historical_grain": grain("estoque_mensal") == {"cod_produto", "mes"} and "por mes" in tables["estoque_mensal"]["grain"]["text"],
        "repeated_key_is_reported": tables["visitas"]["near_keys"] == [{"columns": ["id"], "origin": "data", "repeated": 3}]
        and tables["pedidos"]["near_keys"] == [{"columns": ["numero"], "origin": "data", "repeated": 3}],
        "relationships": trusted == {
            ("pedidos.cliente_id", "clientes.id_cliente"), ("pedidos.responsavel", "vendedores.id"), ("pedido_itens.pedido_id", "pedidos.numero"),
            ("pedido_itens.cod_produto", "produtos.cod_produto"), ("estoque_mensal.cod_produto", "produtos.cod_produto"),
            ("produto_fornecedor.cod_produto", "produtos.cod_produto"), ("produto_fornecedor.fornecedor_id", "fornecedores.id"),
            ("visitas.id_cliente", "clientes.id_cliente")},
        "catalog_foreign_key": relations[("pedidos.responsavel", "vendedores.id")]["origin"] == "database",
        "misleading_name_is_rejected": relations[("pedidos.regiao_id", "regioes.id")]["confidence"] == "rejected"
        and not any(r["to"] == "regioes.id" for r in report["catalog"]["relationships"]),
        "cardinality": relations[("pedido_itens.pedido_id", "pedidos.numero")]["cardinality"] == "N:1"
        and relations[("pedido_itens.pedido_id", "pedidos.numero")]["rows_per_parent"] == 2.0,
        "roles": tables["produto_fornecedor"]["role"] == "ponte (N:N)" and tables["pedido_itens"]["role"] == "fato ou evento"
        and tables["pedidos"]["role"] == "fato ou evento" and tables["clientes"]["role"] == "cadastro (dimensao)",
        "hierarchy": {"from": "cidade", "to": "uf", "kind": "hierarchy"} in tables["clientes"]["dependencies"],
        "no_row_values": "Curitiba" not in str(structure) and "P001" not in str(structure),
    }
