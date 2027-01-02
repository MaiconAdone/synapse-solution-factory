"""Lakehouse target (phase 8c): every layer is a set of Delta tables in a local folder; DuckDB is the SQL engine.

The builder, the gates and the generators are the same as for the SQL targets: statements
still pass the DDL guard, and this target turns them into Delta operations (INSERT ... SELECT
runs in DuckDB and appends the result to Delta; DELETE and DROP become Delta delete and folder
removal). A path guard keeps every write inside <lake>/<project>/<env>/<layer> and
<lake>/<project>/meta, and removal only in dev and only on tables the engine created.

Bronze is partitioned by _load_date (the raw zone of the lake as Parquet files). Delta keeps
every version (time travel); optimize compacts files; vacuum deletes old files for good and
therefore needs an approver and at least the policy's minimum retention. Every write is
logged in the meta table de_writes. The DuckDB catalog file published at the end of a run
(views with delta_scan plus the mart views) is the SQL entry point for people and BI tools.
"""

from __future__ import annotations

import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib.data_engineering.guard import GuardRejected
from scripts.synapse_lib.data_engineering.target import Target, TargetError, _now

INSERT_SELECT = re.compile(r'^INSERT INTO "([^"]+)"\."([^"]+)" \(([^)]*)\) (SELECT .*)$', re.S | re.I)
DELETE_ALL = re.compile(r'^DELETE FROM "([^"]+)"\."([^"]+)"$', re.I)
DROP_TABLE = re.compile(r'^DROP TABLE IF EXISTS "([^"]+)"\."([^"]+)"$', re.I)
CREATE_VIEW = re.compile(r'^CREATE VIEW "([^"]+)"\."([^"]+)" AS (.*)$', re.S | re.I)
DROP_VIEW = re.compile(r'^DROP VIEW IF EXISTS "([^"]+)"\."([^"]+)"$', re.I)
LOAD_DATE = "_load_date"


class LakeError(RuntimeError):
    pass


def _modules() -> tuple[Any, Any, Any]:
    try:
        import duckdb  # noqa: PLC0415
        import pyarrow  # noqa: PLC0415
        import deltalake  # noqa: PLC0415
    except ImportError as error:
        raise TargetError("lakehouse needs duckdb, pyarrow and deltalake: pip install -r requirements-lake.txt "
                          "(python scripts/synapse_de.py doctor shows every install reference)") from error
    return duckdb, pyarrow, deltalake


def lake_root(spec: dict[str, Any], root: Path) -> Path:
    if not spec.get("path"):
        raise TargetError(f"target {spec.get('id')}: lakehouse needs 'path' (the lake folder, outside the repository)")
    path = Path(spec["path"])
    return (path if path.is_absolute() else root / path).resolve()


class _Rows:
    """Materialized result: DuckDB needs every result consumed before the next statement."""

    def __init__(self, rows: list[Any] | None = None) -> None:
        self.rows = rows or []

    def fetchall(self) -> list[Any]:
        return self.rows


class LakePathGuard:
    """Writes only inside the project folders of the run environment; removal only in dev, only own tables."""

    def __init__(self, base: Path, project: str, env: str, layers: list[str]) -> None:
        self.project_dir = (base / project).resolve()
        self.env = env
        self.allowed = [self.project_dir / env / layer for layer in layers] + [self.project_dir / "meta"]
        self.catalog = self.project_dir / env / "catalog.duckdb"

    def check(self, path: Path, action: str, owned: bool = False) -> Path:
        resolved = path.resolve()
        if resolved == self.catalog and action == "write":
            return resolved
        if not any(resolved == folder or folder in resolved.parents for folder in self.allowed):
            raise GuardRejected(f"lake path outside the project folders of {self.env}: {resolved}")
        if action == "remove":
            if self.env != "dev":
                raise GuardRejected("removing lake tables is allowed only in dev")
            if not owned:
                raise GuardRejected(f"remove only tables created by the engine: {resolved}")
        return resolved


