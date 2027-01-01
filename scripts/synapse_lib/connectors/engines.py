"""Engine dialects: connection, read-only session, identifier quoting, sampling and catalog SQL.

Drivers are imported lazily and installed only in projects that use the engine
(config/data_sources_policy.json -> engines.*.pip). Credentials come only from the
environment variables named by the source.
"""

from __future__ import annotations

import importlib
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable


class ConnectorError(ValueError):
    pass


def _credentials(source: dict[str, Any], environ: dict[str, str]) -> tuple[str | None, str | None]:
    user = environ.get(source["user_env"]) if source.get("user_env") else None
    password = environ.get(source["password_env"]) if source.get("password_env") else None
    if source.get("user_env") and user is None:
        raise ConnectorError(f"environment variable {source['user_env']} is not set")
    if source.get("password_env") and password is None:
        raise ConnectorError(f"environment variable {source['password_env']} is not set")
    return user, password


def _import(module: str, pip: str | None) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError as error:
        raise ConnectorError(f"driver {module} not installed; run: pip install {pip}") from error


@dataclass(frozen=True)
class Engine:
    name: str
    paramstyle: str
    quote: Callable[[str], str]
    connect: Callable[[dict[str, Any], dict[str, str], Path, int], Any]
    session_setup: tuple[str, ...]
    per_query_setup: tuple[str, ...]
    sample_sql: Callable[[str, int], str]
    tables_sql: str
    columns_sql: str
    has_schemas: bool = True
    random_order: str = "RANDOM()"
    # Random sample without sorting the table (linear scan). Percent in (0, 100].
    sampled_select: Callable[[str, float], str] | None = None

    # Keys and foreign keys of the catalog: kind (PK, UQ, FK), schema, table, constraint, column, position, ref schema, ref table, ref column.
    constraints_sql: str = ""

    # Cursor that streams rows instead of loading the whole result (server-side when the driver needs it).
    stream_cursor: Callable[[Any], Any] = lambda connection: connection.cursor()

    def sample_query(self, table: str, percent: float) -> str:
        if self.sampled_select is None:
            return f"SELECT * FROM {table} ORDER BY {self.random_order}"
        return self.sampled_select(table, max(0.0001, min(100.0, percent)))

    def quote_table(self, table: str) -> str:
        parts = table.split(".") if self.has_schemas else [table.split(".")[-1]]
        return ".".join(self.quote(part) for part in parts)


# --- connections ----------------------------------------------------------------------

def _connect_sqlserver(source: dict[str, Any], environ: dict[str, str], root: Path, timeout: int) -> Any:
    pyodbc = _import("pyodbc", "pyodbc")
    user, password = _credentials(source, environ)
    parts = [
        f"DRIVER={{{source.get('odbc_driver', 'ODBC Driver 18 for SQL Server')}}}",
        f"SERVER={source['host']},{source.get('port', 1433)}",
        f"DATABASE={source['database']}",
        "ApplicationIntent=ReadOnly",
        f"Encrypt={source.get('encrypt', 'yes')}",
    ]
    if source.get("trust_server_certificate") is True:
        # Only for local/test instances with a self-signed certificate; traffic stays encrypted.
        parts.append("TrustServerCertificate=yes")
    parts += [f"UID={user}", f"PWD={password}"] if user else ["Trusted_Connection=yes"]
    connection = pyodbc.connect(";".join(parts), autocommit=False, timeout=timeout)
    connection.timeout = timeout
    return connection


def _connect_postgresql(source: dict[str, Any], environ: dict[str, str], root: Path, timeout: int) -> Any:
    psycopg = _import("psycopg", "psycopg[binary]")
    user, password = _credentials(source, environ)
    return psycopg.connect(
        host=source["host"], port=source.get("port", 5432), dbname=source["database"],
        user=user, password=password, connect_timeout=timeout,
        options=f"-c statement_timeout={timeout * 1000} -c default_transaction_read_only=on",
    )


def _connect_oracle(source: dict[str, Any], environ: dict[str, str], root: Path, timeout: int) -> Any:
    oracledb = _import("oracledb", "oracledb")
    user, password = _credentials(source, environ)
    dsn = oracledb.makedsn(source["host"], source.get("port", 1521), service_name=source["service_name"])
    connection = oracledb.connect(user=user, password=password, dsn=dsn)
    connection.call_timeout = timeout * 1000
    return connection


