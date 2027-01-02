"""Builder: streams the read-only source into bronze -> silver/quarantine, loads the vault and builds gold and marts.

Bronze, vault and SCD 2 dimensions are append-only. Full loads rebuild silver, SCD 1
dimensions and the fact from the run's batch; incremental loads (phase 8d, see
incremental.py) keep silver per key and upsert gold. Marts are views. Every statement goes
through the DDL guard; limits, quarantine rate and the global halt are checked after each batch.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib.data_engineering import incremental, vault
from scripts.synapse_lib.data_engineering.design import model_hash
from scripts.synapse_lib.data_engineering.gold import fact_dimensions, gold_objects, mart_views, merge_scd1
from scripts.synapse_lib.data_engineering.target import Target
from scripts.synapse_lib.data_engineering.transforms import TransformFailed, row_hash, silver_row

BRONZE_META = [("_batch_id", "text"), ("_source", "text"), ("_ingested_at", "text"), ("_row_hash", "text")]
SILVER_META = [("_row_hash", "text"), ("_batch_id", "text")]
QUARANTINE = [("_row_hash", "text"), ("_batch_id", "text"), ("rule", "text"), ("column_name", "text"), ("reason", "text"), ("raw", "text")]
FINGERPRINT_MOD = 2**61 - 1


class BuildStopped(RuntimeError):
    pass


def key_problem(parts: list[Any], digest: str, seen: dict[int, int]) -> str | None:
    """repeated_row: same key and same content; duplicate_key: same key, other content; null_key. None for the first row of a key."""
    if any(part is None or str(part).strip() == "" for part in parts):
        return "null_key"
    key, row = incremental.short(incremental.key_hash(parts)), incremental.short(digest)
    if key not in seen:
        seen[key] = row
        return None
    return "repeated_row" if seen[key] == row else "duplicate_key"


def live_columns(table: dict[str, Any], confirmed: bool) -> list[dict[str, Any]]:
    return [c for c in table["columns"] if not (confirmed and c.get("prune"))]


def silver_columns(model: dict[str, Any], table: dict[str, Any], confirmed: bool) -> list[tuple[str, str]]:
    """Typed silver columns, the vault hash keys staged for the table, the incremental key and flags, then lineage."""
    live = live_columns(table, confirmed)
    extra = incremental.SILVER_EXTRA if incremental.is_incremental(table) else []
    return [(c["name"], c["type"]) for c in live] + vault.silver_extra(model, table, [c["name"] for c in live]) + extra + SILVER_META


def bronze_columns(table: dict[str, Any]) -> list[tuple[str, str]]:
    extra = incremental.BRONZE_EXTRA if incremental.is_incremental(table) else []
    return [(c["name"], "text") for c in table["columns"]] + BRONZE_META + extra


def layers_in_use(policy: dict[str, Any], model: dict[str, Any]) -> list[str]:
    return list(policy["core_layers"]) + (["vault"] if vault.enabled(model) else []) + (["mart"] if model.get("marts") else [])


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

    def _table(self, layer: str, name: str, columns: list[tuple[str, str]], keep: bool) -> bool:
        """keep=True: persistent (bronze, incremental silver, persistent gold). Otherwise rebuilt: DROP in dev (own objects),
        DELETE elsewhere. Returns True when the table starts empty (created now)."""
        exists = f"{self.target.schema(layer)}.{name}" in self.target.owned
        replace = not keep
        if keep and exists and layer in {"gold", "vault", "silver"}:
            have = set(self.target.columns_of(layer, name))  # model changed the table (e.g. SCD 1 -> 2): rebuild it, dev only
            changed = bool(have) and have != {column for column, _ in columns}
            if changed and self.target.env != "dev":
                raise BuildStopped(f"{layer}.{name} has another layout than the model; rebuild it in {self.target.env} with the DBA (dev rebuilds by itself)")
            replace = changed
        if layer == "bronze" and exists:  # raw history is never rebuilt: the source gained columns, so does the table
            have = set(self.target.columns_of(layer, name))
            missing = [column for column in columns if column[0] not in have] if have else []
            if missing:
                self.target.add_columns(layer, name, missing)
        created = self.target.create_table(layer, name, columns, replace=replace)
        if exists and not keep and self.target.env != "dev":
            self.target.execute(f"DELETE FROM {self.target.q(layer, name)}")
        return created

    def run(self, trigger: str = "manual") -> dict[str, Any]:
        run_id = f"{self.target.env}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
        started, clock0 = datetime.now(timezone.utc).isoformat(), self.clock()
        record: dict[str, Any] = {
            "run_id": run_id, "project": self.model["project"], "env": self.target.env, "model_hash": model_hash(self.model),
            "model_confirmed": self.confirmed, "trigger": trigger, "started": started, "tables": {}, "rows_read": 0,
            "fingerprint": 0, "status": "running",
        }
        load_ts = datetime.now(timezone.utc)
        try:
            self.target.ensure_schemas(layers_in_use(self.policy, self.model))
            if self._halted():
                raise BuildStopped("halt is active")
            source = self.open_source()
            try:
                for table in self.model["tables"]:
                    load = self._load_incremental if incremental.is_incremental(table) else self._load_table
                    record["tables"][table["name"]] = load(source, table, run_id, record, clock0, load_ts)
            finally:
                source.close()
            self._vault(load_ts, run_id)
            self.target.drop_views("mart")  # views depend on gold tables rebuilt below
            for obj in gold_objects(self.target, self.model, load_ts):
                created = self._table("gold", obj["name"], obj["columns"], keep=obj["persistent"])
                if created and obj.get("index"):
                    self.target.create_index("gold", obj["name"], obj["index"])
                if obj["unknown"] is not None and not (obj["persistent"] and self._has_unknown(obj)):
                    self.target.insert_rows("gold", obj["name"], [c for c, _ in obj["columns"]], [obj["unknown"]])
                if obj.get("merge"):
                    merge_scd1(self.target, self.model, obj["merge"])
                if obj.get("upsert"):  # incremental fact: the rows of keys changed in this run (all rows when the table is new)
                    upsert, names = obj["upsert"], [c for c, _ in obj["columns"]]
                    if created:
                        self.target.execute(f'INSERT INTO {self.target.q("gold", obj["name"])} ({", ".join(_q(c) for c in names)}) {upsert["select_all"]}')
                    else:
                        self.target.upsert_select("gold", obj["name"], upsert["key"], names, upsert["select_run"], upsert["keys_run"], [run_id] * upsert["params"])
                for sql, params in obj["loads"]:
                    self.target.execute(sql, params)
            for view in mart_views(self.target, self.model):
                self.target.create_view("mart", view["name"], view["select"])
            self.target.commit()
            for name, stats in record["tables"].items():  # watermarks move only when the whole run is written
                if stats.get("watermark") is not None:
                    incremental.save_watermark(self.target, name, stats["watermark"], run_id, "engine")
            self.target.commit()
            record["changes"] = sum(int(stats.get("bronze", stats.get("read", 0))) for stats in record["tables"].values())
            record["gold_signature"] = self.gold_signature()
            record["status"] = "built"
            publish = getattr(self.target, "publish_catalog", None)  # lakehouse: SQL entry point for people and BI
            if publish is not None:
                try:
                    record["catalog"] = publish()
                except Exception as error:  # noqa: BLE001 - the data is built; the catalog is reported
                    record["catalog"] = {"published": False, "reason": f"{type(error).__name__}: {error}"[:300]}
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

    def _has_unknown(self, obj: dict[str, Any]) -> bool:
        key = obj["columns"][0][0]
        return bool(self.target.query(f'SELECT COUNT(*) FROM {self.target.q("gold", obj["name"])} WHERE "{key}" = -1')[0][0])

    def _vault(self, load_ts: datetime, run_id: str) -> None:
        live = {t["name"]: silver_columns(self.model, t, self.confirmed) for t in self.model["tables"]}
        for obj in vault.vault_objects(self.target, self.model, live, load_ts, run_id):
            self._table("vault", obj["name"], obj["columns"], keep=True)
            for sql, params in obj["loads"]:
                self.target.execute(sql, params)

    def _load_table(self, source: Any, table: dict[str, Any], run_id: str, record: dict[str, Any], clock0: float, load_ts: datetime) -> dict[str, Any]:
        all_cols = table["columns"]
        live = live_columns(table, self.confirmed)
        self._table("bronze", table["name"], bronze_columns(table), keep=True)
        self._table("silver", table["name"], silver_columns(self.model, table, self.confirmed), keep=False)
        self._table("quarantine", table["name"], QUARANTINE, keep=True)
        self.target.commit()
        stats = {"read": 0, "bronze": 0, "silver": 0, "quarantine": 0}
        remaining = int(self.limits["max_source_rows_per_run"]) - record["rows_read"]
        ingested = datetime.now(timezone.utc).isoformat()
        bronze_names = [c["name"] for c in all_cols] + [name for name, _ in BRONZE_META]
        live_names = [c["name"] for c in live]
        silver_names = [name for name, _ in silver_columns(self.model, table, self.confirmed)]
        quarantine_names = [name for name, _ in QUARANTINE]
        by_name = {c["name"]: c["source"] for c in all_cols}
        key_sources = [by_name[k] for k in (table.get("unique_key") or {}).get("columns", [])]
        seen: dict[int, int] = {}  # key -> first row: the first one stays, repeats go to quarantine with the reason
        if key_sources:
            stats.update({"repeated_rows": 0, "key_problems": 0})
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
                problem = key_problem([values[s] for s in key_sources], digest, seen) if key_sources else None
                if problem is not None:
                    stats["repeated_rows" if problem == "repeated_row" else "key_problems"] += 1
                    quarantine.append([digest, run_id, problem, ",".join(key_sources), f"{problem} in {table['name']}", json.dumps(values, default=str, ensure_ascii=False)])
                    continue
                try:
                    out = silver_row(all_cols, values, self.confirmed)
                    keys = vault.extra_values(self.model, table, live_names, dict(zip(live_names, out)))
                    silver.append([self.target.dialect.adapt(c["type"], v) for c, v in zip(live, out)] + keys + [digest, run_id])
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
            self._count_reasons(stats, quarantine)
            record["rows_read"] += len(rows)
            self._check_batch(stats, table, clock0)
        self._check_rate(stats, table)
        record["tables"][table["name"]] = stats
        return dict(stats)

    def _check_batch(self, stats: dict[str, Any], table: dict[str, Any], clock0: float) -> None:
        if stats["read"] >= int(self.limits["quarantine_check_after_rows"]):
            self._check_rate(stats, table)
        if self.clock() - clock0 > float(self.limits["max_duration_seconds"]):
            raise BuildStopped("max_duration_seconds reached")
        if self._halted():
            raise BuildStopped("halt activated during the run")

    def _check_rate(self, stats: dict[str, Any], table: dict[str, Any]) -> None:
        """Share of the rows read; a small incremental read (below quarantine_min_rows) only reports it."""
        limit = float(self.limits["max_quarantine_rate"])
        if incremental.is_incremental(table) and stats["read"] < int(self.policy["incremental"]["quarantine_min_rows"]):
            return
        if stats["read"] and stats["quarantine"] / stats["read"] > limit:
            reasons = sorted(stats.get("reasons", {}).items(), key=lambda item: -item[1])[:3]
            why = "; ".join(f"{count} rows: {reason}" for reason, count in reasons)
            raise BuildStopped(f"quarantine rate {stats['quarantine'] / stats['read']:.2%} above {limit:.0%} in {table['name']}" + (f" ({why})" if why else ""))

    @staticmethod
    def _count_reasons(stats: dict[str, Any], quarantine: list[list[Any]]) -> None:
        """Why rows were set aside, by rule and column (never values)."""
        reasons = stats.setdefault("reasons", {})
        for item in quarantine:
            reason = f"{item[2]} on {item[3]}"
            reasons[reason] = reasons.get(reason, 0) + 1

    def _load_incremental(self, source: Any, table: dict[str, Any], run_id: str, record: dict[str, Any], clock0: float,
                          load_ts: datetime) -> dict[str, Any]:
        """Watermark or CDC by query: only new and changed rows reach bronze and silver; deletes become _deleted = 1."""
        spec = incremental.load_spec(table)
        mode, name = spec["mode"], table["name"]
        all_cols, live = table["columns"], live_columns(table, self.confirmed)
        by_name = {c["name"]: c for c in all_cols}
        key_sources = [by_name[k]["source"] for k in spec["key"]]
        mark = by_name[spec["watermark"]]["source"] if mode == "watermark" else None
        self._table("bronze", name, bronze_columns(table), keep=True)
        silver_spec = silver_columns(self.model, table, self.confirmed)
        if self._table("silver", name, silver_spec, keep=True):
            self.target.create_index("silver", name, "_key_hash")
            previous, pending = None, False  # silver starts empty: read everything again
        else:
            previous, pending = incremental.last_watermark(self.target, name) if mark else (None, False)
        self._table("quarantine", name, QUARANTINE, keep=True)
        self.target.commit()
        stats: dict[str, Any] = {"mode": mode, "read": 0, "unchanged": 0, "inserted": 0, "updated": 0, "deleted": 0, "bronze": 0,
                                 "silver": 0, "quarantine": 0}
        remaining = int(self.limits["max_source_rows_per_run"]) - record["rows_read"]
        start = None if previous is None else (previous if pending else incremental.since(previous, float(spec.get("lookback_days", 0))))
        stats["read_since"] = None if start is None else str(start)
        ingested = datetime.now(timezone.utc).isoformat()
        bronze_names = [c for c, _ in bronze_columns(table)]
        silver_names = [c for c, _ in silver_spec]
        quarantine_names = [c for c, _ in QUARANTINE]
        live_names = [c["name"] for c in live]
        changed_at = self.target.dialect.adapt("timestamp", load_ts)
        seen: set[int] = set()
        top = previous
        cap = remaining + 1 if mode == "cdc" else max(remaining, 0)
        batches = source.iter_batches(table["source_table"], int(self.limits["batch_rows"]), cap, watermark=mark, since=start) if cap else []
        for columns, rows in batches:
            if mode == "cdc" and stats["read"] + len(rows) > remaining:
                raise BuildStopped(f"cdc reads the whole table and {name} is above max_source_rows_per_run "
                                   f"({self.limits['max_source_rows_per_run']}): use a watermark load")
            index = {column: i for i, column in enumerate(columns)}
            staged, quarantine = [], []
            for row in rows:
                values = {c["source"]: row[index[c["source"]]] if c["source"] in index else None for c in all_cols}
                raw = [values[c["source"]] for c in all_cols]
                digest = row_hash(raw)
                record["fingerprint"] = (record["fingerprint"] + int(digest[:15], 16)) % FINGERPRINT_MOD
                if mark and values[mark] is not None and (top is None or values[mark] > top):
                    top = values[mark]
                parts = [values[s] for s in key_sources]
                kh = incremental.key_hash(parts)
                problem = "null_key" if any(p is None or str(p).strip() == "" for p in parts) else ("duplicate_key" if incremental.short(kh) in seen else None)
                seen.add(incremental.short(kh))
                staged.append((kh, digest, raw, values, problem))
            existing = self.target.lookup("silver", name, "_key_hash", sorted({item[0] for item in staged}), ["_row_hash", "_deleted"])
            bronze, upserts = [], []
            for kh, digest, raw, values, problem in staged:
                old = existing.get(kh)
                if problem is None and old is not None and old[0] == digest and not old[1]:
                    stats["unchanged"] += 1
                    continue
                op = "U" if old is not None and not old[1] else "I"
                bronze.append([None if v is None else str(v) for v in raw] + [run_id, self.model["source"], ingested, digest, op, kh])
                if problem is not None:
                    quarantine.append([digest, run_id, problem, ",".join(spec["key"]), f"{problem} in {name}", json.dumps(values, default=str, ensure_ascii=False)])
                    continue
                try:
                    out = silver_row(all_cols, values, self.confirmed)
                except TransformFailed as failure:
                    quarantine.append([digest, run_id, failure.rule, failure.column, str(failure), json.dumps(values, default=str, ensure_ascii=False)])
                    continue
                keys = vault.extra_values(self.model, table, live_names, dict(zip(live_names, out)))
                upserts.append([self.target.dialect.adapt(c["type"], v) for c, v in zip(live, out)] + keys + [kh, 0, changed_at, digest, run_id])
                stats["updated" if op == "U" else "inserted"] += 1
            self.target.insert_rows("bronze", name, bronze_names, bronze)
            self.target.upsert_rows("silver", name, "_key_hash", silver_names, upserts)
            self.target.insert_rows("quarantine", name, quarantine_names, quarantine)
            self.target.commit()
            stats["read"] += len(rows)
            stats["bronze"] += len(bronze)
            stats["silver"] += len(upserts)
            stats["quarantine"] += len(quarantine)
            self._count_reasons(stats, quarantine)
            record["rows_read"] += len(rows)
            self._check_batch(stats, table, clock0)
        sliced = mode == "watermark" and stats["read"] >= remaining
        if sliced and top is not None and start is not None and top == start:
            raise BuildStopped(f"{name}: more than max_source_rows_per_run rows share the watermark {start}; raise the limit for this load")
        if mode == "cdc" or spec.get("deletes") == "key_scan":
            alive = seen if mode == "cdc" else self._key_scan(source, table, key_sources)
            if alive is None:
                stats["deletes"] = f"skipped: key scan above max_key_scan_rows ({self.policy['incremental']['max_key_scan_rows']})"
            else:
                self._soft_delete(table, alive, silver_names, bronze_names, run_id, ingested, changed_at, stats)
        self._check_rate(stats, table)
        stats["backfill_pending"] = sliced
        if mark and top is not None:
            stats["watermark"] = incremental.encode(top, pending=sliced)
        record["tables"][name] = stats
        return stats

    def _key_scan(self, source: Any, table: dict[str, Any], key_sources: list[str]) -> set[int] | None:
        cap = int(self.policy["incremental"]["max_key_scan_rows"])
        keys: set[int] = set()
        read = 0
        for _, rows in source.iter_batches(table["source_table"], int(self.limits["batch_rows"]), cap + 1, columns=key_sources):
            read += len(rows)
            if read > cap:
                return None
            keys.update(incremental.short(incremental.key_hash(list(row))) for row in rows if all(v is not None and str(v).strip() for v in row))
        return keys

    def _soft_delete(self, table: dict[str, Any], alive: set[int], silver_names: list[str], bronze_names: list[str], run_id: str,
                     ingested: str, changed_at: Any, stats: dict[str, Any]) -> None:
        name = table["name"]
        current = self.target.query(f'SELECT "_key_hash" FROM {self.target.q("silver", name)} WHERE "_deleted" = 0')
        gone = sorted(str(row[0]) for row in current if incremental.short(str(row[0])) not in alive)
        rest = [c for c in silver_names if c != "_key_hash"]
        flags = {"_deleted": 1, "_changed_at": changed_at, "_batch_id": run_id}
        for start in range(0, len(gone), 5000):
            chunk = gone[start:start + 5000]
            found = self.target.lookup("silver", name, "_key_hash", chunk, rest)
            rows = []
            for kh in chunk:
                values = dict(zip(rest, found[kh]))
                values.update(flags)
                rows.append([kh if c == "_key_hash" else values[c] for c in silver_names])
            bronze = [[None] * len(table["columns"]) + [run_id, self.model["source"], ingested, row_hash(["__deleted__", kh]), "D", kh] for kh in chunk]
            self.target.insert_rows("bronze", name, bronze_names, bronze)
            self.target.upsert_rows("silver", name, "_key_hash", silver_names, rows)
            self.target.commit()
            stats["deleted"] += len(chunk)
            stats["bronze"] += len(chunk)

    def gold_signature(self) -> list[str]:
        star = self.model.get("star")
        if not star:
            return vault.counts(self.target, self.model)
        fact = star["fact"]
        parts = ["COUNT(*)"] + [f'SUM("{m}")' for m in fact["measures"]] + [f'SUM("{d["column"]}_key")' for d in fact_dimensions(star)]
        if fact.get("date"):
            parts.append('SUM("date_key")')
        row = self.target.query(f'SELECT {", ".join(parts)} FROM {self.target.q("gold", fact["name"])}')[0]
        return [_normal(value) for value in row] + vault.counts(self.target, self.model)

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


def _q(name: str) -> str:
    return f'"{name}"'


def _normal(value: Any) -> str:
    if value is None:
        return "null"
    try:
        return f"{float(value):.6f}"
    except (TypeError, ValueError):
        return str(value)
