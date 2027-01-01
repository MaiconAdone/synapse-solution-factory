"""The 12 deterministic gates. Validated is not approved: promotion still needs a person."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from scripts.synapse_lib.data_engineering import incremental, vault
from scripts.synapse_lib.data_engineering.build import QUARANTINE, bronze_columns, live_columns, silver_columns
from scripts.synapse_lib.data_engineering.gold import dimensions, fact_dimensions, gold_objects, incremental_fact, mart_views, silver_source
from scripts.synapse_lib.data_engineering.design import validate_model
from scripts.synapse_lib.data_engineering.target import Target
from scripts.synapse_lib.data_engineering.transforms import TransformFailed, silver_row

REPLAY_ROWS = 200


def _q(name: str) -> str:
    return f'"{name}"'


def _norm(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, datetime):
        return value.replace(tzinfo=None).isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return f"{float(value):.6f}"
    return str(value)


def typed_again(column: dict[str, Any], value: Any) -> Any:
    """Bronze keeps text. A column that was a number in the source is read back as that number: 1.234 is not 1,234."""
    if column["type"] != "numeric" or not isinstance(value, str) or any(t["name"] == "cast_numeric" for t in column.get("transforms", [])):
        return value
    try:
        return Decimal(value)
    except InvalidOperation:
        return value


def runs(target: Target) -> list[dict[str, Any]]:
    rows = target.query(f'SELECT "record" FROM {target.q("meta", "de_runs")} WHERE "env" = {target.dialect.param} ORDER BY "at"', [target.env])
    return [json.loads(row[0]) for row in rows]


class GateRunner:
    def __init__(self, root: Path, policy: dict[str, Any], quality_policy: dict[str, Any], model: dict[str, Any], target: Target,
                 now: datetime | None = None) -> None:
        self.root, self.policy, self.model, self.target = root, policy, model, target
        self.freshness_days = int(quality_policy["thresholds"]["freshness_max_age_days"])
        self.now = now or datetime.now(timezone.utc)
        self.confirmed = model.get("status") == "confirmed"

    def count(self, sql: str, params: list[Any] | None = None) -> int:
        return int(self.target.query(sql, params)[0][0] or 0)

    def run(self, record: dict[str, Any]) -> dict[str, Any]:
        built = record.get("status") == "built"
        checks = [
            ("schema_contract", self.schema_contract), ("ddl_guard", self.ddl_guard), ("source_bronze_count", self.source_bronze_count),
            ("silver_reconciles", self.silver_reconciles), ("measure_sums", self.measure_sums), ("dimension_keys_unique", self.dimension_keys_unique),
            ("fact_dimension_integrity", self.fact_dimension_integrity), ("quarantine_rate", self.quarantine_rate), ("freshness", self.freshness),
            ("idempotency", self.idempotency), ("replay", self.replay), ("limits_and_justification", self.limits_and_justification),
        ]
        results = []
        for gate, check in checks:
            if not built and gate not in {"ddl_guard", "limits_and_justification", "quarantine_rate"}:
                results.append({"gate": gate, "passed": False, "detail": f"run not built: {record.get('stopped_reason') or record.get('error') or record.get('status')}"})
                continue
            try:
                passed, detail = check(record)
            except Exception as error:  # noqa: BLE001 - a gate that cannot run fails
                self.target.rollback()
                passed, detail = False, f"gate error: {type(error).__name__}: {error}"[:300]
            results.append({"gate": gate, "passed": bool(passed), "detail": detail})
        validation = {"run_id": record["run_id"], "env": self.target.env, "model_hash": record.get("model_hash"),
                      "passed": all(r["passed"] for r in results), "gates": results, "validated_at": datetime.now(timezone.utc).isoformat(),
                      "note": "validated is not approved: promotion needs a person"}
        self._record(validation)
        return validation

    # --- gates -----------------------------------------------------------------------------
    def schema_contract(self, record: dict[str, Any]) -> tuple[bool, str]:
        missing = []
        expected: list[tuple[str, str, list[str]]] = []
        for table in self.model["tables"]:
            expected.append(("bronze", table["name"], [n for n, _ in bronze_columns(table)]))
            expected.append(("silver", table["name"], [n for n, _ in silver_columns(self.model, table, self.confirmed)]))
            expected.append(("quarantine", table["name"], [n for n, _ in QUARANTINE]))
        expected += [("gold", obj["name"], [c for c, _ in obj["columns"]]) for obj in gold_objects(self.target, self.model, self.now)]
        expected += [("vault", obj["name"], [c for c, _ in obj["columns"]]) for obj in vault.vault_objects(self.target, self.model, self._live(), self.now, "")]
        expected += [("mart", view["name"], view["columns"]) for view in mart_views(self.target, self.model)]
        for layer, name, columns in expected:
            have = set(self.target.columns_of(layer, name))
            gap = [c for c in columns if c not in have]
            if gap:
                missing.append(f"{layer}.{name}: {gap[:5]}")
        return not missing, "all objects match the model" if not missing else "; ".join(missing[:5])

    def _live(self) -> dict[str, list[tuple[str, str]]]:
        return {t["name"]: silver_columns(self.model, t, self.confirmed) for t in self.model["tables"]}

    def ddl_guard(self, record: dict[str, Any]) -> tuple[bool, str]:
        rejected = record.get("guard_rejections", [])
        return not rejected, "no statement rejected" if not rejected else "; ".join(rejected[:3])

    def source_bronze_count(self, record: dict[str, Any]) -> tuple[bool, str]:
        bad = []
        for table in self.model["tables"]:
            n = self.count(f'SELECT COUNT(*) FROM {self.target.q("bronze", table["name"])} WHERE "_batch_id" = {self.target.dialect.param}', [record["run_id"]])
            stats = record["tables"].get(table["name"], {})
            read = stats.get("read", -1)
            if incremental.is_incremental(table):  # unchanged rows are skipped, deletes add one bronze row each
                expected = read - stats.get("unchanged", 0) + stats.get("deleted", 0)
                if n != expected or n != stats.get("bronze"):
                    bad.append(f"{table['name']}: read {read} - unchanged {stats.get('unchanged')} + deleted {stats.get('deleted')} != bronze {n}")
            elif n != read:
                bad.append(f"{table['name']}: read {read}, bronze {n}")
        return not bad, "source rows = bronze rows (incremental: changed rows plus deletes)" if not bad else "; ".join(bad)

    def silver_reconciles(self, record: dict[str, Any]) -> tuple[bool, str]:
        bad: list[str] = []
        notes: list[str] = []
        p = self.target.dialect.param
        for table in self.model["tables"]:
            bronze = self.count(f'SELECT COUNT(*) FROM {self.target.q("bronze", table["name"])} WHERE "_batch_id" = {p}', [record["run_id"]])
            silver = self.count(f'SELECT COUNT(*) FROM {self.target.q("silver", table["name"])} WHERE "_batch_id" = {p}', [record["run_id"]])
            quarantine = self.count(f'SELECT COUNT(*) FROM {self.target.q("quarantine", table["name"])} WHERE "_batch_id" = {p}', [record["run_id"]])
            if silver + quarantine != bronze:
                bad.append(f"{table['name']}: silver {silver} + quarantine {quarantine} != bronze {bronze}")
            stats = record["tables"].get(table["name"], {})
            if stats.get("repeated_rows"):
                notes.append(f"{table['name']}: {stats['repeated_rows']} identical repeated row(s) kept out of silver")
            if stats.get("key_problems"):  # which row is right is a decision of the data owner
                bad.append(f"{table['name']}: {stats['key_problems']} row(s) with a null key or the same {'+'.join(table['unique_key']['columns'])} and "
                           "other content: fix the source or correct the key (refine --key)")
        return not bad, "; ".join(["silver + quarantine = bronze", *notes]) if not bad else "; ".join(bad)

    def measure_sums(self, record: dict[str, Any]) -> tuple[bool, str]:
        star = self.model.get("star")
        if not star:
            return True, "no star schema"
        fact = star["fact"]
        bad = []
        for measure in fact["measures"]:
            silver = self.target.query(f'SELECT SUM("{measure}") FROM {self.target.q("silver", fact["from"])}')[0][0]
            gold = self.target.query(f'SELECT SUM("{measure}") FROM {self.target.q("gold", fact["name"])}')[0][0]
            a, b = float(silver or 0), float(gold or 0)
            if abs(a - b) > 1e-6 * max(1.0, abs(a)):
                bad.append(f"{measure}: silver {a} != gold {b}")
            live = b
            if incremental_fact(self.model):  # marts show live rows only; deleted rows stay in gold flagged
                live = float(self.target.query(f'SELECT SUM("{measure}") FROM {self.target.q("gold", fact["name"])} WHERE "_deleted" = 0')[0][0] or 0)
            for mart in self.model.get("marts", []):
                if measure in mart["measures"]:
                    view = float(self.target.query(f'SELECT SUM("{measure}") FROM {self.target.q("mart", mart["name"] + "_fact")}')[0][0] or 0)
                    if abs(view - live) > 1e-6 * max(1.0, abs(live)):
                        bad.append(f"{measure}: mart {mart['name']} {view} != gold {live}")
        marts = len(self.model.get("marts", []))
        detail = f"{len(fact['measures'])} measure(s) reconciled" + (f" in gold and {marts} mart(s)" if marts else "")
        return not bad, detail if not bad else "; ".join(bad)

    def dimension_keys_unique(self, record: dict[str, Any]) -> tuple[bool, str]:
        star = self.model.get("star") or {"dimensions": []}
        bad = []
        by_name = dimensions(star)
        text = self.target.dialect.text
        for dim in star["dimensions"]:
            col, table = dim["column"], self.target.q("gold", dim["name"])
            total, keys, naturals = self.target.query(f'SELECT COUNT(*), COUNT(DISTINCT "{col}_key"), COUNT(DISTINCT "{col}") FROM {table}')[0]
            if dim.get("scd", 1) == 2:
                versions = self.count(f'SELECT COUNT(*) FROM (SELECT "{col}" FROM {table} GROUP BY "{col}", "_valid_from" HAVING COUNT(*) > 1) z')
                if total != keys or versions:
                    bad.append(f"{dim['name']}: rows {total}, keys {keys}, {versions} value(s) with two versions at the same time")
            elif not (total == keys == naturals):
                bad.append(f"{dim['name']}: rows {total}, keys {keys}, natural {naturals}")
            origin, key = silver_source(self.model, dim)
            silver = self.target.q("silver", origin)
            for other in [*dim.get("attributes", []), *(by_name[p]["column"] for p in dim.get("parents", []) if p in by_name)]:
                broken = self.count(f'SELECT COUNT(*) FROM (SELECT {text(_q(key))} AS v FROM {silver} WHERE "{key}" IS NOT NULL '
                                    f'GROUP BY {text(_q(key))} HAVING COUNT(DISTINCT {text(_q(other))}) > 1) z')
                if broken:
                    bad.append(f"{dim['name']}: {broken} value(s) with more than one {other} in silver")
        bad += vault.unique_problems(self.target, self.model)
        if star.get("fact", {}).get("date"):
            total, keys = self.target.query(f'SELECT COUNT(*), COUNT(DISTINCT "date_key") FROM {self.target.q("gold", "dim_date")}')[0]
            if total != keys:
                bad.append(f"dim_date: rows {total}, keys {keys}")
        return not bad, "keys unique" if not bad else "; ".join(bad)

    def fact_dimension_integrity(self, record: dict[str, Any]) -> tuple[bool, str]:
        star = self.model.get("star")
        if not star:
            bad = vault.integrity_problems(self.target, self.model, record["run_id"], self._live())
            return not bad, "no star schema" if not bad else "; ".join(bad[:5])
        fact = self.target.q("gold", star["fact"]["name"])
        by_name = dimensions(star)
        pairs = [(fact, dim["name"], f'{dim["column"]}_key') for dim in fact_dimensions(star)]
        if star["fact"].get("date"):
            pairs.append((fact, "dim_date", "date_key"))
        pairs += [(self.target.q("gold", dim["name"]), parent, f'{by_name[parent]["column"]}_key')
                  for dim in star["dimensions"] for parent in dim.get("parents", []) if parent in by_name]
        bad = []
        for child, dim, key in pairs:
            orphans = self.count(f'SELECT COUNT(*) FROM {child} f LEFT JOIN {self.target.q("gold", dim)} d ON d."{key}" = f."{key}" WHERE d."{key}" IS NULL')
            if orphans:
                bad.append(f"{dim}: {orphans} orphan keys")
        bad += vault.integrity_problems(self.target, self.model, record["run_id"], self._live())
        return not bad, f"{len(pairs)} relation(s) intact" + (" plus vault" if vault.enabled(self.model) else "") if not bad else "; ".join(bad[:5])

    def quarantine_rate(self, record: dict[str, Any]) -> tuple[bool, str]:
        limit = float(self.policy["limits"]["max_quarantine_rate"])
        floor = int(self.policy["incremental"]["quarantine_min_rows"])
        small = {t["name"] for t in self.model["tables"] if incremental.is_incremental(t)}
        rates = {name: (s["quarantine"] / s["read"] if s.get("read") else 0.0) for name, s in record.get("tables", {}).items()
                 if not (name in small and s.get("read", 0) < floor)}  # small incremental reads: reported, not judged
        worst = max(rates.values(), default=0.0)
        stopped = "quarantine rate" in str(record.get("stopped_reason", ""))
        return worst <= limit and not stopped, f"worst {worst:.2%} (limit {limit:.0%})" + (f"; {record['stopped_reason']}" if stopped else "")

    def freshness(self, record: dict[str, Any]) -> tuple[bool, str]:
        details, ok = [], True
        for table in self.model["tables"]:
            dates = [c["name"] for c in live_columns(table, self.confirmed) if c["type"] == "timestamp"]
            if not dates:
                continue
            if table.get("historical"):
                details.append(f"{table['name']}: historical")
                continue
            latest = self.target.query(f'SELECT MAX("{dates[0]}") FROM {self.target.q("silver", table["name"])}')[0][0]
            if latest is None:
                continue
            parsed = latest if isinstance(latest, datetime) else datetime.fromisoformat(str(latest))
            age = (self.now.replace(tzinfo=None) - parsed.replace(tzinfo=None)).days
            if age > self.freshness_days:
                ok = False
            details.append(f"{table['name']}: {age} days")
        return ok, "; ".join(details) or "no date columns"

    def idempotency(self, record: dict[str, Any]) -> tuple[bool, str]:
        # the previous built run only: SCD 2 dimensions and the vault keep history, so an older run with the same
        # input may legitimately differ; the same input twice in a row must change nothing
        built = [r for r in runs(self.target) if r.get("status") == "built" and r["run_id"] != record["run_id"] and r.get("type") != "validation"]
        if not built:
            return True, "first run for this source fingerprint and model"
        previous = built[-1]
        if record.get("changes") == 0 and previous.get("model_hash") == record.get("model_hash"):  # incremental run with nothing new
            equal = previous.get("gold_signature") == record.get("gold_signature")
            return equal, f"no source change: gold equal to {previous['run_id']}" if equal else f"gold changed without source changes since {previous['run_id']}"
        if previous.get("fingerprint") != record.get("fingerprint") or previous.get("model_hash") != record.get("model_hash"):
            return True, "first run for this source fingerprint and model (previous run had other input or model)"
        equal = previous.get("gold_signature") == record.get("gold_signature")
        return equal, f"same gold signature as {previous['run_id']}" if equal else f"gold differs from {previous['run_id']} with the same input"

    def replay(self, record: dict[str, Any]) -> tuple[bool, str]:
        p = self.target.dialect.param
        checked = mismatched = 0
        first_bad = ""
        for table in self.model["tables"]:
            columns = table["columns"]
            live = live_columns(table, self.confirmed)
            inc = incremental.is_incremental(table)
            names = ", ".join(f'"{c["name"]}"' for c in columns) + (', "_op", "_key_hash"' if inc else "")
            d = self.target.dialect
            rows = self.target.query(f'SELECT {d.top(REPLAY_ROWS)}{names}, "_row_hash" FROM {self.target.q("bronze", table["name"])} '
                                     f'WHERE "_batch_id" = {p} ORDER BY "_row_hash"{d.limit(REPLAY_ROWS)}', [record["run_id"]])
            live_names = [c["name"] for c in live]
            extra = [name for name, _ in vault.silver_extra(self.model, table, live_names)]
            silver_names = ", ".join(f'"{name}"' for name in live_names + extra)
            # one query for all the sampled rows: silver has no index on the hash, and each lookup would read millions of rows
            digests = sorted({row[-1] for row in rows})
            marks = ", ".join(p for _ in digests)
            kept: dict[str, Any] = {}
            aside: set[str] = set()
            if digests:
                where = f'WHERE "_batch_id" = {p} AND "_row_hash" IN ({marks})'
                kept = {r[-1]: r[:-1] for r in self.target.query(f'SELECT {silver_names}, "_row_hash" FROM {self.target.q("silver", table["name"])} {where}', [record["run_id"], *digests])}
                aside = {r[0] for r in self.target.query(f'SELECT "_row_hash" FROM {self.target.q("quarantine", table["name"])} {where}', [record["run_id"], *digests])}
            for row in rows:
                values = {c["source"]: typed_again(c, row[i]) for i, c in enumerate(columns)}
                digest = row[-1]
                checked += 1
                if inc and row[len(columns)] == "D":  # source delete: the key is flagged in silver by this run
                    flagged = self.count(f'SELECT COUNT(*) FROM {self.target.q("silver", table["name"])} WHERE "_key_hash" = {p} '
                                         f'AND "_batch_id" = {p} AND "_deleted" = 1', [row[len(columns) + 1], record["run_id"]])
                    mismatched += 0 if flagged == 1 else 1
                    continue
                try:
                    out = silver_row(columns, values, self.confirmed)
                    expected = [_norm(self.target.dialect.adapt(c["type"], v)) for c, v in zip(live, out)]
                    expected += vault.extra_values(self.model, table, live_names, dict(zip(live_names, out)))
                except TransformFailed:
                    mismatched += 0 if digest in aside else 1
                    continue
                stored = kept.get(digest)
                if stored is None and (inc or table.get("unique_key")) and digest in aside:  # null or duplicate key: quarantined by the load
                    continue
                if stored is None or [_norm(v) for v in stored] != expected:
                    mismatched += 1
                    if stored is not None and not first_bad:
                        replay_names = live_names + extra
                        first_bad = next((replay_names[i] for i, (a, b) in enumerate(zip([_norm(v) for v in stored], expected)) if a != b), "")
        return mismatched == 0, f"{checked} bronze rows replayed, {mismatched} mismatch(es)" + (f"; first column: {first_bad}" if first_bad else "")

    def limits_and_justification(self, record: dict[str, Any]) -> tuple[bool, str]:
        limits = self.policy["limits"]
        problems = validate_model(self.model)
        if record.get("rows_read", 0) > int(limits["max_source_rows_per_run"]):
            problems.append("rows above max_source_rows_per_run")
        if float(record.get("duration_seconds", 0)) > float(limits["max_duration_seconds"]):
            problems.append("duration above max_duration_seconds")
        if "halt" in str(record.get("stopped_reason", "")) or "limit" in str(record.get("stopped_reason", "")):
            problems.append(str(record["stopped_reason"]))
        return not problems, "limits respected; every change has a reason" if not problems else "; ".join(problems[:4])

    # --- persistence ---------------------------------------------------------------------------
    def _record(self, validation: dict[str, Any]) -> None:
        failed = [g for g in validation["gates"] if not g["passed"]]
        try:
            self.target.insert_rows("meta", "de_runs", ["run_id", "env", "record", "at"],
                                    [[f"{validation['run_id']}:validation", self.target.env, json.dumps({"type": "validation", **validation}), validation["validated_at"]]])
            self.target.insert_rows("meta", "de_rejections", ["run_id", "env", "gate", "detail", "at"],
                                    [[validation["run_id"], self.target.env, g["gate"], g["detail"], validation["validated_at"]] for g in failed])
            self.target.commit()
        except Exception:  # noqa: BLE001 - artifacts below still keep the result
            self.target.rollback()
        out = self.root / self.policy["outputs"]["dir"]
        out.mkdir(parents=True, exist_ok=True)
        with (out / "validations.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(validation, ensure_ascii=False) + "\n")
        if failed:
            with (self.root / self.policy["outputs"]["rejections"]).open("a", encoding="utf-8") as handle:
                for gate in failed:
                    handle.write(json.dumps({"run_id": validation["run_id"], "env": self.target.env, "gate": gate["gate"], "detail": gate["detail"], "at": validation["validated_at"]}, ensure_ascii=False) + "\n")