def _connect_mysql(source: dict[str, Any], environ: dict[str, str], root: Path, timeout: int) -> Any:
    pymysql = _import("pymysql", "PyMySQL")
    user, password = _credentials(source, environ)
    return pymysql.connect(
        host=source["host"], port=int(source.get("port", 3306)), database=source["database"],
        user=user, password=password, connect_timeout=timeout, read_timeout=timeout, autocommit=False,
    )


def _mysql_stream_cursor(connection: Any) -> Any:
    cursors = _import("pymysql.cursors", "PyMySQL")
    return connection.cursor(cursors.SSCursor)


def _connect_firebird(source: dict[str, Any], environ: dict[str, str], root: Path, timeout: int) -> Any:
    driver = _import("firebird.driver", "firebird-driver")
    user, password = _credentials(source, environ)
    database = f"{source['host']}/{source.get('port', 3050)}:{source['database']}"
    connection = driver.connect(database, user=user, password=password, charset=source.get("charset", "UTF8"))
    # Every transaction is opened read-only by the server (TPB access mode READ).
    read_only = driver.tpb(driver.Isolation.READ_COMMITTED_RECORD_VERSION, access_mode=driver.TraAccessMode.READ)
    connection.default_tpb = read_only
    if getattr(connection, "main_transaction", None) is not None:
        connection.main_transaction.default_tpb = read_only
    return connection


def _connect_sqlite(source: dict[str, Any], environ: dict[str, str], root: Path, timeout: int) -> Any:
    import sqlite3  # noqa: PLC0415

    path = (root / source["path"]).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError as error:
        raise ConnectorError("sqlite path must stay inside the project") from error
    if not path.exists():
        raise ConnectorError(f"sqlite file not found: {source['path']}")
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=timeout)


FILE_READERS = {".csv": "read_csv_auto", ".txt": "read_csv_auto", ".json": "read_json_auto", ".jsonl": "read_json_auto", ".parquet": "read_parquet"}


class _FilesConnection:
    """DuckDB in memory over a folder of files: one view per CSV/JSON/Parquet file, one table per Excel sheet.

    The files are only read; the connection exposes cursor/rollback/close like the database drivers.
    """

    def __init__(self, duckdb: Any, folder: Path) -> None:
        self.db = duckdb.connect()
        names: set[str] = set()

        def unique(stem: str) -> str:
            base = "".join(ch if ch.isalnum() else "_" for ch in stem.lower()).strip("_") or "arquivo"
            name, i = base, 2
            while name in names:
                name, i = f"{base}_{i}", i + 1
            names.add(name)
            return name

        for path in sorted(folder.iterdir()):
            suffix = path.suffix.lower()
            literal = path.as_posix().replace("'", "''")
            if suffix in FILE_READERS:
                self.db.execute(f"CREATE VIEW \"{unique(path.stem)}\" AS SELECT * FROM {FILE_READERS[suffix]}('{literal}')")
            elif suffix in {".xlsx", ".xlsm"}:
                import pandas  # noqa: PLC0415 - openpyxl reads the workbook

                sheets = pandas.read_excel(path, sheet_name=None, dtype=object)
                for sheet, frame in sheets.items():
                    name = unique(path.stem if len(sheets) == 1 else f"{path.stem}_{sheet}")
                    self.db.register("_sheet", frame)
                    self.db.execute(f'CREATE TABLE "{name}" AS SELECT * FROM _sheet')
                    self.db.unregister("_sheet")

    def cursor(self) -> Any:
        return self.db.cursor()

    def rollback(self) -> None:
        return None  # nothing is ever written

    def close(self) -> None:
        self.db.close()


def _connect_files(source: dict[str, Any], environ: dict[str, str], root: Path, timeout: int) -> Any:
    duckdb = _import("duckdb", "duckdb (pip install -r requirements-lake.txt)")
    folder = Path(source["path"])
    folder = (folder if folder.is_absolute() else root / folder).resolve()
    if not folder.is_dir():
        raise ConnectorError(f"files source folder not found: {source['path']}")
    return _FilesConnection(duckdb, folder)


INFO_SCHEMA_COLUMNS = (
    "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
    "WHERE table_schema = :schema AND table_name = :table ORDER BY ordinal_position"
)

