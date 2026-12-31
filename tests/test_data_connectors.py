"""Read-only data connectors: SQL guard, parameter binding, engines, masking, audit, MCP and CLI."""

import json
import sqlite3
import subprocess
import sys
import types
from pathlib import Path

import pytest

from scripts.synapse_lib.connectors import (
    ENGINES,
    ConnectorError,
    QueryGuard,
    QueryRejected,
    ReadOnlyConnector,
    bind_parameters,
    load_policy,
    open_connector,
    validate_sources,
)
from scripts.synapse_lib.connectors import mcp_handlers
from scripts.synapse_lib.connectors.guard import referenced_tables

ROOT = Path(__file__).resolve().parents[1]
POLICY = load_policy(ROOT)
GUARD = QueryGuard(POLICY["query_rules"])
ALLOWED = ["main.clientes", "clientes", "vendas", "analytics.*"]


# --- SQL guard ------------------------------------------------------------------------

@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id, valor FROM clientes WHERE valor > :minimo",
        "with base as (select * from vendas) select count(*) from base",
        "SELECT * FROM analytics.receita r JOIN analytics.metas m ON r.mes = m.mes",
        "SELECT EXTRACT(YEAR FROM data) AS ano FROM vendas",
        "SELECT nome FROM clientes WHERE obs = 'DELETE FROM clientes; DROP TABLE x' -- update",
        "SELECT * FROM (SELECT id FROM clientes) t",
    ],
)
def test_guard_accepts_read_only_queries(sql):
    assert GUARD.check(sql, ALLOWED)


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("DELETE FROM clientes", "must start"),
        ("SELECT 1 FROM clientes; DROP TABLE clientes", "one statement"),
        ("SELECT * INTO copia FROM clientes", "INTO"),
        ("SELECT * FROM clientes FOR UPDATE", "UPDATE"),
        ("WITH x AS (DELETE FROM clientes RETURNING *) SELECT * FROM x", "DELETE"),
        ("SELECT * FROM salarios", "not allowlisted"),
        ("SELECT * FROM clientes /* sem fim", "unterminated"),
        ("SELECT 1", "at least one"),
        ("EXEC sp_who", "must start"),
    ],
)
def test_guard_rejects_writes_admin_and_unlisted_tables(sql, reason):
    with pytest.raises(QueryRejected, match=reason):
        GUARD.check(sql, ALLOWED)


def test_cte_and_function_names_are_not_tables():
    assert referenced_tables("WITH base AS (SELECT * FROM vendas) SELECT EXTRACT(MONTH FROM d) FROM base") == {"vendas"}


@pytest.mark.parametrize(
    ("style", "expected_sql", "expected_params"),
    [
        ("qmark", "SELECT * FROM t WHERE a = ? AND b LIKE '%:x%' AND c = ?", ("1", "2")),
        ("format", "SELECT * FROM t WHERE a = %s AND b LIKE '%%:x%%' AND c = %s", ("1", "2")),
        ("named", "SELECT * FROM t WHERE a = :a AND b LIKE '%:x%' AND c = :c", {"a": "1", "c": "2"}),
    ],
)
def test_parameters_are_bound_per_driver_style(style, expected_sql, expected_params):
    sql = "SELECT * FROM t WHERE a = :a AND b LIKE '%:x%' AND c = :c"
    assert bind_parameters(sql, {"a": "1", "c": "2"}, style) == (expected_sql, expected_params)
    with pytest.raises(QueryRejected, match="missing parameters"):
        bind_parameters(sql, {"a": "1"}, style)


def test_postgres_casts_are_not_parameters():
    assert bind_parameters("SELECT valor::numeric FROM t WHERE id = :id", {"id": 1}, "format") == ("SELECT valor::numeric FROM t WHERE id = %s", (1,))


# --- sources validation ---------------------------------------------------------------

