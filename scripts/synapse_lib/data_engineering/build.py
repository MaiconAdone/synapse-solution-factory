"""Builder: streams the read-only source into bronze -> silver/quarantine and builds the gold star.

Bronze is append-only (one batch per run). Silver and gold are rebuilt from the run's
batch. Every statement goes through the DDL guard; limits, quarantine rate and the
global halt are checked after each batch.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib.data_engineering.design import model_hash
from scripts.synapse_lib.data_engineering.target import Target
from scripts.synapse_lib.data_engineering.transforms import TransformFailed, row_hash, silver_row

BRONZE_META = [("_batch_id", "text"), ("_source", "text"), ("_ingested_at", "text"), ("_row_hash", "text")]
QUARANTINE = [("_row_hash", "text"), ("_batch_id", "text"), ("rule", "text"), ("column_name", "text"), ("reason", "text"), ("raw", "text")]
FINGERPRINT_MOD = 2**61 - 1


class BuildStopped(RuntimeError):
    pass


def live_columns(table: dict[str, Any], confirmed: bool) -> list[dict[str, Any]]:
    return [c for c in table["columns"] if not (confirmed and c.get("prune"))]


def gold_statements(target: Target, model: dict[str, Any]) -> list[tuple[str, list[tuple[str, str]], str | None]]:
    """(table, columns, load SQL) for every gold object; the unknown member (-1) is inserted separately."""
    star = model.get("star")
    if not star:
        return []
    fact = star["fact"]
    silver = target.q("silver", fact["from"])
    d = target.dialect
    out: list[tuple[str, list[tuple[str, str]], str | None]] = []
    for dim in star["dimensions"]:
        col = dim["column"]
        out.append((dim["name"], [(f"{col}_key", "integer"), (col, "text")],
                    f'INSERT INTO {target.q("gold", dim["name"])} ("{col}_key", "{col}") '
                    f'SELECT ROW_NUMBER() OVER (ORDER BY v), v FROM (SELECT DISTINCT CAST("{col}" AS TEXT) AS v FROM {silver} WHERE "{col}" IS NOT NULL) d'))
    if fact.get("date"):
        key = d.date_key(f'"{fact["date"]}"')
        out.append(("dim_date", [("date_key", "integer"), ("year", "integer"), ("month", "integer"), ("day", "integer"), ("quarter", "integer")],
                    f'INSERT INTO {target.q("gold", "dim_date")} ("date_key", "year", "month", "day", "quarter") '
                    f"SELECT k, k / 10000, (k / 100) % 100, k % 100, ((k / 100) % 100 - 1) / 3 + 1 "
                    f'FROM (SELECT DISTINCT {key} AS k FROM {silver} WHERE "{fact["date"]}" IS NOT NULL) d'))
    columns: list[tuple[str, str]] = [(f'{dim["column"]}_key', "integer") for dim in star["dimensions"]]
    select = [f'COALESCE(d{i}."{dim["column"]}_key", -1)' for i, dim in enumerate(star["dimensions"])]
    joins = [f'LEFT JOIN {target.q("gold", dim["name"])} d{i} ON d{i}."{dim["column"]}" = CAST(s."{dim["column"]}" AS TEXT)' for i, dim in enumerate(star["dimensions"])]
    if fact.get("date"):
        columns.append(("date_key", "integer"))
        date_column = 's."' + fact["date"] + '"'
        select.append(f"COALESCE({d.date_key(date_column)}, -1)")
    columns += [(m, "numeric") for m in fact["measures"]] + [("_row_hash", "text")]
    select += [f's."{m}"' for m in fact["measures"]] + ['s."_row_hash"']
    names = ", ".join(f'"{name}"' for name, _ in columns)
    out.append((fact["name"], columns, f'INSERT INTO {target.q("gold", fact["name"])} ({names}) SELECT {", ".join(select)} FROM {silver} s {" ".join(joins)}'))
    return out


class Builder:
    def __init__(self, root: Path, policy: dict[str, Any], model: dict[str, Any], target: Target,
                 open_source: Callable[[], Any], halt_file: Path | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.root, self.policy, self.model, self.target = root, policy, model, target
        self.open_source = open_source
        self.limits = policy["limits"]
        self.halt_file = halt_file or root / policy["outputs"]["halt"]
        self.clock = clock
        self.confirmed = model.get("status") == "confirmed"

    def _halted(self) -> bool:
        return self.halt_file.exists() or self.target.halted() is not None

    def _table(self, layer: str, name: str, columns: list[tuple[str, str]], keep: bool) -> None:
        """keep=True: append-only (bronze). Otherwise rebuilt: DROP in dev (own objects), DELETE elsewhere."""
        exists = f"{self.target.schema(layer)}.{name}" in self.target.owned
        self.target.create_table(layer, name, columns, replace=not keep)
        if exists and not keep and self.target.env != "dev":
            self.target.execute(f"DELETE FROM {self.target.q(layer, name)}")

    def run(self, trigger: str = "manual") -> dict[str, Any]:
        run_id = f"{self.target.env}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
        started, clock0 = datetime.now(timezone.utc).isoformat(), self.clock()
        record: dict[str, Any] = {
            "run_id": run_id, "project": self.model["project"], "env": self.target.env, "model_hash": model_hash(self.model),
            "model_confirmed": self.confirmed, "trigger": trigger, "started": started, "tables": {}, "rows_read": 0,
            "fingerprint": 0, "status": "running",
        }
        try:
            self.target.ensure_schemas()
            if self._halted():
                raise BuildStopped("halt is active")
            source = self.open_source()
            try:
                for table in self.model["tables"]:
                    record["tables"][table["name"]] = self._load_table(source, table, run_id, record, clock0)
            finally:
                source.close()
            for name, columns, load in gold_statements(self.target, self.model):
                self._table("gold", name, columns, keep=False)
                if name != self.model["star"]["fact"]["name"]:
                    unknown = [-1, "(desconhecido)"] if name != "dim_date" else [-1, None, None, None, None]
                    self.target.insert_rows("gold", name, [c for c, _ in columns], [unknown])
                if load:
                    self.target.execute(load)
            self.target.commit()
            record["gold_signature"] = self.gold_signature()
            record["status"] = "built"
        except BuildStopped as stop:
            self.target.rollback()
            record["status"], record["stopped_reason"] = "stopped", str(stop)
        except Exception as error:  # noqa: BLE001 - recorded, gates will fail and the run is reported
            self.target.rollback()
            record["status"], record["error"] = "failed", f"{type(error).__name__}: {error}"[:500]
        record["finished"] = datetime.now(timezone.utc).isoformat()
        record["duration_seconds"] = round(self.clock() - clock0, 3)
        record["guard_rejections"] = list(self.target.rejections)
        record["fingerprint"] = f"{record['fingerprint']:016x}"
        self._record(record)
        return record

    def _load_table(self, source: Any, table: dict[str, Any], run_id: str, record: dict[str, Any], clock0: float) -> dict[str, int]:
        all_cols = table["columns"]
        live = live_columns(table, self.confirmed)
        self._table("bronze", table["name"], [(c["name"], "text") for c in all_cols] + BRONZE_META, keep=True)
        self._table("silver", table["name"], [(c["name"], c["type"]) for c in live] + [("_row_hash", "text"), ("_batch_id", "text")], keep=False)
        self._table("quarantine", table["name"], QUARANTINE, keep=True)
        self.target.commit()
        stats = {"read": 0, "bronze": 0, "silver": 0, "quarantine": 0}
        remaining = int(self.limits["max_source_rows_per_run"]) - record["rows_read"]
        ingested = datetime.now(timezone.utc).isoformat()
        bronze_names = [c["name"] for c in all_cols] + [name for name, _ in BRONZE_META]
        silver_names = [c["name"] for c in live] + ["_row_hash", "_batch_id"]
        quarantine_names = [name for name, _ in QUARANTINE]
        for columns, rows in source.iter_batches(table["source_table"], int(self.limits["batch_rows"]), remaining + 1):
            if stats["read"] + len(rows) > remaining:
                raise BuildStopped(f"limit max_source_rows_per_run ({self.limits['max_source_rows_per_run']}) reached")
            index = {name: i for i, name in enumerate(columns)}
            bronze, silver, quarantine = [], [], []
            for row in rows:
                values = {c["source"]: row[index[c["source"]]] if c["source"] in index else None for c in all_cols}
                raw = [values[c["source"]] for c in all_cols]
                digest = row_hash(raw)
                record["fingerprint"] = (record["fingerprint"] + int(digest[:15], 16)) % FINGERPRINT_MOD
                bronze.append([None if v is None else str(v) for v in raw] + [run_id, self.model["source"], ingested, digest])
                try:
                    out = silver_row(all_cols, values, self.confirmed)
                    silver.append([self.target.dialect.adapt(c["type"], v) for c, v in zip(live, out)] + [digest, run_id])
                except TransformFailed as failure:
                    quarantine.append([digest, run_id, failure.rule, failure.column, str(failure), json.dumps(values, default=str, ensure_ascii=False)])
            self.target.insert_rows("bronze", table["name"], bronze_names, bronze)
            self.target.insert_rows("silver", table["name"], silver_names, silver)
            self.target.insert_rows("quarantine", table["name"], quarantine_names, quarantine)
            self.target.commit()
            stats["read"] += len(rows)
            stats["bronze"] += len(bronze)
            stats["silver"] += len(silver)
            stats["quarantine"] += len(quarantine)
            record["rows_read"] += len(rows)
            if stats["read"] >= int(self.limits["quarantine_check_after_rows"]) and stats["quarantine"] / stats["read"] > float(self.limits["max_quarantine_rate"]):
                raise BuildStopped(f"quarantine rate {stats['quarantine'] / stats['read']:.2%} above {float(self.limits['max_quarantine_rate']):.0%} in {table['name']}")
            if self.clock() - clock0 > float(self.limits["max_duration_seconds"]):
                raise BuildStopped("max_duration_seconds reached")
            if self._halted():
                raise BuildStopped("halt activated during the run")
        if stats["read"] and stats["quarantine"] / stats["read"] > float(self.limits["max_quarantine_rate"]):
            raise BuildStopped(f"quarantine rate {stats['quarantine'] / stats['read']:.2%} above {float(self.limits['max_quarantine_rate']):.0%} in {table['name']}")
        record["tables"][table["name"]] = stats
        return stats

    def gold_signature(self) -> list[str]:
        star = self.model.get("star")
        if not star:
            return []
        fact = star["fact"]
        parts = ["COUNT(*)"] + [f'SUM("{m}")' for m in fact["measures"]] + [f'SUM("{d["column"]}_key")' for d in star["dimensions"]]
        if fact.get("date"):
            parts.append('SUM("date_key")')
        row = self.target.query(f'SELECT {", ".join(parts)} FROM {self.target.q("gold", fact["name"])}')[0]
        return [_normal(value) for value in row]

    def _record(self, record: dict[str, Any]) -> None:
        try:
            self.target.insert_rows("meta", "de_runs", ["run_id", "env", "record", "at"],
                                    [[record["run_id"], record["env"], json.dumps(record, default=str), record["finished"]]])
            self.target.commit()
        except Exception:  # noqa: BLE001 - the artifact below still keeps the run
            self.target.rollback()
        path = self.root / self.policy["outputs"]["runs"]
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")


def _normal(value: Any) -> str:
    if value is None:
        return "null"
    try:
        return f"{float(value):.6f}"
    except (TypeError, ValueError):
        return str(value)
