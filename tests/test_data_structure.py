"""Structural profile of the client database: keys, grain and relationships proved by the values."""

import json
import sqlite3
from pathlib import Path

import pytest

from scripts.synapse_lib.connectors import ReadOnlyConnector, load_policy
from scripts.synapse_lib.crews import data_engineering as crew
from scripts.synapse_lib.data_engineering.design import propose_model
from scripts.synapse_lib.data_quality import DataQualityProfiler, render_markdown
from scripts.synapse_lib.data_quality.structure import tokens
from scripts.synapse_lib.data_quality.structure_evaluation import profile_legacy, structure_checks

ROOT = Path(__file__).resolve().parents[1]
ACCESS = load_policy(ROOT)
DE_POLICY = json.loads((ROOT / "config/data_engineering_policy.json").read_text(encoding="utf-8-sig"))


def profile(tmp_path, script, tables, fill=(), limits=None, **source):
    (tmp_path / "data").mkdir(exist_ok=True)
    db = sqlite3.connect(tmp_path / "data" / "x.db")
    db.executescript(script)
    for sql, rows in fill:
        db.executemany(sql, rows)
    db.commit()
    db.close()
    config = {"id": "x", "engine": "sqlite", "path": "data/x.db", "allowed_tables": tables, **source}
    connector = ReadOnlyConnector(config, ACCESS, tmp_path)
    profiler = DataQualityProfiler(connector, ROOT)
    profiler.policy["structure"].update(limits or {})
    try:
        return profiler.profile_source(), config
    finally:
        connector.close()


@pytest.fixture(scope="module")
def legacy():
    return profile_legacy(ROOT)


def test_known_structure_of_the_legacy_database_is_found(legacy):
    checks = structure_checks(legacy)
    assert all(checks.values()), [name for name, ok in checks.items() if not ok]


def test_report_and_crew_show_grain_proof_and_what_was_discarded(legacy, tmp_path):
    text = render_markdown(legacy)
    assert "## Estrutura do banco" in text and "uma linha por pedido_id + item" in text and "cidade determina uf" in text
    folder = tmp_path / "artifacts" / "data_quality" / "legado" / "1"
    folder.mkdir(parents=True)
    (folder / "quality_report.json").write_text(json.dumps(legacy), encoding="utf-8")
    workspace = crew.Workspace(tmp_path, {"source": "legado"})
    assert workspace.evidence("structure_profile")
    grain = crew.analyse("structure", workspace)
    assert any("visitas" in d and "3 linhas repetidas" in d for d in grain["decisions"])
    links = "\n".join(crew.analyse("relationships", workspace)["summary"])
    assert "100.0% dos valores existem no pai, N:1" in links and "descartado: pedidos.regiao_id" in links


def test_old_reports_are_profiled_again(tmp_path):
    folder = tmp_path / "artifacts" / "data_quality" / "legado" / "1"
    folder.mkdir(parents=True)
    (folder / "quality_report.json").write_text(json.dumps({"tables": []}), encoding="utf-8")
    workspace = crew.Workspace(tmp_path, {"source": "legado"})
    assert workspace.evidence("quality_report") and not workspace.evidence("structure_profile")
    assert "Sem perfil" in crew.analyse("structure", workspace)["summary"][0]


SNAPSHOT = [(c, f"2026-{m:02d}-01", 10.5 * c, ["a", "b", "c"][c % 3]) for c in range(1, 31) for m in range(1, 7)]


def test_database_composite_key_is_not_a_duplicated_key_and_reaches_the_model(tmp_path):
    report, source = profile(tmp_path, "CREATE TABLE clientes (id INTEGER, mes DATE, saldo REAL, faixa TEXT, PRIMARY KEY (id, mes))", ["clientes"],
                             [("INSERT INTO clientes VALUES (?,?,?,?)", SNAPSHOT)])
    assert not any(i["code"] == "key_duplicated" for t in report["tables"] for i in t["issues"])
    model = propose_model("p", source, "dw", report, DE_POLICY, ["id"])
    assert model["tables"][0]["unique_key"] == {"columns": ["id", "mes"], "reason": "primary key of the source database"}
    assert model["star"]["grain"].startswith("uma linha por id + mes (historico: repete por mes)")


def test_history_without_a_declared_key_does_not_block_the_load(tmp_path):
    report, source = profile(tmp_path, "CREATE TABLE clientes (id INTEGER, mes DATE, saldo REAL, faixa TEXT)", ["clientes"],
                             [("INSERT INTO clientes VALUES (?,?,?,?)", SNAPSHOT)])
    key = propose_model("p", source, "dw", report, DE_POLICY, ["id"])["tables"][0]["unique_key"]
    assert key["columns"] == ["id", "mes"] and "confirm the grain" in key["reason"]


def test_declared_composite_key_that_repeats_is_critical(tmp_path):
    report, _ = profile(tmp_path, "CREATE TABLE clientes (id INTEGER, mes DATE, saldo REAL, faixa TEXT)", ["clientes"],
                        [("INSERT INTO clientes VALUES (?,?,?,?)", [*SNAPSHOT, SNAPSHOT[0]])], primary_keys={"clientes": ["id", "mes"]})
    found = [i for t in report["tables"] for i in t["issues"] if i["code"] == "key_duplicated"]
    assert len(found) == 1 and found[0]["severity"] == "critical" and "1 rows repeat the key id + mes" in found[0]["detail"]