class LakeTarget(Target):
    META_TABLES = {**Target.META_TABLES, "de_writes": [("qualified", "text"), ("env", "text"), ("operation", "text"), ("rows", "integer"), ("at", "text")]}

    def __init__(self, spec: dict[str, Any], root: Path, project: str, env: str, policy: dict[str, Any],
                 environ: dict[str, str] | None = None, connect: Callable[..., Any] | None = None) -> None:
        self.duckdb, self.pa, self.deltalake = _modules()
        self.base = lake_root(spec, root)
        self.views: dict[str, str] = {}  # "schema.view" -> CREATE VIEW sql (for the published catalog)
        self.pending_writes: list[list[Any]] = []
        super().__init__(spec, root, project, env, policy, environ, connect or (lambda *args: self.duckdb.connect()))
        self.paths = LakePathGuard(self.base, project, env, policy["layers"])
        self.layer_of = {self.schema(layer): layer for layer in policy["layers"]} | {self.meta: "meta"}
        for schema in self.layer_of:
            self.connection.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        for schema in self.layer_of:
            folder = self.folder(schema)
            if folder.exists():
                for table in sorted(p.name for p in folder.iterdir() if (p / "_delta_log").exists()):
                    self._register(schema, table)

    # --- paths and registration ------------------------------------------------------------
    def folder(self, schema: str) -> Path:
        layer = self.layer_of[schema]
        return self.base / self.project / ("meta" if layer == "meta" else f"{self.env}/{layer}")

    def path(self, schema: str, table: str) -> Path:
        if schema not in self.layer_of:
            raise GuardRejected(f"schema outside the project: {schema}")
        return self.folder(schema) / table

    def _exists(self, schema: str, table: str) -> bool:
        return (self.path(schema, table) / "_delta_log").exists()

    def _register(self, schema: str, table: str) -> None:
        """The view reads the Parquet files of the current Delta version with DuckDB's own reader
        (merge writes text as string_view; the reader takes both kinds)."""
        files = self.deltalake.DeltaTable(str(self.path(schema, table))).file_uris()
        fields = self._arrow_schema(schema, table)
        if not files:
            name = f"__{schema}__{table}"
            self.connection.register(name, fields.empty_table())
            self.connection.execute(f'CREATE OR REPLACE VIEW "{schema}"."{table}" AS SELECT * FROM "{name}"')
            return
        listing = ", ".join("'" + f.replace("'", "''") + "'" for f in files)
        hive = "true" if self.layer_of[schema] == "bronze" else "false"
        columns = ", ".join(f'"{field.name}"' for field in fields)
        reader = f"read_parquet([{listing}], hive_partitioning = {hive}, hive_types_autocast = false, union_by_name = true)"
        present = {row[0] for row in self.connection.execute(f"DESCRIBE SELECT * FROM {reader}").fetchall()} if self.layer_of[schema] == "bronze" else None
        if present is not None and any(field.name not in present for field in fields):  # column just added: no file has it yet
            name = f"__{schema}__{table}"
            self.connection.register(name, fields.empty_table())
            reader = f'(SELECT * FROM "{name}" UNION ALL BY NAME SELECT * FROM {reader})'
        self.connection.execute(f'CREATE OR REPLACE VIEW "{schema}"."{table}" AS SELECT {columns} FROM {reader}')

    def _arrow_schema(self, schema: str, table: str) -> Any:
        return self.deltalake.DeltaTable(str(self.path(schema, table))).to_pyarrow_dataset().schema

    def _arrow_type(self, kind: str) -> Any:
        pa = self.pa
        return {"text": pa.string(), "key": pa.string(), "numeric": pa.decimal128(38, 10), "integer": pa.int64(),
                "timestamp": pa.timestamp("us"), "date": pa.date32()}[kind]

    # --- writes --------------------------------------------------------------------------------
    def _append(self, schema: str, table: str, columns: list[str], data: Any) -> int:
        """data: pyarrow table or list of rows; aligned to the Delta schema (missing columns null, _load_date filled)."""
        path = self.paths.check(self.path(schema, table), "write")
        aligned = self._aligned(schema, table, columns, data)
        if aligned is None:
            return 0
        self.deltalake.write_deltalake(str(path), aligned, mode="append")
        self._register(schema, table)
        if self.layer_of[schema] != "meta":
            self.pending_writes.append([f"{schema}.{table}", self.env, "append", aligned.num_rows, _now()])
        return int(aligned.num_rows)

    def _aligned(self, schema: str, table: str, columns: list[str], data: Any) -> Any:
        target = self._arrow_schema(schema, table)
        if isinstance(data, list):
            rows = data
            values = {name: [row[i] for row in rows] for i, name in enumerate(columns)}
            count = len(rows)
        else:
            values = {name: data.column(i) for i, name in enumerate(columns)}
            count = data.num_rows
        if not count:
            return None
        arrays = []
        for field in target:
            if field.name in values:
                column = values[field.name]
                array = self.pa.array(column, type=field.type) if isinstance(column, list) else column.cast(field.type)
            elif field.name == LOAD_DATE:
                array = self.pa.array([datetime.now(timezone.utc).date().isoformat()] * count, type=field.type)
            else:
                array = self.pa.nulls(count, type=field.type)
            arrays.append(array)
        return self.pa.Table.from_arrays(arrays, schema=target)

    def _merge(self, schema: str, table: str, key: str, columns: list[str], data: Any) -> int:
        """Upsert by key with the Delta merge: one atomic commit (matched rows replaced, new rows inserted)."""
        path = self.paths.check(self.path(schema, table), "write")
        aligned = self._aligned(schema, table, columns, data)
        if aligned is None:
            return 0
        (self.deltalake.DeltaTable(str(path))
         .merge(source=aligned, predicate=f't."{key}" = s."{key}"', source_alias="s", target_alias="t")
         .when_matched_update_all().when_not_matched_insert_all().execute())
        self._register(schema, table)
        self.pending_writes.append([f"{schema}.{table}", self.env, "merge", aligned.num_rows, _now()])
        return int(aligned.num_rows)

    # --- incremental (phase 8d) -----------------------------------------------------------------
    def create_index(self, layer: str, table: str, column: str) -> None:
        return None  # Delta files have no secondary index; key lookups join in DuckDB

    def lookup(self, layer: str, table: str, key: str, keys: list[str], columns: list[str]) -> dict[str, tuple[Any, ...]]:
        if not keys:
            return {}
        picked = ", ".join(f't."{c}"' for c in [key, *columns])
        self._guarded(f'SELECT {picked} FROM {self.q(layer, table)} t')
        self.connection.register("__lookup_keys", self.pa.table({"k": self.pa.array(keys, type=self.pa.string())}))
        try:
            rows = self.connection.execute(f'SELECT {picked} FROM {self.q(layer, table)} t JOIN "__lookup_keys" l ON l."k" = t."{key}"').fetchall()
        finally:
            self.connection.unregister("__lookup_keys")
        return {str(row[0]): tuple(row[1:]) for row in rows}

    def delete_keys(self, layer: str, table: str, key: str, keys: list[Any]) -> None:
        schema = self.schema(layer)
        self._guarded(f'DELETE FROM {self.q(layer, table)} WHERE "{key}" IN (?)')
        path = self.paths.check(self.path(schema, table), "write")
        for start in range(0, len(keys), self.KEY_CHUNK):
            chunk = keys[start:start + self.KEY_CHUNK]
            literals = ", ".join(str(int(k)) if isinstance(k, int) else "'" + str(k).replace("'", "''") + "'" for k in chunk)
            self.deltalake.DeltaTable(str(path)).delete(f'"{key}" IN ({literals})')
        self._register(schema, table)
        self.pending_writes.append([f"{schema}.{table}", self.env, "delete keys", len(keys), _now()])

    def upsert_rows(self, layer: str, table: str, key: str, columns: list[str], rows: list[list[Any]]) -> None:
        if rows:
            self._guarded(f'INSERT INTO {self.q(layer, table)} ("{key}") VALUES (?)')
            self._merge(self.schema(layer), table, key, columns, rows)

    def upsert_select(self, layer: str, table: str, key: str, columns: list[str], select: str, keys_select: str, params: list[Any]) -> None:
        self._guarded(f"INSERT INTO {self.q(layer, table)} {select}")
        result = self.connection.sql(select, params=params or None).to_arrow_table()
        self._merge(self.schema(layer), table, key, columns, result)

    def execute(self, sql: str, params: list[Any] | None = None) -> Any:
        flat = " ".join(self._guarded(sql).split())
        checked = flat
        if flat.upper().startswith("CREATE SCHEMA"):
            self.connection.execute(checked)
            return _Rows()
        if match := INSERT_SELECT.match(flat):
            schema, table, columns, select = match.groups()
            result = self.connection.sql(select, params=params or None).to_arrow_table()
            self._append(schema, table, [c.strip().strip('"') for c in columns.split(",")], result)
            return _Rows()
        if match := DELETE_ALL.match(flat):
            schema, table = match.groups()
            path = self.paths.check(self.path(schema, table), "write")
            if self._exists(schema, table):
                self.deltalake.DeltaTable(str(path)).delete()
                self._register(schema, table)
                self.pending_writes.append([f"{schema}.{table}", self.env, "delete", None, _now()])
            return _Rows()
        if match := DROP_TABLE.match(flat):
            schema, table = match.groups()
            path = self.paths.check(self.path(schema, table), "remove", owned=f"{schema}.{table}" in self.owned)
            shutil.rmtree(path, ignore_errors=True)
            self.connection.execute(f'DROP VIEW IF EXISTS "{schema}"."{table}"')
            self.pending_writes.append([f"{schema}.{table}", self.env, "drop", None, _now()])
            return _Rows()
        if match := CREATE_VIEW.match(flat):
            self.connection.execute(checked)
            self.views[f"{match.group(1)}.{match.group(2)}"] = flat
            return _Rows()
        if match := DROP_VIEW.match(flat):
            self.connection.execute(checked)
            self.views.pop(f"{match.group(1)}.{match.group(2)}", None)
            return _Rows()
        if flat.upper().startswith("SELECT"):
            return _Rows(self.connection.execute(checked, params or []).fetchall())
        raise GuardRejected(f"statement not supported by the lakehouse target: {flat[:40]}")

    def insert_rows(self, layer: str, table: str, columns: list[str], rows: list[list[Any]]) -> None:
        if not rows:
            return
        names = ", ".join(f'"{c}"' for c in columns)
        self._guarded(f"INSERT INTO {self.q(layer, table)} ({names}) VALUES ({', '.join('?' for _ in columns)})")
        schema = self.meta if layer == "meta" else self.schema(layer)
        self._append(schema, table, columns, rows)

    def create_table(self, layer: str, table: str, columns: list[tuple[str, str]], replace: bool) -> bool:
        schema = self.meta if layer == "meta" else self.schema(layer)
        qualified = f"{schema}.{table}"
        if replace and self.env == "dev" and qualified in self.owned:
            self.execute(f"DROP TABLE IF EXISTS {self.q(layer, table)}")
        body = ", ".join(f'"{name}" {self.dialect.types[kind]}' for name, kind in columns)
        self._guarded(self.dialect.create_table(self.q(layer, table), body))
        created = not self._exists(schema, table)
        if created:
            path = self.paths.check(self.path(schema, table), "write")
            fields = [(name, self._arrow_type(kind)) for name, kind in columns]
            partition = None
            if layer == "bronze":  # raw zone: Parquet files partitioned by load date
                fields.append((LOAD_DATE, self.pa.string()))
                partition = [LOAD_DATE]
            self.deltalake.DeltaTable.create(str(path), schema=self.pa.schema(fields), partition_by=partition, mode="ignore")
        self._register(schema, table)
        if layer != "meta" and qualified not in self.owned:
            self.insert_rows("meta", "de_objects", ["qualified", "env", "at"], [[qualified, self.env, _now()]])
            self.owned.add(qualified)
        return created

    def add_columns(self, layer: str, table: str, columns: list[tuple[str, str]]) -> None:
        schema = self.schema(layer)
        for name, kind in columns:
            self._guarded(f'ALTER TABLE {self.q(layer, table)} ADD "{name}" {self.dialect.types[kind]}')
        path = self.paths.check(self.path(schema, table), "write")
        fields = [self.deltalake.Field(name, self.deltalake.schema.PrimitiveType({"text": "string", "key": "string", "integer": "long"}[kind])) for name, kind in columns]
        self.deltalake.DeltaTable(str(path)).alter.add_columns(fields)
        self._register(schema, table)

    def ensure_schemas(self, layers: list[str] | None = None) -> None:
        for layer in layers or self.policy["core_layers"]:
            self.folder(self.schema(layer)).mkdir(parents=True, exist_ok=True)
        self.folder(self.meta).mkdir(parents=True, exist_ok=True)
        for name, columns in self.META_TABLES.items():
            self.create_table("meta", name, columns, replace=False)
        self.owned.update(self.qualified_owned())
        self.commit()

    def columns_of(self, layer: str, table: str) -> list[str]:
        schema = self.meta if layer == "meta" else self.schema(layer)
        rows = self.connection.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = ? AND table_name = ? "
                                       "ORDER BY ordinal_position", [schema, table]).fetchall()
        return [str(row[0]) for row in rows]

    def commit(self) -> None:
        """Delta commits every write atomically; here the write log is flushed to meta."""
        if self.pending_writes and self._exists(self.meta, "de_writes"):
            writes, self.pending_writes = self.pending_writes, []
            self._append(self.meta, "de_writes", ["qualified", "env", "operation", "rows", "at"], writes)

    def rollback(self) -> None:
        """No multi-table transaction in Delta: a failed run leaves its partial batch, and the gates reject the run."""
        self.pending_writes.append(["(run)", self.env, "rollback requested", None, _now()])

    def close(self) -> None:
        self.connection.close()

    # --- catalog and maintenance ---------------------------------------------------------------
    def tables(self) -> list[tuple[str, str]]:
        out = []
        for schema in self.layer_of:
            folder = self.folder(schema)
            if folder.exists():
                out += [(schema, p.name) for p in sorted(folder.iterdir()) if (p / "_delta_log").exists()]
        return out

    def publish_catalog(self) -> dict[str, Any]:
        """DuckDB file with a delta_scan view per table and the mart views: the SQL entry point of the lakehouse."""
        path = self.paths.check(self.paths.catalog, "write")
        temp = path.with_suffix(".tmp")
        temp.unlink(missing_ok=True)
        catalog = self.duckdb.connect(str(temp))
        try:
            try:
                catalog.execute("LOAD delta")
            except Exception:  # noqa: BLE001 - first use downloads the extension once
                try:
                    catalog.execute("INSTALL delta")
                    catalog.execute("LOAD delta")
                except Exception as error:  # noqa: BLE001
                    return {"published": False, "reason": f"duckdb delta extension unavailable: {type(error).__name__}",
                            "install": "python scripts/synapse_de.py doctor"}
            for schema in self.layer_of:
                catalog.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
            tables = self.tables()
            for schema, table in tables:
                catalog.execute(f"CREATE VIEW \"{schema}\".\"{table}\" AS SELECT * FROM delta_scan('{self.path(schema, table).as_posix()}')")
            for sql in self.views.values():
                catalog.execute(sql)
        finally:
            catalog.close()
        temp.replace(path)
        return {"published": True, "path": path.as_posix(), "tables": len(tables), "views": len(self.views)}

    def optimize(self) -> list[dict[str, Any]]:
        out = []
        for schema, table in self.tables():
            if self.layer_of[schema] == "meta":
                continue
            path = self.paths.check(self.path(schema, table), "write")
            metrics = self.deltalake.DeltaTable(str(path)).optimize.compact()
            self._register(schema, table)
            out.append({"table": f"{schema}.{table}", "files_removed": metrics.get("numFilesRemoved"), "files_added": metrics.get("numFilesAdded")})
            self.pending_writes.append([f"{schema}.{table}", self.env, "optimize", None, _now()])
        self.commit()
        return out

    def vacuum(self, retention_days: int, approver: str, named_approvers: list[str], dry_run: bool = True) -> list[dict[str, Any]]:
        rules = self.policy["lakehouse"]["vacuum"]
        if retention_days < int(rules["min_retention_days"]):
            raise GuardRejected(f"vacuum retention must be at least {rules['min_retention_days']} days")
        if not approver.strip():
            raise GuardRejected("vacuum deletes old versions for good: it needs --approver")
        if self.env == "prod" and approver not in named_approvers:
            raise GuardRejected(f"{approver!r} is not a named production approver")
        out = []
        for schema, table in self.tables():
            path = self.paths.check(self.path(schema, table), "write")
            files = self.deltalake.DeltaTable(str(path)).vacuum(retention_hours=retention_days * 24, dry_run=dry_run, enforce_retention_duration=True)
            out.append({"table": f"{schema}.{table}", "files": len(files)})
            if not dry_run:
                self._register(schema, table)
                self.pending_writes.append([f"{schema}.{table}", self.env, f"vacuum by {approver}", len(files), _now()])
        self.commit()
        return out

    def history(self, layer: str, table: str, limit: int = 20) -> list[dict[str, Any]]:
        schema = self.meta if layer == "meta" else self.schema(layer)
        if not self._exists(schema, table):
            raise LakeError(f"no Delta table {schema}.{table}")
        return list(self.deltalake.DeltaTable(str(self.path(schema, table))).history(limit))

    def read_version(self, layer: str, table: str, version: int) -> Any:
        """Time travel: the table as it was at a Delta version (pyarrow table)."""
        schema = self.meta if layer == "meta" else self.schema(layer)
        return self.deltalake.DeltaTable(str(self.path(schema, table)), version=version).to_pyarrow_table()


def open_target(spec: dict[str, Any], root: Path, project: str, env: str, policy: dict[str, Any],
                environ: dict[str, str] | None = None) -> Target:
    if spec.get("engine") == "lakehouse":
        return LakeTarget(spec, root, project, env, policy, environ)
    return Target(spec, root, project, env, policy, environ)