CONSTRAINTS_SQL = {
    "sqlserver": (
        "SELECT CASE WHEN i.is_primary_key = 1 THEN 'PK' ELSE 'UQ' END, s.name, t.name, i.name, c.name, ic.key_ordinal, NULL, NULL, NULL "
        "FROM sys.indexes i JOIN sys.tables t ON t.object_id = i.object_id JOIN sys.schemas s ON s.schema_id = t.schema_id "
        "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id AND ic.is_included_column = 0 "
        "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id WHERE i.is_unique = 1 AND i.has_filter = 0 "
        "UNION ALL SELECT 'FK', s.name, t.name, f.name, c.name, fc.constraint_column_id, rs.name, rt.name, rc.name "
        "FROM sys.foreign_keys f JOIN sys.foreign_key_columns fc ON fc.constraint_object_id = f.object_id "
        "JOIN sys.tables t ON t.object_id = f.parent_object_id JOIN sys.schemas s ON s.schema_id = t.schema_id "
        "JOIN sys.columns c ON c.object_id = fc.parent_object_id AND c.column_id = fc.parent_column_id "
        "JOIN sys.tables rt ON rt.object_id = f.referenced_object_id JOIN sys.schemas rs ON rs.schema_id = rt.schema_id "
        "JOIN sys.columns rc ON rc.object_id = fc.referenced_object_id AND rc.column_id = fc.referenced_column_id"
    ),
    # pg_catalog and not information_schema: the latter hides constraints from read-only logins.
    "postgresql": (
        "SELECT CASE WHEN i.indisprimary THEN 'PK' ELSE 'UQ' END, CAST(n.nspname AS text), CAST(t.relname AS text), CAST(x.relname AS text), "
        "CAST(a.attname AS text), k.ord, CAST(NULL AS text), CAST(NULL AS text), CAST(NULL AS text) "
        "FROM pg_index i JOIN pg_class t ON t.oid = i.indrelid JOIN pg_class x ON x.oid = i.indexrelid JOIN pg_namespace n ON n.oid = t.relnamespace "
        "CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum "
        "WHERE i.indisunique AND i.indpred IS NULL AND i.indexprs IS NULL AND k.ord <= i.indnkeyatts "
        "AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast') "
        "UNION ALL SELECT 'FK', CAST(n.nspname AS text), CAST(t.relname AS text), CAST(f.conname AS text), CAST(a.attname AS text), k.ord, "
        "CAST(rn.nspname AS text), CAST(r.relname AS text), CAST(ra.attname AS text) "
        "FROM pg_constraint f JOIN pg_class t ON t.oid = f.conrelid JOIN pg_namespace n ON n.oid = t.relnamespace "
        "JOIN pg_class r ON r.oid = f.confrelid JOIN pg_namespace rn ON rn.oid = r.relnamespace "
        "CROSS JOIN LATERAL unnest(f.conkey, f.confkey) WITH ORDINALITY AS k(own, ref, ord) "
        "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.own JOIN pg_attribute ra ON ra.attrelid = r.oid AND ra.attnum = k.ref "
        "WHERE f.contype = 'f'"
    ),
    "mysql": (
        "SELECT CASE WHEN index_name = 'PRIMARY' THEN 'PK' ELSE 'UQ' END, table_schema, table_name, index_name, column_name, seq_in_index, NULL, NULL, NULL "
        "FROM information_schema.statistics WHERE non_unique = 0 AND table_schema NOT IN ('mysql', 'information_schema', 'performance_schema', 'sys') "
        "UNION ALL SELECT 'FK', table_schema, table_name, constraint_name, column_name, ordinal_position, "
        "referenced_table_schema, referenced_table_name, referenced_column_name "
        "FROM information_schema.key_column_usage WHERE referenced_table_name IS NOT NULL"
    ),
    "oracle": (
        "SELECT CASE c.CONSTRAINT_TYPE WHEN 'P' THEN 'PK' WHEN 'U' THEN 'UQ' ELSE 'FK' END, c.OWNER, c.TABLE_NAME, c.CONSTRAINT_NAME, k.COLUMN_NAME, k.POSITION, "
        "r.OWNER, r.TABLE_NAME, r.COLUMN_NAME FROM ALL_CONSTRAINTS c "
        "JOIN ALL_CONS_COLUMNS k ON k.OWNER = c.OWNER AND k.CONSTRAINT_NAME = c.CONSTRAINT_NAME "
        "LEFT JOIN ALL_CONS_COLUMNS r ON r.OWNER = c.R_OWNER AND r.CONSTRAINT_NAME = c.R_CONSTRAINT_NAME AND r.POSITION = k.POSITION "
        "WHERE c.CONSTRAINT_TYPE IN ('P', 'U', 'R') AND c.STATUS = 'ENABLED'"
    ),
    "firebird": (
        "SELECT CASE TRIM(c.RDB$CONSTRAINT_TYPE) WHEN 'PRIMARY KEY' THEN 'PK' WHEN 'UNIQUE' THEN 'UQ' ELSE 'FK' END, 'main', TRIM(c.RDB$RELATION_NAME), "
        "TRIM(c.RDB$CONSTRAINT_NAME), TRIM(s.RDB$FIELD_NAME), s.RDB$FIELD_POSITION, 'main', TRIM(rc.RDB$RELATION_NAME), TRIM(rs.RDB$FIELD_NAME) "
        "FROM RDB$RELATION_CONSTRAINTS c JOIN RDB$INDEX_SEGMENTS s ON s.RDB$INDEX_NAME = c.RDB$INDEX_NAME "
        "LEFT JOIN RDB$REF_CONSTRAINTS f ON f.RDB$CONSTRAINT_NAME = c.RDB$CONSTRAINT_NAME "
        "LEFT JOIN RDB$RELATION_CONSTRAINTS rc ON rc.RDB$CONSTRAINT_NAME = f.RDB$CONST_NAME_UQ "
        "LEFT JOIN RDB$INDEX_SEGMENTS rs ON rs.RDB$INDEX_NAME = rc.RDB$INDEX_NAME AND rs.RDB$FIELD_POSITION = s.RDB$FIELD_POSITION "
        "WHERE c.RDB$CONSTRAINT_TYPE IN ('PRIMARY KEY', 'UNIQUE', 'FOREIGN KEY')"
    ),
    "sqlite": (
        "SELECT 'PK', 'main', m.name, 'pk', p.name, p.pk, NULL, NULL, NULL FROM sqlite_master m, pragma_table_info(m.name) p WHERE m.type = 'table' AND p.pk > 0 "
        "UNION ALL SELECT 'UQ', 'main', m.name, l.name, i.name, i.seqno, NULL, NULL, NULL FROM sqlite_master m, pragma_index_list(m.name) l, pragma_index_info(l.name) i "
        "WHERE m.type = 'table' AND l.\"unique\" = 1 AND l.partial = 0 AND l.origin <> 'pk' "
        "UNION ALL SELECT 'FK', 'main', m.name, 'fk' || f.id, f.\"from\", f.seq, 'main', f.\"table\", f.\"to\" "
        "FROM sqlite_master m, pragma_foreign_key_list(m.name) f WHERE m.type = 'table'"
    ),
}