def test_template_sources_are_valid_and_credentials_cannot_be_inline():
    template = json.loads((ROOT / "templates/data_access/data_sources.example.json").read_text(encoding="utf-8-sig"))
    assert validate_sources(template, POLICY) == []
    assert {source["engine"] for source in template["sources"]} == {"sqlserver", "postgresql", "oracle", "mysql", "firebird", "files"}
    leaked = {"sources": [{"id": "x", "engine": "mysql", "password": "123", "allowed_tables": ["a"]}]}
    assert any("environment variables" in problem for problem in validate_sources(leaked, POLICY))
    wrong = {"sources": [{**template["sources"][0], "named_queries": {"vendas": {"sql": "SELECT 1"}}}]}
    assert any("is the SELECT text" in problem for problem in validate_sources(wrong, POLICY))
    bad_query = {"sources": [{"id": "y", "engine": "postgresql", "allowed_tables": ["a"], "named_queries": {"q": "DELETE FROM a"}}]}
    assert any("y.q" in problem for problem in validate_sources(bad_query, POLICY))
    assert any("allowed_tables" in problem for problem in validate_sources({"sources": [{"id": "z", "engine": "oracle"}]}, POLICY))


# --- SQLite end to end ----------------------------------------------------------------

@pytest.fixture()
def project(tmp_path):
    root = tmp_path / "proj"
    (root / "config").mkdir(parents=True)
    (root / "data").mkdir()
    (root / "config/data_sources_policy.json").write_text(json.dumps(POLICY), encoding="utf-8")
    db = root / "data/empresa.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE clientes (id INTEGER NOT NULL, nome TEXT, email TEXT, cpf TEXT, obs TEXT, valor REAL)")
        connection.executemany(
            "INSERT INTO clientes VALUES (?, ?, ?, ?, ?, ?)",
            [(i, f"Cliente {i}", f"c{i}@empresa.com", "123.456.789-09", f"contato c{i}@empresa.com", i * 10.0) for i in range(1, 31)],
        )
        connection.execute("CREATE TABLE salarios (id INTEGER, valor REAL)")
    sources = {"sources": [{
        "id": "local", "engine": "sqlite", "path": "data/empresa.db", "allowed_tables": ["main.clientes", "clientes"],
        "named_queries": {"acima_de": "SELECT id, valor FROM clientes WHERE valor > :minimo ORDER BY id"},
    }]}
    (root / "config/data_sources.json").write_text(json.dumps(sources), encoding="utf-8")
    return root


def test_catalog_sample_named_and_adhoc_are_read_only_masked_and_audited(project):
    connector = open_connector(project, "local")
    assert [item["table"] for item in connector.list_tables()] == ["clientes"]  # salarios is not allowlisted
    columns = {item["column"]: item for item in connector.describe_table("clientes")}
    assert columns["email"]["sensitive"] and columns["cpf"]["sensitive"] and not columns["valor"]["sensitive"]
    assert columns["id"]["nullable"] is False
    sample = connector.sample_rows("clientes", limit=500)
    assert len(sample.rows) == POLICY["limits"]["sample_rows"] or len(sample.rows) == 30
    row = dict(zip(sample.columns, sample.rows[0]))
    assert row["email"] == "<masked>" and row["cpf"] == "<masked>" and "@" not in row["obs"]
    named = connector.run_named("acima_de", {"minimo": 250})
    assert [r[0] for r in named.rows] == [26, 27, 28, 29, 30]
    with pytest.raises(QueryRejected):
        connector.run_query("UPDATE clientes SET valor = 0")
    with pytest.raises(sqlite3.OperationalError):
        connector._execute("DELETE FROM clientes", {}, "bypass")  # read-only session even past the guard
    connector.close()
    audit = (project / POLICY["audit"]["path"]).read_text(encoding="utf-8")
    assert "Cliente" not in audit and "empresa.com" not in audit and '"kind": "named:acima_de"' in audit


def test_row_cap_marks_truncation(project):
    policy = json.loads(json.dumps(POLICY))
    policy["limits"]["max_rows"] = 5
    sources = json.loads((project / "config/data_sources.json").read_text(encoding="utf-8"))
    connector = ReadOnlyConnector(sources["sources"][0], policy, project)
    result = connector.run_query("SELECT id FROM clientes")
    assert len(result.rows) == 5 and result.truncated
    connector.close()


