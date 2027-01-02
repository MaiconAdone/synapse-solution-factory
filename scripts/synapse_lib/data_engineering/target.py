"""Writable target (PostgreSQL, SQL Server, MySQL; SQLite for tests and evals), always behind the DDL guard."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib.data_engineering.dialects import DIALECTS, MySqlDialect, PostgresDialect, SqliteDialect, SqlServerDialect  # noqa: F401
from scripts.synapse_lib.data_engineering.guard import DdlGuard, GuardRejected


class TargetError(ValueError):
    pass


def load_policy(root: Path) -> dict[str, Any]:
    path = root / "config" / "data_engineering_policy.json"
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / "config" / "data_engineering_policy.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8-sig"))
    return data


def snake(name: str) -> str:
    value = re.sub(r"[^0-9a-zA-Z]+", "_", name).strip("_").lower()
    return value if value and not value[0].isdigit() else f"c_{value}"


def _connect(spec: dict[str, Any], root: Path, environ: dict[str, str]) -> Any:
    if spec["engine"] == "sqlite":
        path = Path(spec["path"])
        path = path if path.is_absolute() else root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(path)
    user, password = environ.get(spec.get("user_env", "")), environ.get(spec.get("password_env", ""))
    if not user or not password:
        raise TargetError(f"target {spec['id']}: set the environment variables {spec.get('user_env')} and {spec.get('password_env')}")
    host = spec.get("host", "localhost")
    if spec["engine"] == "sqlserver":
        import pyodbc  # noqa: PLC0415 - optional driver, already used by the read-only connectors

        parts = [f"DRIVER={{{spec.get('odbc_driver', 'ODBC Driver 18 for SQL Server')}}}", f"SERVER={host},{spec.get('port', 1433)}",
                 f"DATABASE={spec['database']}", f"Encrypt={spec.get('encrypt', 'yes')}", f"UID={user}", f"PWD={password}"]
        if spec.get("trust_server_certificate") is True:  # local/test instance with a self-signed certificate
            parts.append("TrustServerCertificate=yes")
        return pyodbc.connect(";".join(parts), autocommit=False)
    if spec["engine"] == "mysql":
        import pymysql  # noqa: PLC0415

        connection = pymysql.connect(host=host, port=int(spec.get("port", 3306)), user=user, password=password, autocommit=False)
        with connection.cursor() as cursor:  # session setup, fixed text: double-quoted identifiers like every other dialect
            cursor.execute("SET SESSION sql_mode = CONCAT(@@SESSION.sql_mode, ',ANSI_QUOTES')")
        return connection
    import psycopg  # noqa: PLC0415

    return psycopg.connect(host=host, port=int(spec.get("port", 5432)), dbname=spec["database"], user=user, password=password)


def load_target(root: Path, target_id: str, policy: dict[str, Any]) -> dict[str, Any]:
    path = root / policy["project_files"]["targets"]
    if not path.exists():
        raise TargetError(f"{policy['project_files']['targets']} not found; copy {policy['project_files']['targets_template']} and confirm it in chat")
    targets = {item["id"]: item for item in json.loads(path.read_text(encoding="utf-8-sig")).get("targets", [])}
    if target_id not in targets:
        raise TargetError(f"unknown target {target_id}; declared: {sorted(targets)}")
    spec = targets[target_id]
    if spec.get("engine") not in policy["build_engines"]:
        raise TargetError(f"target engine {spec.get('engine')} cannot be built in phase {policy['phase']}; allowed: {policy['build_engines']}")
    if any(key in spec for key in ("password", "user")):
        raise TargetError("credentials go only as environment variable names (user_env/password_env)")
    if spec.get("engine") == "lakehouse":
        if not spec.get("path"):
            raise TargetError(f"target {target_id}: lakehouse needs 'path' (the lake folder)")
        lake = Path(spec["path"])
        lake = (lake if lake.is_absolute() else root / lake).resolve()
        if lake == root.resolve() or root.resolve() in lake.parents:
            raise TargetError("the lake folder must be outside the repository: client data never goes to Git")
    return spec


class Target:
    META_TABLES = {
        "de_runs": [("run_id", "text"), ("env", "text"), ("record", "text"), ("at", "text")],
        "de_objects": [("qualified", "text"), ("env", "text"), ("at", "text")],
        "de_rejections": [("run_id", "text"), ("env", "text"), ("gate", "text"), ("detail", "text"), ("at", "text")],
        "de_halt": [("active", "integer"), ("by_whom", "text"), ("reason", "text"), ("at", "text")],
        "de_watermarks": [("env", "text"), ("table_name", "text"), ("value", "text"), ("run_id", "text"), ("by_whom", "text"), ("at", "text")],
    }
    KEY_CHUNK = 500  # keys per IN list (SQL Server accepts at most 2100 parameters)

    def __init__(self, spec: dict[str, Any], root: Path, project: str, env: str, policy: dict[str, Any],
                 environ: dict[str, str] | None = None, connect: Callable[..., Any] | None = None) -> None:
        if env not in policy["environments"]:
            raise TargetError(f"unknown environment {env}")
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,30}", project):
            raise TargetError("project must be lowercase letters, digits and _ (2-31 chars)")
        self.spec, self.root, self.project, self.env, self.policy = spec, root, project, env, policy
        self.dialect = DIALECTS[spec["engine"]]()
        self.connection = (connect or _connect)(spec, root, environ if environ is not None else dict(os.environ))
        self.meta = policy["meta_schema"].format(project=project)
        self.rejections: list[str] = []
        self.owned: set[str] = set()
        self.guard = DdlGuard(policy, self.dialect, {self.schema(layer) for layer in policy["layers"]} | {self.meta}, env, self.owned)

    # --- names ---------------------------------------------------------------------------
    def schema(self, layer: str) -> str:
        return str(self.policy["schema_name"].format(project=self.project, env=self.env, layer=layer))

    def q(self, layer: str, table: str) -> str:
        return self.dialect.qualify(self.meta if layer == "meta" else self.schema(layer), table)

    # --- guarded execution -----------------------------------------------------------------
    def _guarded(self, sql: str) -> str:
        try:
            return self.guard.check(sql)
        except GuardRejected as error:
            self.rejections.append(str(error))
            raise

    def execute(self, sql: str, params: list[Any] | None = None) -> Any:
        cursor = self.connection.cursor()
        checked = self._guarded(sql)
        # without parameters the driver must not parse placeholders ('%' is the modulo operator in gold SQL)
        cursor.execute(checked, params) if params else cursor.execute(checked)
        return cursor

    def query(self, sql: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in self.execute(sql, params).fetchall()]

    def insert_rows(self, layer: str, table: str, columns: list[str], rows: list[list[Any]]) -> None:
        if not rows:
            return
        names = ", ".join(f'"{c}"' for c in columns)
        if self.dialect.name == "postgresql":
            cursor = self.connection.cursor()
            with cursor.copy(self._guarded(f"COPY {self.q(layer, table)} ({names}) FROM STDIN")) as copy:
                for row in rows:
                    copy.write_row(row)
            return
        marks = ", ".join(self.dialect.param for _ in columns)
        cursor = self.connection.cursor()
        if self.dialect.name == "sqlserver":
            cursor.fast_executemany = True
        cursor.executemany(self._guarded(f"INSERT INTO {self.q(layer, table)} ({names}) VALUES ({marks})"), rows)

    def commit(self) -> None:
        self.connection.commit()

    def rollback(self) -> None:
        self.connection.rollback()

    def close(self) -> None:
        self.connection.close()

    # --- objects -----------------------------------------------------------------------------
    def ensure_schemas(self, layers: list[str] | None = None) -> None:
        """Meta schema plus the layers in use (default: the core medallion layers)."""
        for schema in [self.meta, *(self.schema(layer) for layer in (layers or self.policy["core_layers"]))]:
            statement = self.dialect.create_schema(schema)
            exists = self.dialect.schema_exists_query(schema)
            if exists is not None:
                cursor = self.connection.cursor()  # catalog read, no project object referenced
                cursor.execute(*exists)
                if cursor.fetchall():
                    continue
            if statement:
                self.execute(statement)
        for name, columns in self.META_TABLES.items():
            self.create_table("meta", name, columns, replace=False)
        stamp = self.qualified_owned()
        self.owned.update(stamp)
        self.commit()

    def qualified_owned(self) -> set[str]:
        rows = self.query(f'SELECT "qualified" FROM {self.q("meta", "de_objects")} WHERE "env" = {self.dialect.param}', [self.env])
        return {row[0] for row in rows}

    def create_table(self, layer: str, table: str, columns: list[tuple[str, str]], replace: bool) -> bool:
        """Returns True when the table was created (or recreated) now, i.e. it starts empty."""
        schema = self.meta if layer == "meta" else self.schema(layer)
        qualified = f"{schema}.{table}"
        if replace and self.env == "dev" and qualified in self.owned:
            self.execute(f"DROP TABLE IF EXISTS {self.q(layer, table)}")
        body = ", ".join(f'"{name}" {self.dialect.types[kind]}' for name, kind in columns)
        created = not self.columns_of(layer, table)
        if created:
            self.execute(self.dialect.create_table(self.q(layer, table), body))
        if layer != "meta" and qualified not in self.owned:
            self.insert_rows("meta", "de_objects", ["qualified", "env", "at"], [[qualified, self.env, _now()]])
            self.owned.add(qualified)
        return created

    def add_columns(self, layer: str, table: str, columns: list[tuple[str, str]]) -> None:
        """Empty columns at the end of an own table; the rows already there stay as they are."""
        for name, kind in columns:
            self.execute(f'ALTER TABLE {self.q(layer, table)} ADD "{name}" {self.dialect.types[kind]}')

    def create_index(self, layer: str, table: str, column: str) -> None:
        """Index for key lookups of incremental loads; call right after the table was created."""
        digest = hashlib.sha256(f"{self.schema(layer)}.{table}.{column}".encode()).hexdigest()[:10]
        self.execute(f'CREATE INDEX "ix_{table[:40]}_{digest}" ON {self.q(layer, table)} ("{column}")')

    # --- incremental (phase 8d): lookups and upserts by key, no UPDATE or MERGE statement in SQL ----------
    def lookup(self, layer: str, table: str, key: str, keys: list[str], columns: list[str]) -> dict[str, tuple[Any, ...]]:
        found: dict[str, tuple[Any, ...]] = {}
        picked = ", ".join(f'"{c}"' for c in [key, *columns])
        for start in range(0, len(keys), self.KEY_CHUNK):
            chunk = keys[start:start + self.KEY_CHUNK]
            marks = ", ".join(self.dialect.param for _ in chunk)
            for row in self.query(f'SELECT {picked} FROM {self.q(layer, table)} WHERE "{key}" IN ({marks})', chunk):
                found[str(row[0])] = tuple(row[1:])
        return found

    def delete_keys(self, layer: str, table: str, key: str, keys: list[Any]) -> None:
        for start in range(0, len(keys), self.KEY_CHUNK):
            chunk = keys[start:start + self.KEY_CHUNK]
            self.execute(f'DELETE FROM {self.q(layer, table)} WHERE "{key}" IN ({", ".join(self.dialect.param for _ in chunk)})', chunk)

    def upsert_rows(self, layer: str, table: str, key: str, columns: list[str], rows: list[list[Any]]) -> None:
        """Replace the rows of these keys (delete + insert in the same transaction)."""
        if not rows:
            return
        position = columns.index(key)
        self.delete_keys(layer, table, key, [row[position] for row in rows])
        self.insert_rows(layer, table, columns, rows)

    def upsert_select(self, layer: str, table: str, key: str, columns: list[str], select: str, keys_select: str, params: list[Any]) -> None:
        """Replace the rows whose key comes out of keys_select with the rows of select (same parameters)."""
        self.execute(f'DELETE FROM {self.q(layer, table)} WHERE "{key}" IN ({keys_select})', params)
        names = ", ".join(f'"{c}"' for c in columns)
        self.execute(f"INSERT INTO {self.q(layer, table)} ({names}) {select}", params)

    def create_view(self, layer: str, name: str, select: str) -> None:
        """Views hold no data: dropped and recreated on every run (own objects only, any environment)."""
        qualified = f"{self.schema(layer)}.{name}"
        if qualified in self.owned:
            self.execute(f"DROP VIEW IF EXISTS {self.q(layer, name)}")
        self.execute(f"CREATE VIEW {self.q(layer, name)} AS {select}")
        if qualified not in self.owned:
            self.insert_rows("meta", "de_objects", ["qualified", "env", "at"], [[qualified, self.env, _now()]])
            self.owned.add(qualified)

    def drop_views(self, layer: str) -> None:
        prefix = f"{self.schema(layer)}."
        for qualified in sorted(q for q in self.owned if q.startswith(prefix)):
            self.execute(f"DROP VIEW IF EXISTS {self.q(layer, qualified[len(prefix):])}")

    def columns_of(self, layer: str, table: str) -> list[str]:
        schema = self.meta if layer == "meta" else self.schema(layer)
        sql, params = self.dialect.columns_query(schema, table)
        cursor = self.connection.cursor()  # catalog read, no project object referenced
        cursor.execute(sql, params)
        return [str(row[0]) for row in cursor.fetchall()]

    # --- halt ----------------------------------------------------------------------------------
    def halted(self) -> dict[str, Any] | None:
        rows = self.query(f'SELECT "active", "by_whom", "reason", "at" FROM {self.q("meta", "de_halt")} ORDER BY "at" DESC')
        if rows and rows[0][0]:
            return {"by": rows[0][1], "reason": rows[0][2], "at": rows[0][3]}
        return None

    def set_halt(self, active: bool, who: str, reason: str) -> None:
        self.insert_rows("meta", "de_halt", ["active", "by_whom", "reason", "at"], [[1 if active else 0, who, reason, _now()]])
        self.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