def test_matches_only_by_value_are_shown_but_never_used(tmp_path):
    report, _ = profile(tmp_path, "CREATE TABLE lojas (id INTEGER, nome TEXT); CREATE TABLE vendas (id INTEGER, cod_origem INTEGER, valor REAL)", ["lojas", "vendas"],
                        [("INSERT INTO lojas VALUES (?,?)", [(i, f"L{i}") for i in range(1, 41)]),
                         ("INSERT INTO vendas VALUES (?,?,?)", [(i, i % 30 + 1, 1.5 * i) for i in range(1, 201)])])
    relation = next(r for r in report["structure"]["relationships"] if r["from"] == "vendas.cod_origem")
    assert relation["confidence"] == "low" and relation["origin"] == "values_only"
    assert report["catalog"]["relationships"] == [] and report["structure"]["declare"]["relationships"] == []


def test_query_limit_and_refused_checks_are_reported(tmp_path, monkeypatch):
    script = "CREATE TABLE clientes (id INTEGER, nome TEXT); CREATE TABLE pedidos (id INTEGER, cliente_id INTEGER, total REAL)"
    fill = [("INSERT INTO clientes VALUES (?,?)", [(i, f"C{i}") for i in range(1, 41)]), ("INSERT INTO pedidos VALUES (?,?,?)", [(i, i % 40 + 1, 1.5 * i) for i in range(1, 121)])]
    report, _ = profile(tmp_path, script, ["clientes", "pedidos"], fill, limits={"max_queries": 0})
    relation = report["structure"]["relationships"][0]
    assert relation["confidence"] == "unverified" and "limite de 0 consultas" in report["structure"]["notes"][0]
    assert report["catalog"]["relationships"][0]["origin"] == "inferred"  # not disproved: stays as before

    original = ReadOnlyConnector.run_query

    def refuse(self, sql, *args, **kwargs):
        if "EXISTS" in sql:
            raise TimeoutError("statement timeout")
        return original(self, sql, *args, **kwargs)

    monkeypatch.setattr(ReadOnlyConnector, "run_query", refuse)
    other = tmp_path / "b"
    other.mkdir()
    report, _ = profile(other, script, ["clientes", "pedidos"], fill)
    assert any("TimeoutError" in note for note in report["structure"]["notes"]) and report["tables"]


def test_catalog_constraints_respect_the_allowlist(tmp_path):
    script = ("CREATE TABLE pais (id INTEGER PRIMARY KEY); CREATE TABLE segredo (id INTEGER PRIMARY KEY);"
              "CREATE TABLE filhos (id INTEGER PRIMARY KEY, pai INTEGER REFERENCES pais, codigo TEXT UNIQUE, a INTEGER, b INTEGER, FOREIGN KEY (a, b) REFERENCES pais (id, id))")
    (tmp_path / "data").mkdir()
    db = sqlite3.connect(tmp_path / "data" / "x.db")
    db.executescript(script)
    db.close()
    connector = ReadOnlyConnector({"id": "x", "engine": "sqlite", "path": "data/x.db", "allowed_tables": ["pais", "filhos"]}, ACCESS, tmp_path)
    found = connector.list_constraints()
    connector.close()
    assert not any(i["table"] == "segredo" for i in found)
    assert {"kind": "UQ", "columns": ["codigo"]}.items() <= next(i for i in found if i["kind"] == "UQ").items()
    assert next(i for i in found if i["kind"] == "FK" and i["columns"] == ["pai"])["ref_columns"] == ["id"]
    assert any(i["columns"] == ["a", "b"] for i in found)


def test_names_are_split_like_people_read_them():
    assert tokens("CodCliente") == ["cod", "cliente"] and tokens("ID_CLIENTE") == ["id", "cliente"] and tokens("nr-pedido") == ["nr", "pedido"]


def test_repeated_code_is_the_key_the_load_enforces(tmp_path):
    rows = [(5000 + i, 1.5 * i, ["a", "b"][i % 2]) for i in range(1, 201)]
    report, source = profile(tmp_path, "CREATE TABLE pedidos (numero INTEGER, total REAL, canal TEXT)", ["pedidos"],
                             [("INSERT INTO pedidos VALUES (?,?,?)", [*rows, rows[0]])])
    key = propose_model("p", source, "dw", report, DE_POLICY, ["id", "numero"])["tables"][0]["unique_key"]
    assert key == {"columns": ["numero"], "reason": "code with 1 repeated rows in the profile: confirm the grain"}


def test_links_without_id_in_the_name_and_two_roles_make_one_dimension_each(tmp_path):
    script = ("CREATE TABLE pessoas (id INTEGER PRIMARY KEY, nome TEXT);"
              "CREATE TABLE vendas (numero INTEGER, comprador INTEGER REFERENCES pessoas, vendedor INTEGER REFERENCES pessoas, total REAL)")
    report, source = profile(tmp_path, script, ["pessoas", "vendas"], [
        ("INSERT INTO pessoas VALUES (?,?)", [(i, f"Pessoa {i}") for i in range(1, 31)]),
        ("INSERT INTO vendas VALUES (?,?,?,?)", [(i, i % 30 + 1, i % 7 + 1, 1.5 * i) for i in range(1, 201)])])
    model = propose_model("p", source, "dw", report, DE_POLICY, ["id", "numero"])
    dims = {d["column"]: d["name"] for d in model["star"]["dimensions"]}
    assert set(dims) == {"comprador", "vendedor"} and len(model["star"]["dimensions"]) == 2 and len(set(dims.values())) == 2