def test_unknown_source_query_and_missing_sources_file(project, tmp_path):
    with pytest.raises(ConnectorError, match="unknown source"):
        open_connector(project, "nao_existe")
    with pytest.raises(ConnectorError, match="unknown named query"):
        open_connector(project, "local").run_named("x")
    empty = tmp_path / "vazio"
    (empty / "config").mkdir(parents=True)
    with pytest.raises(ConnectorError, match="not found"):
        open_connector(empty, "local")


# --- server engines with simulated drivers ----------------------------------------------

class FakeCursor:
    def __init__(self, log):
        self.log, self.description = log, [("n",)]

    def execute(self, sql, params=None):
        self.log.append(("execute", sql, params))

    def fetchmany(self, size):
        return [(1,)]

    def close(self):
        pass


class FakeConnection:
    def __init__(self, log):
        self.log = log

    def cursor(self):
        return FakeCursor(self.log)

    def rollback(self):
        self.log.append(("rollback",))

    def commit(self):  # pragma: no cover - must never be called
        self.log.append(("commit",))

    def close(self):
        pass


@pytest.fixture()
def fake_drivers(monkeypatch):
    calls = {}

    def module(name, **attrs):
        mod = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(mod, key, value)
        monkeypatch.setitem(sys.modules, name, mod)

    def recorder(engine):
        def connect(*args, **kwargs):
            calls[engine] = {"args": args, "kwargs": kwargs}
            return types.SimpleNamespace(timeout=None, call_timeout=None)
        return connect

    module("pyodbc", connect=recorder("sqlserver"))
    module("psycopg", connect=recorder("postgresql"))
    module("pymysql", connect=recorder("mysql"))
    module("oracledb", connect=recorder("oracle"), makedsn=lambda host, port, service_name: f"{host}:{port}/{service_name}")
    return calls


def test_server_engines_connect_read_only_with_env_credentials(fake_drivers, tmp_path):
    env = {"U": "leitor", "P": "segredo"}
    base = {"host": "db", "database": "erp", "service_name": "orcl", "user_env": "U", "password_env": "P"}
    for name in ("sqlserver", "postgresql", "mysql", "oracle"):
        ENGINES[name].connect({**base, "engine": name}, env, tmp_path, 30)
    assert "ApplicationIntent=ReadOnly" in fake_drivers["sqlserver"]["args"][0] and "UID=leitor" in fake_drivers["sqlserver"]["args"][0]
    assert "default_transaction_read_only=on" in fake_drivers["postgresql"]["kwargs"]["options"]
    assert fake_drivers["mysql"]["kwargs"]["autocommit"] is False and fake_drivers["mysql"]["kwargs"]["user"] == "leitor"
    assert fake_drivers["oracle"]["kwargs"]["dsn"] == "db:1521/orcl"
    with pytest.raises(ConnectorError, match="P is not set"):
        ENGINES["postgresql"].connect({**base, "engine": "postgresql"}, {"U": "x"}, tmp_path, 30)


def test_source_sensitive_columns_are_masked_and_validated(tmp_path):
    source = {"id": "s", "engine": "sqlite", "allowed_tables": ["a.t"], "sensitive_columns": ["placa"]}
    connector = ReadOnlyConnector(source, POLICY, tmp_path, connect=lambda *args: FakeConnection([]))
    assert connector._mask(["PLACA", "cpf_cliente", "valor"], ["ABC1D23", "123", 10]) == ["<masked>", "<masked>", 10]
    assert any("sensitive_columns" in p for p in validate_sources({"sources": [{**source, "sensitive_columns": "placa"}]}, POLICY))


def test_sqlserver_trusts_self_signed_certificate_only_when_asked(fake_drivers, tmp_path):
    base = {"engine": "sqlserver", "host": "localhost", "database": "sant"}
    ENGINES["sqlserver"].connect(base, {}, tmp_path, 30)
    assert "TrustServerCertificate" not in fake_drivers["sqlserver"]["args"][0]
    ENGINES["sqlserver"].connect({**base, "trust_server_certificate": True}, {}, tmp_path, 30)
    assert "TrustServerCertificate=yes" in fake_drivers["sqlserver"]["args"][0] and "Encrypt=yes" in fake_drivers["sqlserver"]["args"][0]


