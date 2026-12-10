"""Writable target (PostgreSQL; SQLite for tests and evals), always behind the DDL guard."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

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


class PostgresDialect:
    name = "postgresql"
    param = "%s"
    types = {"text": "TEXT", "numeric": "NUMERIC", "integer": "BIGINT", "timestamp": "TIMESTAMP", "date": "DATE"}
    _object = re.compile(r'"([a-z0-9_]+)"\."([A-Za-z0-9_]+)"')

    def qualify(self, schema: str, table: str) -> str:
        return f'"{schema}"."{table}"'

    def create_schema(self, schema: str) -> str | None:
        return f'CREATE SCHEMA IF NOT EXISTS "{schema}"'

    def schema_of_create(self, sql: str) -> str:
        match = re.search(r'CREATE SCHEMA IF NOT EXISTS "([^"]+)"', sql, re.IGNORECASE)
        return match.group(1) if match else ""

    def referenced_objects(self, sql: str) -> list[tuple[str, str]]:
        return self._object.findall(sql)

    def date_key(self, expression: str) -> str:
        return f"CAST(to_char({expression}, 'YYYYMMDD') AS INTEGER)"

    def columns_query(self, schema: str, table: str) -> tuple[str, list[Any]]:
        return "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s", [schema, table]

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
    types = {"text": "TEXT", "numeric": "REAL", "integer": "INTEGER", "timestamp": "TEXT", "date": "TEXT"}
    _object = re.compile(r'"([a-z0-9_]+?)__([A-Za-z0-9_]+)"')

    def qualify(self, schema: str, table: str) -> str:
        return f'"{schema}__{table}"'

    def create_schema(self, schema: str) -> str | None:
        return None  # one file, schema is a name prefix

    def date_key(self, expression: str) -> str:
        return f"CAST(strftime('%Y%m%d', {expression}) AS INTEGER)"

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


DIALECTS = {"postgresql": PostgresDialect, "sqlite": SqliteDialect}


def _connect(spec: dict[str, Any], root: Path, environ: dict[str, str]) -> Any:
    if spec["engine"] == "sqlite":
        path = Path(spec["path"])
        path = path if path.is_absolute() else root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(path)
    import psycopg  # noqa: PLC0415 - optional driver, already used by the read-only connectors

    user, password = environ.get(spec.get("user_env", "")), environ.get(spec.get("password_env", ""))
    if not user or not password:
        raise TargetError(f"target {spec['id']}: set the environment variables {spec.get('user_env')} and {spec.get('password_env')}")
    return psycopg.connect(host=spec.get("host", "localhost"), port=int(spec.get("port", 5432)), dbname=spec["database"], user=user, password=password)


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
    return spec


class Target:
    META_TABLES = {
        "de_runs": [("run_id", "text"), ("env", "text"), ("record", "text"), ("at", "text")],
        "de_objects": [("qualified", "text"), ("env", "text"), ("at", "text")],
        "de_rejections": [("run_id", "text"), ("env", "text"), ("gate", "text"), ("detail", "text"), ("at", "text")],
        "de_halt": [("active", "integer"), ("by_whom", "text"), ("reason", "text"), ("at", "text")],
    }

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
        self.connection.cursor().executemany(self._guarded(f"INSERT INTO {self.q(layer, table)} ({names}) VALUES ({marks})"), rows)

    def commit(self) -> None:
        self.connection.commit()

    def rollback(self) -> None:
        self.connection.rollback()

    def close(self) -> None:
        self.connection.close()

    # --- objects -----------------------------------------------------------------------------
    def ensure_schemas(self) -> None:
        for schema in [self.meta, *(self.schema(layer) for layer in self.policy["layers"])]:
            statement = self.dialect.create_schema(schema)
            if statement:
                self.execute(statement)
        for name, columns in self.META_TABLES.items():
            self.create_table("meta", name, columns, replace=False)
        stamp = self.qualified_owned()
        self.owned.update(stamp)
        self.commit()

    def qualified_owned(self) -> set[str]:
        rows = self.query(f"SELECT qualified FROM {self.q('meta', 'de_objects')} WHERE env = {self.dialect.param}", [self.env])
        return {row[0] for row in rows}

    def create_table(self, layer: str, table: str, columns: list[tuple[str, str]], replace: bool) -> None:
        schema = self.meta if layer == "meta" else self.schema(layer)
        qualified = f"{schema}.{table}"
        if replace and self.env == "dev" and qualified in self.owned:
            self.execute(f"DROP TABLE IF EXISTS {self.q(layer, table)}")
        body = ", ".join(f'"{name}" {self.dialect.types[kind]}' for name, kind in columns)
        self.execute(f"CREATE TABLE IF NOT EXISTS {self.q(layer, table)} ({body})")
        if layer != "meta" and qualified not in self.owned:
            self.insert_rows("meta", "de_objects", ["qualified", "env", "at"], [[qualified, self.env, _now()]])
            self.owned.add(qualified)

    def columns_of(self, layer: str, table: str) -> list[str]:
        schema = self.meta if layer == "meta" else self.schema(layer)
        sql, params = self.dialect.columns_query(schema, table)
        cursor = self.connection.cursor()  # catalog read, no project object referenced
        cursor.execute(sql, params)
        return [str(row[0]) for row in cursor.fetchall()]

    # --- halt ----------------------------------------------------------------------------------
    def halted(self) -> dict[str, Any] | None:
        rows = self.query(f"SELECT active, by_whom, reason, at FROM {self.q('meta', 'de_halt')} ORDER BY at DESC")
        if rows and rows[0][0]:
            return {"by": rows[0][1], "reason": rows[0][2], "at": rows[0][3]}
        return None

    def set_halt(self, active: bool, who: str, reason: str) -> None:
        self.insert_rows("meta", "de_halt", ["active", "by_whom", "reason", "at"], [[1 if active else 0, who, reason, _now()]])
        self.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
