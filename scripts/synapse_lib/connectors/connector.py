"""Read-only connectors to company databases (config/data_sources_policy.json).

Three read-only layers: ``QueryGuard`` (one SELECT/WITH, no write/admin keywords,
allowlisted tables), a read-only session per engine with rollback after every
query, and the read-only database login the policy requires. Rows are capped,
masked (sensitive column names and secrets/PII in values) and every access is
audited without row values, credentials or parameters. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from scripts.synapse_lib.agent_harness import redact
from scripts.synapse_lib.connectors.engines import ConnectorError, Engine, environment, get_engine
from scripts.synapse_lib.connectors.guard import QueryGuard, QueryRejected, bind_parameters, check_identifier, table_allowed


def load_policy(root: Path) -> dict[str, Any]:
    path = root / "config" / "data_sources_policy.json"
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / "config" / "data_sources_policy.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool
    duration_ms: float

    def as_dict(self) -> dict[str, Any]:
        return {"columns": self.columns, "rows": self.rows, "row_count": len(self.rows), "truncated": self.truncated, "duration_ms": self.duration_ms}


def validate_sources(document: dict[str, Any], policy: dict[str, Any]) -> list[str]:
    """Problems in a sources file; an empty list means it can be used."""
    problems: list[str] = []
    forbidden = set(policy["credentials"]["forbidden_source_keys"])
    guard = QueryGuard(policy["query_rules"])
    ids = [source.get("id") for source in document.get("sources", [])]
    if len(ids) != len(set(ids)):
        problems.append("duplicate source ids")
    for source in document.get("sources", []):
        name = source.get("id", "<sem id>")
        leaked = sorted(forbidden & {key.lower() for key in source})
        if leaked:
            problems.append(f"{name}: credentials must come from environment variables, remove keys {leaked}")
        if source.get("engine") not in policy["engines"]:
            problems.append(f"{name}: unsupported engine {source.get('engine')}")
        extra = source.get("sensitive_columns", [])
        if not isinstance(extra, list) or not all(isinstance(item, str) and item for item in extra):
            problems.append(f"{name}: sensitive_columns must be a list of column names or name fragments")
        for option in ("optional_columns", "historical_tables", "pii_scan_exclude"):
            listed = source.get(option, [])
            if not isinstance(listed, list) or not all(isinstance(item, str) and item for item in listed):
                problems.append(f"{name}: {option} must be a list of names")
        if not source.get("allowed_tables"):
            problems.append(f"{name}: allowed_tables is required (read-only allowlist)")
        for query_name, sql in source.get("named_queries", {}).items():
            if not isinstance(sql, str):
                problems.append(f"{name}.{query_name}: a named query is the SELECT text, like \"vendas\": \"SELECT ...\"")
                continue
            try:
                guard.check(sql, source.get("allowed_tables", []))
            except QueryRejected as error:
                problems.append(f"{name}.{query_name}: {error}")
    return problems


def load_sources(root: Path, policy: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    policy = policy or load_policy(root)
    path = root / policy["sources_file"]
    if not path.exists():
        raise ConnectorError(f"{policy['sources_file']} not found; copy {policy['reference_implementation']['sources_template']} and fill it")
    document = json.loads(path.read_text(encoding="utf-8-sig"))
    problems = validate_sources(document, policy)
    if problems:
        raise ConnectorError("; ".join(problems))
    return {source["id"]: source for source in document["sources"]}


@dataclass
class ReadOnlyConnector:
    source: dict[str, Any]
    policy: dict[str, Any]
    root: Path
    actor: str = "cli"
    environ: dict[str, str] = field(default_factory=environment)
    connect: Callable[..., Any] | None = None

    def __post_init__(self) -> None:
        self.engine: Engine = get_engine(self.source["engine"])
        self.guard = QueryGuard(self.policy["query_rules"])
        self.allowed = list(self.source.get("allowed_tables", []))
        self.limits = self.policy["limits"]
        # policy patterns plus the source's own personal-data columns (names, plates, ids...)
        patterns = [*self.policy["masking"]["sensitive_column_patterns"], *self.source.get("sensitive_columns", [])]
        # "=NAME" matches the whole column name only (e.g. =SEGURADO must not mask SEGURADORA); "^NAME" matches its start
        self._masked_columns: dict[str, bool] = {}
        self._sensitive = re.compile(
            "|".join(f"^{re.escape(p[1:])}$" if p.startswith("=") else f"^{re.escape(p[1:])}" if p.startswith("^") else re.escape(p) for p in patterns), re.IGNORECASE
        )
        self._connection: Any = None

    # --- public, read-only operations -------------------------------------------------
    def list_tables(self) -> list[dict[str, str]]:
        result = self._execute(self.engine.tables_sql, {}, "catalog", mask=False)
        tables = [{"schema": str(row[0]), "table": str(row[1]), "type": str(row[2])} for row in result.rows]
        return [item for item in tables if table_allowed(f"{item['schema']}.{item['table']}", self.allowed) or table_allowed(item["table"], self.allowed)]

    def describe_table(self, table: str) -> list[dict[str, Any]]:
        check_identifier(table, self.allowed)
        schema, _, name = table.rpartition(".")
        result = self._execute(self.engine.columns_sql, {"schema": schema or "main", "table": name}, "catalog", mask=False)
        return [
            {"column": str(row[0]), "type": str(row[1]), "nullable": str(row[2]).upper() in {"YES", "Y", "TRUE", "1"}, "sensitive": bool(self._sensitive.search(str(row[0])))}
            for row in result.rows
        ]

    def list_constraints(self) -> list[dict[str, Any]]:
        """Primary keys, unique keys and foreign keys of the allowlisted tables, from the database catalog."""
        if not self.engine.constraints_sql:
            return []
        rows = self._execute(self.engine.constraints_sql, {}, "catalog", mask=False, max_rows=200_000).rows

        def named(schema: Any, table: Any) -> str:
            full = f"{schema}.{table}"
            return str(table) if schema in (None, "", "main") or not table_allowed(full, self.allowed) else full

        grouped: dict[tuple[str, ...], list[list[Any]]] = {}
        for row in rows:
            grouped.setdefault((str(row[0]), str(row[1]), str(row[2]), str(row[3])), []).append(row)
        found = []
        for (kind, schema, table, name), parts in grouped.items():
            parts.sort(key=lambda row: int(row[5] or 0))
            own = named(schema, table)
            if not table_allowed(own, self.allowed) or any(row[4] is None for row in parts):  # expression index: not a column key
                continue
            item: dict[str, Any] = {"kind": kind, "table": own, "name": name, "columns": [str(row[4]) for row in parts]}
            if kind == "FK":
                item["ref_table"] = named(parts[0][6], parts[0][7])
                item["ref_columns"] = [None if row[8] is None else str(row[8]) for row in parts]
            found.append(item)
        keys = {item["table"]: item["columns"] for item in found if item["kind"] == "PK"}
        for item in found:
            if item["kind"] == "FK" and None in item["ref_columns"]:  # SQLite: REFERENCES parent without naming the column
                item["ref_columns"] = keys.get(item["ref_table"], [])
        return [item for item in found if item["kind"] != "FK" or len(item["ref_columns"]) == len(item["columns"])]

    def sample_rows(self, table: str, limit: int | None = None) -> QueryResult:
        check_identifier(table, self.allowed)
        size = min(int(limit or self.limits["sample_rows"]), int(self.limits["sample_rows"]))
        return self._execute(self.engine.sample_sql(self.engine.quote_table(table), size), {}, "sample")

    def run_named(self, query_name: str, params: dict[str, Any] | None = None, max_rows: int | None = None) -> QueryResult:
        queries = self.source.get("named_queries", {})
        if query_name not in queries:
            raise ConnectorError(f"unknown named query {query_name}; declared: {sorted(queries)}")
        sql = self.guard.check(queries[query_name], self.allowed)
        return self._execute(sql, params or {}, f"named:{query_name}", max_rows=max_rows)

    def run_query(self, sql: str, params: dict[str, Any] | None = None, max_rows: int | None = None) -> QueryResult:
        """Ad-hoc SELECT for humans (CLI); agents use catalog tools and named queries only."""
        return self._execute(self.guard.check(sql, self.allowed), params or {}, "adhoc", max_rows=max_rows)

    def iter_batches(self, table: str, batch_rows: int, max_rows: int, columns: list[str] | None = None,
                     watermark: str | None = None, since: Any = None) -> Iterator[tuple[list[str], list[list[Any]]]]:
        """Governed streaming read of an allowlisted table (data engineering loads).

        Same guarantees as every other read: allowlist, SQL guard, read-only session, masking
        and one audit record; rows arrive in batches so millions of rows never sit in memory.
        Incremental loads (phase 8d): `columns` reads only those columns (key scans) and
        `watermark` reads rows with a non-null watermark >= `since` (all of them when None),
        ordered by it so a load can stop at the row limit and resume from the last value.
        """
        check_identifier(table, self.allowed)
        for name in [*(columns or []), *([watermark] if watermark else [])]:
            if not re.match(r"^[A-Za-z_][\w$#]*$", name):
                raise QueryRejected(f"invalid column identifier: {name!r}")
        select = ", ".join(self.engine.quote(name) for name in columns) if columns else "*"
        statement = f"SELECT {select} FROM {self.engine.quote_table(table)}"
        bound: Any = None
        if watermark:
            column = self.engine.quote(watermark)
            condition = f"{column} IS NOT NULL" + (f" AND {column} >= :since" if since is not None else "")
            statement, bound = bind_parameters(f"{statement} WHERE {condition} ORDER BY {column}", {"since": since} if since is not None else {}, self.engine.paramstyle)
        sql = self.guard.check(statement, self.allowed)
        connection = self._open()
        started = time.monotonic()
        cursor = self.engine.stream_cursor(connection)
        total = 0
        try:
            for statement in self.engine.per_query_setup:
                cursor.execute(statement)
            if bound:
                cursor.execute(sql, bound)
            else:
                cursor.execute(sql)
            names = [str(item[0]) for item in (cursor.description or [])]
            while total < max_rows:
                fetched = cursor.fetchmany(min(batch_rows, max_rows - total))
                if not fetched:
                    break
                total += len(fetched)
                yield names, [self._mask(names, list(row)) for row in fetched]
        finally:
            self._finish(cursor, connection)
            self._audit("stream", sql, QueryResult([], [[]] * total, total >= max_rows, round((time.monotonic() - started) * 1000, 3)))

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    # --- internals ------------------------------------------------------------------------
    def _open(self) -> Any:
        if self._connection is None:
            opener = self.connect or self.engine.connect
            self._connection = opener(self.source, self.environ, self.root, int(self.limits["timeout_seconds"]))
            cursor = self._connection.cursor()
            for statement in self.engine.session_setup:
                cursor.execute(statement)
            cursor.close()
        return self._connection

    def _finish(self, cursor: Any, connection: Any) -> None:
        """Read-only: nothing is ever committed. A lost connection (timeout) must not hide the error of the query."""
        try:
            cursor.close()
            connection.rollback()
        except Exception:  # noqa: BLE001 - driver errors differ per engine; the next query opens another connection
            self._connection = None

    def _execute(self, sql: str, params: dict[str, Any], kind: str, mask: bool = True, max_rows: int | None = None) -> QueryResult:
        bound_sql, bound = bind_parameters(sql, params, self.engine.paramstyle)
        connection = self._open()
        started = time.monotonic()
        cursor = connection.cursor()
        try:
            for statement in self.engine.per_query_setup:
                cursor.execute(statement)
            cursor.execute(bound_sql, bound) if bound else cursor.execute(bound_sql)
            columns = [str(item[0]) for item in (cursor.description or [])]
            # max_rows overrides the policy cap only for governed extraction (config/data_layers_policy.json)
            maximum = int(max_rows or self.limits["max_rows"])
            fetched = cursor.fetchmany(maximum + 1)
        finally:
            self._finish(cursor, connection)
        truncated = len(fetched) > maximum
        rows = [list(row) for row in fetched[:maximum]]
        if mask:
            rows = [self._mask(columns, row) for row in rows]
        result = QueryResult(columns, rows, truncated, round((time.monotonic() - started) * 1000, 3))
        self._audit(kind, sql, result)
        return result

    def _mask(self, columns: list[str], row: list[Any]) -> list[Any]:
        for column in columns:
            if column not in self._masked_columns:  # the name decides, so each column is tested once, not once per value
                self._masked_columns[column] = bool(self._sensitive.search(column))
        return [
            "<masked>" if self._masked_columns[column] else redact(value) if isinstance(value, str) else value
            for column, value in zip(columns, row)
        ]

    def _audit(self, kind: str, sql: str, result: QueryResult) -> None:
        path = self.root / self.policy["audit"]["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "at": datetime.now(timezone.utc).isoformat(),
            "source": self.source["id"],
            "kind": kind,
            "query_sha256": hashlib.sha256(sql.encode("utf-8")).hexdigest(),
            "rows": len(result.rows),
            "truncated": result.truncated,
            "duration_ms": result.duration_ms,
            "actor": self.actor,
        }
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def open_connector(root: Path, source_id: str, actor: str = "cli", **kwargs: Any) -> ReadOnlyConnector:
    policy = load_policy(root)
    sources = load_sources(root, policy)
    if source_id not in sources:
        raise ConnectorError(f"unknown source {source_id}; declared: {sorted(sources)}")
    return ReadOnlyConnector(sources[source_id], policy, root, actor=actor, **kwargs)