ENGINES: dict[str, Engine] = {
    "sqlserver": Engine(
        "sqlserver", "qmark", lambda name: f"[{name}]", _connect_sqlserver, (), (),
        lambda table, n: f"SELECT TOP {int(n)} * FROM {table}",
        "SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE FROM INFORMATION_SCHEMA.TABLES",
        INFO_SCHEMA_COLUMNS.replace("column_name", "COLUMN_NAME").replace("information_schema.columns", "INFORMATION_SCHEMA.COLUMNS"),
        random_order="NEWID()",
        sampled_select=lambda table, pct: f"SELECT * FROM {table} TABLESAMPLE ({pct:.4f} PERCENT)",
    ),
    "postgresql": Engine(
        "postgresql", "format", lambda name: f'"{name}"', _connect_postgresql,
        ("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY",), (),
        lambda table, n: f"SELECT * FROM {table} LIMIT {int(n)}",
        "SELECT table_schema, table_name, table_type FROM information_schema.tables "
        "WHERE table_schema NOT IN ('pg_catalog', 'information_schema')",
        INFO_SCHEMA_COLUMNS,
        sampled_select=lambda table, pct: f"SELECT * FROM {table} TABLESAMPLE BERNOULLI ({pct:.4f})",
        stream_cursor=lambda connection: connection.cursor(name="synapse_stream"),
    ),
    "oracle": Engine(
        "oracle", "named", lambda name: f'"{name}"', _connect_oracle, (), ("SET TRANSACTION READ ONLY",),
        lambda table, n: f"SELECT * FROM {table} FETCH FIRST {int(n)} ROWS ONLY",
        "SELECT OWNER, TABLE_NAME, 'TABLE' FROM ALL_TABLES UNION ALL SELECT OWNER, VIEW_NAME, 'VIEW' FROM ALL_VIEWS",
        "SELECT COLUMN_NAME, DATA_TYPE, NULLABLE FROM ALL_TAB_COLUMNS WHERE OWNER = :schema AND TABLE_NAME = :table ORDER BY COLUMN_ID",
        random_order="DBMS_RANDOM.VALUE",
        sampled_select=lambda table, pct: f"SELECT * FROM {table} SAMPLE ({pct:.4f})",
    ),
    "mysql": Engine(
        "mysql", "format", lambda name: f"`{name}`", _connect_mysql,
        # a streamed read waits while each batch is written to the target; the default (60 s) drops the connection
        ("SET SESSION TRANSACTION READ ONLY", "SET SESSION net_write_timeout = 3600"), (),
        lambda table, n: f"SELECT * FROM {table} LIMIT {int(n)}",
        "SELECT table_schema, table_name, table_type FROM information_schema.tables "
        "WHERE table_schema NOT IN ('mysql', 'information_schema', 'performance_schema', 'sys')",
        INFO_SCHEMA_COLUMNS,
        random_order="RAND()",
        sampled_select=lambda table, pct: f"SELECT * FROM {table} WHERE RAND() < {pct / 100:.6f}",
        stream_cursor=_mysql_stream_cursor,
    ),
    "firebird": Engine(
        "firebird", "qmark", lambda name: f'"{name}"', _connect_firebird, (), (),
        lambda table, n: f"SELECT FIRST {int(n)} * FROM {table}",
        "SELECT 'main', TRIM(RDB$RELATION_NAME), CASE WHEN RDB$VIEW_BLR IS NULL THEN 'TABLE' ELSE 'VIEW' END "
        "FROM RDB$RELATIONS WHERE COALESCE(RDB$SYSTEM_FLAG, 0) = 0",
        "SELECT TRIM(rf.RDB$FIELD_NAME), TRIM(t.RDB$TYPE_NAME), CASE WHEN rf.RDB$NULL_FLAG = 1 THEN 'NO' ELSE 'YES' END "
        "FROM RDB$RELATION_FIELDS rf JOIN RDB$FIELDS f ON f.RDB$FIELD_NAME = rf.RDB$FIELD_SOURCE "
        "LEFT JOIN RDB$TYPES t ON t.RDB$FIELD_NAME = 'RDB$FIELD_TYPE' AND t.RDB$TYPE = f.RDB$FIELD_TYPE "
        "WHERE rf.RDB$RELATION_NAME = :table ORDER BY rf.RDB$FIELD_POSITION",
        has_schemas=False,
        random_order="RAND()",
        sampled_select=lambda table, pct: f"SELECT * FROM {table} WHERE RAND() < {pct / 100:.6f}",
    ),
    "files": Engine(
        "files", "qmark", lambda name: f'"{name}"', _connect_files, (), (),
        lambda table, n: f"SELECT * FROM {table} LIMIT {int(n)}",
        "SELECT table_schema, table_name, table_type FROM information_schema.tables WHERE table_schema = 'main'",
        INFO_SCHEMA_COLUMNS,
        has_schemas=False,
        sampled_select=lambda table, pct: f"SELECT * FROM {table} USING SAMPLE {pct:.4f} PERCENT (bernoulli)",
    ),
    "sqlite": Engine(
        "sqlite", "qmark", lambda name: f'"{name}"', _connect_sqlite, (), (),
        lambda table, n: f"SELECT * FROM {table} LIMIT {int(n)}",
        "SELECT 'main', name, type FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%'",
        "SELECT name, type, CASE WHEN \"notnull\" = 1 THEN 'NO' ELSE 'YES' END FROM pragma_table_info(:table)",
    ),
}

ENGINES = {name: replace(engine, constraints_sql=CONSTRAINTS_SQL.get(name, "")) for name, engine in ENGINES.items()}


def get_engine(name: str) -> Engine:
    if name not in ENGINES:
        raise ConnectorError(f"unsupported engine {name}; supported: {sorted(ENGINES)}")
    return ENGINES[name]


def environment() -> dict[str, str]:
    return dict(os.environ)
