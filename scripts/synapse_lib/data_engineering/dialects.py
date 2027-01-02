"""SQL dialects of the writable targets: PostgreSQL, SQL Server, MySQL, the lakehouse (DuckDB over
Delta tables) and SQLite (tests and evals).

Every dialect quotes identifiers with double quotes (SQL Server with QUOTED_IDENTIFIER ON, the
ODBC default; MySQL with ANSI_QUOTES set on the session), so the DDL guard reads the same
syntax everywhere. Only what really differs lives here: types, casts, integer division,
date keys, row limits, catalog queries and how schemas and tables are created.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Any


class PostgresDialect:
    name = "postgresql"
    param = "%s"
    if_not_exists = True
    types = {"text": "TEXT", "numeric": "NUMERIC", "integer": "BIGINT", "timestamp": "TIMESTAMP", "date": "DATE", "key": "VARCHAR(64)"}

    def whole(self, expression: str) -> str:
        """Integer part of a positive number."""
        return f"FLOOR({expression})"
    _object = re.compile(r'"([a-z0-9_]+)"\."([A-Za-z0-9_]+)"')

    def qualify(self, schema: str, table: str) -> str:
        return f'"{schema}"."{table}"'

    def create_schema(self, schema: str) -> str | None:
        return f'CREATE SCHEMA IF NOT EXISTS "{schema}"'

    def schema_exists_query(self, schema: str) -> tuple[str, list[Any]] | None:
        return None  # CREATE SCHEMA IF NOT EXISTS is enough

    def schema_of_create(self, sql: str) -> str:
        match = re.search(r'CREATE SCHEMA (?:IF NOT EXISTS )?"([^"]+)"', sql, re.IGNORECASE)
        return match.group(1) if match else ""

    def create_table(self, qualified: str, body: str) -> str:
        return f"CREATE TABLE IF NOT EXISTS {qualified} ({body})"

    def referenced_objects(self, sql: str) -> list[tuple[str, str]]:
        return self._object.findall(sql)

    def text(self, expression: str) -> str:
        return f"CAST({expression} AS TEXT)"

    def number_text(self, expression: str) -> str:
        """A numeric code as people read it (1, not 1.0000000000); engines with a fixed scale trim the padding."""
        return self.text(expression)

    def idiv(self, left: str, right: str) -> str:
        return f"{left} / {right}"

    def date_key(self, expression: str) -> str:
        return f"CAST(to_char({expression}, 'YYYYMMDD') AS INTEGER)"

    def top(self, rows: int) -> str:
        return ""

    def limit(self, rows: int) -> str:
        return f" LIMIT {int(rows)}"

    def columns_query(self, schema: str, table: str) -> tuple[str, list[Any]]:
        return f"SELECT column_name FROM information_schema.columns WHERE table_schema = {self.param} AND table_name = {self.param}", [schema, table]

    def adapt(self, kind: str, value: Any) -> Any:
        if value is None:
            return None
        if kind == "numeric":
            return Decimal(str(value))
        if kind == "timestamp":
            return value.replace(tzinfo=None) if isinstance(value, datetime) else value
        return value


class SqliteDialect(PostgresDialect):
    name = "sqlite"
    param = "?"
    types = {"text": "TEXT", "numeric": "REAL", "integer": "INTEGER", "timestamp": "TEXT", "date": "TEXT", "key": "TEXT"}

    def whole(self, expression: str) -> str:
        return f"CAST({expression} AS INTEGER)"  # FLOOR is optional in SQLite
    _object = re.compile(r'"([a-z0-9_]+?)__([A-Za-z0-9_]+)"')

    def qualify(self, schema: str, table: str) -> str:
        return f'"{schema}__{table}"'

    def create_schema(self, schema: str) -> str | None:
        return None  # one file, schema is a name prefix

    def date_key(self, expression: str) -> str:
        return f"CAST(strftime('%Y%m%d', {expression}) AS INTEGER)"

    def number_text(self, expression: str) -> str:  # numbers are REAL here: 5000.0
        return f"CASE WHEN {expression} = CAST({expression} AS INTEGER) THEN {self.text(f'CAST({expression} AS INTEGER)')} ELSE {self.text(expression)} END"

    def columns_query(self, schema: str, table: str) -> tuple[str, list[Any]]:
        return "SELECT name FROM pragma_table_info(?)", [f"{schema}__{table}"]

    def adapt(self, kind: str, value: Any) -> Any:
        if value is None:
            return None
        if kind == "numeric":
            return float(value)
        if kind == "timestamp":
            return value.replace(tzinfo=None).isoformat(sep=" ") if isinstance(value, datetime) else str(value)
        return value


class SqlServerDialect(PostgresDialect):
    name = "sqlserver"
    param = "?"
    if_not_exists = False  # no CREATE ... IF NOT EXISTS: the target checks the catalog first
    types = {"text": "NVARCHAR(MAX)", "numeric": "DECIMAL(38,10)", "integer": "BIGINT", "timestamp": "DATETIME2", "date": "DATE", "key": "VARCHAR(64)"}

    def create_schema(self, schema: str) -> str | None:
        return f'CREATE SCHEMA "{schema}"'

    def schema_exists_query(self, schema: str) -> tuple[str, list[Any]] | None:
        return "SELECT 1 FROM sys.schemas WHERE name = ?", [schema]

    def create_table(self, qualified: str, body: str) -> str:
        return f"CREATE TABLE {qualified} ({body})"

    def text(self, expression: str) -> str:
        return f"CAST({expression} AS NVARCHAR(MAX))"

    def number_text(self, expression: str) -> str:
        whole = self.text(f"CAST({expression} AS DECIMAL(38,0))")
        trimmed = f"REPLACE(RTRIM(REPLACE(CAST({expression} AS NVARCHAR(60)), '0', ' ')), ' ', '0')"
        return f"CASE WHEN {expression} = FLOOR({expression}) THEN {whole} ELSE {trimmed} END"

    def date_key(self, expression: str) -> str:
        return f"CAST(CONVERT(CHAR(8), {expression}, 112) AS INT)"

    def top(self, rows: int) -> str:
        return f"TOP {int(rows)} "

    def limit(self, rows: int) -> str:
        return ""


class MySqlDialect(PostgresDialect):
    """MySQL 8+: a schema is a database; the session runs with ANSI_QUOTES."""

    name = "mysql"
    param = "%s"
    types = {"text": "TEXT", "numeric": "DECIMAL(38,10)", "integer": "BIGINT", "timestamp": "DATETIME(6)", "date": "DATE", "key": "VARCHAR(64)"}

    def text(self, expression: str) -> str:
        return f"CAST({expression} AS CHAR)"

    def number_text(self, expression: str) -> str:
        return f"TRIM(TRAILING '.' FROM TRIM(TRAILING '0' FROM {self.text(expression)}))"

    def idiv(self, left: str, right: str) -> str:
        return f"{left} DIV {right}"

    def date_key(self, expression: str) -> str:
        return f"(YEAR({expression}) * 10000 + MONTH({expression}) * 100 + DAY({expression}))"  # no % here: the driver reads it as a parameter


class LakehouseDialect(PostgresDialect):
    """DuckDB reads the Delta tables of the lake; writes go to Delta through the lake target."""

    name = "lakehouse"
    param = "?"
    types = {"text": "VARCHAR", "numeric": "DECIMAL(38,10)", "integer": "BIGINT", "timestamp": "TIMESTAMP", "date": "DATE", "key": "VARCHAR"}

    def text(self, expression: str) -> str:
        return f"CAST({expression} AS VARCHAR)"

    def number_text(self, expression: str) -> str:
        return f"rtrim(rtrim({self.text(expression)}, '0'), '.')"

    def idiv(self, left: str, right: str) -> str:
        return f"{left} // {right}"

    def date_key(self, expression: str) -> str:
        return f"CAST(strftime({expression}, '%Y%m%d') AS INTEGER)"

    def adapt(self, kind: str, value: Any) -> Any:
        if value is None:
            return None
        if kind == "numeric":
            return Decimal(str(value)).quantize(Decimal("1e-10"))  # Delta column is decimal(38,10)
        return super().adapt(kind, value)


DIALECTS: dict[str, type[PostgresDialect]] = {
    "postgresql": PostgresDialect, "sqlite": SqliteDialect, "sqlserver": SqlServerDialect, "mysql": MySqlDialect,
    "lakehouse": LakehouseDialect,
}


def column_text(dialect: Any, model: dict[str, Any], table: str, column: str, prefix: str = "") -> str:
    """SQL text of a silver column; numeric codes come without the padding of the storage type."""
    kind = next((c["type"] for t in model.get("tables", []) if t["name"] == table for c in t["columns"] if c["name"] == column), "text")
    expression = f'{prefix}"{column}"'
    return str(dialect.number_text(expression) if kind == "numeric" else dialect.text(expression))