def test_firebird_connects_with_read_only_transactions(monkeypatch, tmp_path):
    calls = {}

    class Connection:
        default_tpb = None
        main_transaction = types.SimpleNamespace(default_tpb=None)

    def connect(database, **kwargs):
        calls.update(database=database, **kwargs)
        return Connection()

    driver = types.ModuleType("firebird.driver")
    driver.connect = connect
    driver.tpb = lambda isolation, access_mode: ("tpb", isolation, access_mode)
    driver.Isolation = types.SimpleNamespace(READ_COMMITTED_RECORD_VERSION="rc")
    driver.TraAccessMode = types.SimpleNamespace(READ="read")
    monkeypatch.setitem(sys.modules, "firebird", types.ModuleType("firebird"))
    monkeypatch.setitem(sys.modules, "firebird.driver", driver)
    source = {"engine": "firebird", "host": "localhost", "database": "D:/bases/sat.fdb", "user_env": "U", "password_env": "P"}
    connection = ENGINES["firebird"].connect(source, {"U": "leitor", "P": "segredo"}, tmp_path, 30)
    assert calls["database"] == "localhost/3050:D:/bases/sat.fdb" and calls["user"] == "leitor"
    assert connection.default_tpb == ("tpb", "rc", "read") == connection.main_transaction.default_tpb
    assert ENGINES["firebird"].quote_table("main.CLIENTES") == '"CLIENTES"'
    assert ENGINES["firebird"].sample_sql('"CLIENTES"', 5) == 'SELECT FIRST 5 * FROM "CLIENTES"'


def test_missing_driver_explains_how_to_install(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "oracledb", None)
    with pytest.raises(ConnectorError, match="pip install oracledb"):
        ENGINES["oracle"].connect({"host": "h", "service_name": "s"}, {}, tmp_path, 5)


@pytest.mark.parametrize(("engine", "setup"), [("postgresql", "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY"), ("mysql", "SET SESSION TRANSACTION READ ONLY"), ("oracle", "SET TRANSACTION READ ONLY")])
def test_sessions_are_read_only_and_never_commit(engine, setup, tmp_path):
    log = []
    source = {"id": "s", "engine": engine, "allowed_tables": ["a.t"]}
    connector = ReadOnlyConnector(source, POLICY, tmp_path, connect=lambda *args: FakeConnection(log))
    connector.run_query("SELECT n FROM a.t WHERE n = :n", {"n": 1})
    statements = [entry[1] for entry in log if entry[0] == "execute"]
    assert setup in statements and ("rollback",) in log and ("commit",) not in log


# --- integration ---------------------------------------------------------------------

def test_agent_tools_are_registered_read_only_and_dry_run_never_connects():
    registry = {tool["name"]: tool for tool in json.loads((ROOT / "config/tool_registry.json").read_text(encoding="utf-8-sig"))["tools"]}
    for name in mcp_handlers.HANDLERS:
        assert name in registry and registry[name]["side_effect"] is False
    assert mcp_handlers.HANDLERS["db_sample_rows"]({"source_id": "x", "table": "t"}, True) == {"would_read": {"source_id": "x", "table": "t"}, "writes": False}


def test_cli_engines_and_validate():
    engines = subprocess.run([sys.executable, "scripts/synapse_data.py", "engines"], cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)
    assert engines.returncode == 0 and set(json.loads(engines.stdout)) == {"sqlserver", "postgresql", "oracle", "mysql", "firebird", "files", "sqlite"}
    validate = subprocess.run([sys.executable, "scripts/synapse_data.py", "validate"], cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)
    if (ROOT / "config/data_sources.json").exists():  # local sources (kept out of Git) must be valid
        assert validate.returncode == 0 and json.loads(validate.stdout)["ok"] is True
    else:
        assert validate.returncode == 1 and "data_sources.example.json" in validate.stdout


def test_connectors_are_stdlib_only():
    code = "import sys; [sys.modules.__setitem__(m, None) for m in ('numpy', 'pydantic')]; sys.path.insert(0, '.'); import scripts.synapse_lib.connectors; print('ok')"
    completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)
    assert completed.returncode == 0, completed.stderr
