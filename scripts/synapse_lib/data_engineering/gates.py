"""The 12 deterministic gates. Validated is not approved: promotion still needs a person."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from scripts.synapse_lib.data_engineering.build import BRONZE_META, QUARANTINE, gold_statements, live_columns
from scripts.synapse_lib.data_engineering.design import validate_model
from scripts.synapse_lib.data_engineering.target import Target
from scripts.synapse_lib.data_engineering.transforms import TransformFailed, silver_row

REPLAY_ROWS = 200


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


def runs(target: Target) -> list[dict[str, Any]]:
    rows = target.query(f"SELECT record FROM {target.q('meta', 'de_runs')} WHERE env = {target.dialect.param} ORDER BY at", [target.env])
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
            expected.append(("bronze", table["name"], [c["name"] for c in table["columns"]] + [n for n, _ in BRONZE_META]))
            expected.append(("silver", table["name"], [c["name"] for c in live_columns(table, self.confirmed)] + ["_row_hash", "_batch_id"]))
            expected.append(("quarantine", table["name"], [n for n, _ in QUARANTINE]))
        expected += [("gold", name, [c for c, _ in columns]) for name, columns, _ in gold_statements(self.target, self.model)]
        for layer, name, columns in expected:
            have = set(self.target.columns_of(layer, name))
            gap = [c for c in columns if c not in have]
            if gap:
                missing.append(f"{layer}.{name}: {gap[:5]}")
        return not missing, "all objects match the model" if not missing else "; ".join(missing[:5])

    def ddl_guard(self, record: dict[str, Any]) -> tuple[bool, str]:
        rejected = record.get("guard_rejections", [])
        return not rejected, "no statement rejected" if not rejected else "; ".join(rejected[:3])

    def source_bronze_count(self, record: dict[str, Any]) -> tuple[bool, str]:
        bad = []
        for table in self.model["tables"]:
            n = self.count(f'SELECT COUNT(*) FROM {self.target.q("bronze", table["name"])} WHERE "_batch_id" = {self.target.dialect.param}', [record["run_id"]])
            read = record["tables"].get(table["name"], {}).get("read", -1)
            if n != read:
                bad.append(f"{table['name']}: read {read}, bronze {n}")
        return not bad, "source rows = bronze rows" if not bad else "; ".join(bad)

    def silver_reconciles(self, record: dict[str, Any]) -> tuple[bool, str]:
        bad = []
        p = self.target.dialect.param
        for table in self.model["tables"]:
            bronze = self.count(f'SELECT COUNT(*) FROM {self.target.q("bronze", table["name"])} WHERE "_batch_id" = {p}', [record["run_id"]])
            silver = self.count(f'SELECT COUNT(*) FROM {self.target.q("silver", table["name"])} WHERE "_batch_id" = {p}', [record["run_id"]])
            quarantine = self.count(f'SELECT COUNT(*) FROM {self.target.q("quarantine", table["name"])} WHERE "_batch_id" = {p}', [record["run_id"]])
            if silver + quarantine != bronze:
                bad.append(f"{table['name']}: silver {silver} + quarantine {quarantine} != bronze {bronze}")
        return not bad, "silver + quarantine = bronze" if not bad else "; ".join(bad)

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
        return not bad, f"{len(fact['measures'])} measure(s) reconciled" if not bad else "; ".join(bad)

    def dimension_keys_unique(self, record: dict[str, Any]) -> tuple[bool, str]:
        star = self.model.get("star") or {"dimensions": []}
        bad = []
        for dim in star["dimensions"]:
            col = dim["column"]
            total, keys, naturals = self.target.query(f'SELECT COUNT(*), COUNT(DISTINCT "{col}_key"), COUNT(DISTINCT "{col}") FROM {self.target.q("gold", dim["name"])}')[0]
            if not (total == keys == naturals):
                bad.append(f"{dim['name']}: rows {total}, keys {keys}, natural {naturals}")
        if star.get("fact", {}).get("date"):
            total, keys = self.target.query(f'SELECT COUNT(*), COUNT(DISTINCT "date_key") FROM {self.target.q("gold", "dim_date")}')[0]
            if total != keys:
                bad.append(f"dim_date: rows {total}, keys {keys}")
        return not bad, "keys unique" if not bad else "; ".join(bad)

    def fact_dimension_integrity(self, record: dict[str, Any]) -> tuple[bool, str]:
        star = self.model.get("star")
        if not star:
            return True, "no star schema"
        fact = self.target.q("gold", star["fact"]["name"])
        pairs = [(dim["name"], f'{dim["column"]}_key') for dim in star["dimensions"]]
        if star["fact"].get("date"):
            pairs.append(("dim_date", "date_key"))
        bad = []
        for dim, key in pairs:
            orphans = self.count(f'SELECT COUNT(*) FROM {fact} f LEFT JOIN {self.target.q("gold", dim)} d ON d."{key}" = f."{key}" WHERE d."{key}" IS NULL')
            if orphans:
                bad.append(f"{dim}: {orphans} orphan keys")
        return not bad, f"{len(pairs)} relation(s) intact" if not bad else "; ".join(bad)

    def quarantine_rate(self, record: dict[str, Any]) -> tuple[bool, str]:
        limit = float(self.policy["limits"]["max_quarantine_rate"])
        rates = {name: (s["quarantine"] / s["read"] if s.get("read") else 0.0) for name, s in record.get("tables", {}).items()}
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
        same = [r for r in runs(self.target) if r.get("status") == "built" and r["run_id"] != record["run_id"]
                and r.get("fingerprint") == record.get("fingerprint") and r.get("model_hash") == record.get("model_hash")]
        if not same:
            return True, "first run for this source fingerprint and model"
        previous = same[-1]
        equal = previous.get("gold_signature") == record.get("gold_signature")
        return equal, f"same gold signature as {previous['run_id']}" if equal else f"gold differs from {previous['run_id']} with the same input"

    def replay(self, record: dict[str, Any]) -> tuple[bool, str]:
        p = self.target.dialect.param
        checked = mismatched = 0
        for table in self.model["tables"]:
            columns = table["columns"]
            live = live_columns(table, self.confirmed)
            names = ", ".join(f'"{c["name"]}"' for c in columns)
            rows = self.target.query(f'SELECT {names}, "_row_hash" FROM {self.target.q("bronze", table["name"])} WHERE "_batch_id" = {p} ORDER BY "_row_hash" LIMIT {REPLAY_ROWS}', [record["run_id"]])
            silver_names = ", ".join(f'"{c["name"]}"' for c in live)
            for row in rows:
                values = {c["source"]: row[i] for i, c in enumerate(columns)}
                digest = row[-1]
                checked += 1
                try:
                    expected = [_norm(self.target.dialect.adapt(c["type"], v)) for c, v in zip(live, silver_row(columns, values, self.confirmed))]
                except TransformFailed:
                    found = self.count(f'SELECT COUNT(*) FROM {self.target.q("quarantine", table["name"])} WHERE "_row_hash" = {p} AND "_batch_id" = {p}', [digest, record["run_id"]])
                    mismatched += 0 if found else 1
                    continue
                stored = self.target.query(f'SELECT {silver_names} FROM {self.target.q("silver", table["name"])} WHERE "_row_hash" = {p} AND "_batch_id" = {p}', [digest, record["run_id"]])
                if not stored or [_norm(v) for v in stored[0]] != expected:
                    mismatched += 1
        return mismatched == 0, f"{checked} bronze rows replayed, {mismatched} mismatch(es)"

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
