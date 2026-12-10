"""End-to-end eval for agentic data engineering: a synthetic SQLite source goes through
QA -> advise -> design -> plan -> build dev -> 12 gates -> promote, with planted failures
(dirty data, oversized load, forbidden DDL, halt, missing approvals)."""

from __future__ import annotations

import json
import random
import shutil
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector, load_policy as load_access_policy
from scripts.synapse_lib.data_engineering.advisor import advise
from scripts.synapse_lib.data_engineering.design import propose_model
from scripts.synapse_lib.data_engineering.guard import DdlGuard, GuardRejected
from scripts.synapse_lib.data_engineering.morning import morning_report, schedule_command
from scripts.synapse_lib.data_engineering.service import PromotionRefused, build_and_validate, check_promotion, latest_validation, plan, set_halt
from scripts.synapse_lib.data_engineering.target import SqliteDialect, Target, load_policy
from scripts.synapse_lib.data_quality.profiler import DataQualityProfiler

NOW = datetime(2026, 6, 30, tzinfo=timezone.utc)
CLIENT_NAMES = ["Ana Souza", "Bruno Lima", "Carla Dias"]


def build_source(path: Path, rows: int = 600, bad_share: float = 0.0, seed: int = 7) -> None:
    rng = random.Random(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE vendas (id INTEGER, data TEXT, regiao TEXT, produto TEXT, valor TEXT, quantidade INTEGER, nome_cliente TEXT)")
    regions = ["Norte", "norte ", "SUL", "Sul", "Leste", "Oeste"]
    data = []
    for i in range(1, rows + 1):
        day = (NOW - timedelta(days=rng.randint(0, 20))).date().isoformat()
        value = f"{rng.uniform(10, 500):.2f}".replace(".", ",")
        if rng.random() < bad_share:
            value = "n/d"
        data.append((i, day, rng.choice(regions), rng.choice(["A", "B", "C", "D", "E"]), value, rng.randint(1, 9), rng.choice(CLIENT_NAMES)))
    connection.executemany("INSERT INTO vendas VALUES (?, ?, ?, ?, ?, ?, ?)", data)
    connection.commit()
    connection.close()


def run_scenario(root: Path) -> dict[str, bool]:
    policy = load_policy(root)
    quality_policy = json.loads((root / "config" / "data_quality_policy.json").read_text(encoding="utf-8-sig"))
    cicd = json.loads((root / "config" / "cicd_policy.json").read_text(encoding="utf-8-sig"))
    id_hints = json.loads((root / "config" / "solution_recommendation_policy.json").read_text(encoding="utf-8-sig"))["id_name_hints"]
    access = load_access_policy(root)
    results: dict[str, bool] = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        build_source(work / "data" / "loja.db")
        source = {"id": "loja", "engine": "sqlite", "path": "data/loja.db", "allowed_tables": ["vendas"], "sensitive_columns": ["nome_cliente"]}
        target_spec = {"id": "dw", "engine": "sqlite", "path": "dw/dw.db"}

        def open_source(spec: dict[str, Any] = source) -> ReadOnlyConnector:
            return ReadOnlyConnector(spec, access, work)

        connector = open_source()
        report = DataQualityProfiler(connector, root, now=NOW).profile_source()
        connector.close()
        advice = advise(report, source, policy)
        results["advise_recommends_medallion_and_star"] = [r["pattern"] for r in advice["recommended"]] == ["medallion", "star_schema"] \
            and advice["platform"]["recommended"] == "postgresql"

        model = propose_model("loja", source, "dw", report, policy, id_hints)
        cols = {c["name"]: c for c in model["tables"][0]["columns"]}
        transforms = {name: {t["name"] for t in c["transforms"]} for name, c in cols.items()}
        star = model["star"]
        results["design_maps_qa_issues_to_transforms"] = (
            "cast_numeric" in transforms["valor"] and "parse_date" in transforms["data"] and "normalize_category" in transforms["regiao"]
            and cols["nome_cliente"]["sensitive"] and cols["nome_cliente"]["type"] == "text"
            and set(star["fact"]["measures"]) == {"valor", "quantidade"} and star["fact"]["date"] == "data"
            and {d["column"] for d in star["dimensions"]} == {"regiao", "produto"}
        )

        dry = plan(policy, model, "sqlite", "dev", report["tables"][0]["row_count"])
        results["plan_is_dry_run_and_guarded"] = dry["guard_ok"] and dry["writes"] == 0 and dry["within_limit"] and not (work / "dw").exists()

        def target(env: str, spec: dict[str, Any] = target_spec, pol: dict[str, Any] = policy) -> Target:
            return Target(spec, work, "loja", env, pol, environ={})

        dev = target("dev")
        first = build_and_validate(work, policy, quality_policy, model, dev, open_source, now=NOW)
        results["dev_build_passes_12_gates"] = first["run"]["status"] == "built" and first["validation"]["passed"] and len(first["validation"]["gates"]) == 12
        stored_names = {row[0] for row in dev.query(f'SELECT DISTINCT "nome_cliente" FROM {dev.q("bronze", "vendas")}')}
        results["pii_never_reaches_target"] = stored_names == {"<masked>"} and not any(name in (work / "dw" / "dw.db").read_bytes().decode("latin-1") for name in CLIENT_NAMES)

        second = build_and_validate(work, policy, quality_policy, model, dev, open_source, now=NOW)
        idem = next(g for g in second["validation"]["gates"] if g["gate"] == "idempotency")
        batches = dev.query(f'SELECT COUNT(DISTINCT "_batch_id") FROM {dev.q("bronze", "vendas")}')[0][0]
        results["rerun_is_idempotent_and_bronze_append_only"] = second["validation"]["passed"] and "same gold signature" in idem["detail"] and batches == 2

        build_source(work / "data" / "suja.db", bad_share=0.06, seed=11)
        dirty_source = {**source, "path": "data/suja.db"}
        dirty = build_and_validate(work, policy, quality_policy, model, dev, lambda: open_source(dirty_source), now=NOW)
        gates = {g["gate"]: g["passed"] for g in dirty["validation"]["gates"]}
        rejections = (work / policy["outputs"]["rejections"]).read_text(encoding="utf-8")
        results["dirty_source_stops_on_quarantine"] = dirty["run"]["status"] == "stopped" and not gates["quarantine_rate"] and "quarantine_rate" in rejections

        small = {**policy, "limits": {**policy["limits"], "max_source_rows_per_run": 100}}
        limited_target = target("dev", pol=small)
        limited = build_and_validate(work, small, quality_policy, model, limited_target, open_source, now=NOW)
        limited_target.close()
        results["limit_stops_oversized_load"] = limited["run"]["status"] == "stopped" and "max_source_rows_per_run" in limited["run"]["stopped_reason"]

        guard = DdlGuard(policy, SqliteDialect(), {"loja_staging_silver", "loja_meta"}, "staging", {"loja_staging_silver.vendas"})
        blocked = 0
        for sql in ['DROP TABLE IF EXISTS "loja_staging_silver__vendas"', 'INSERT INTO "erp_prod__clientes" ("a") VALUES (1)',
                    'UPDATE "loja_staging_silver__vendas" SET "valor" = 0', 'DELETE FROM "loja_staging_silver__vendas"; DROP TABLE x',
                    "TRUNCATE TABLE x", 'CREATE TABLE IF NOT EXISTS "loja_staging_silver__x" ("a" TEXT)']:
            try:
                guard.check(sql)
            except GuardRejected:
                blocked += 1
        results["guard_blocks_unsafe_statements"] = blocked == 5

        set_halt(work, policy, True, "data-ops", "eval", cicd, dev)
        halted = build_and_validate(work, policy, quality_policy, model, dev, open_source, now=NOW)
        try:
            set_halt(work, policy, False, "alguem", "eval", cicd, dev)
            wrong_resume = True
        except PromotionRefused:
            wrong_resume = False
        approver = cicd["approvers"]["prod"][0]
        set_halt(work, policy, False, approver, "eval", cicd, dev)
        results["halt_blocks_build_and_resume_needs_named_approver"] = halted["run"]["status"] == "stopped" and "halt" in halted["run"]["stopped_reason"] \
            and not wrong_resume and dev.halted() is None

        refusals = 0
        try:
            check_promotion(policy, cicd, model, "staging", approver, latest_validation(dev, model))
        except PromotionRefused:
            refusals += 1  # draft model
        model["status"], model["confirmed_by"] = "confirmed", approver
        confirmed_dev = build_and_validate(work, policy, quality_policy, model, dev, open_source, now=NOW)
        try:
            check_promotion(policy, cicd, model, "staging", "", latest_validation(dev, model))
        except PromotionRefused:
            refusals += 1  # no approver
        check_promotion(policy, cicd, model, "staging", "Revisor", latest_validation(dev, model))
        staging = target("staging")
        staged = build_and_validate(work, policy, quality_policy, model, staging, open_source, trigger="promote", now=NOW)
        try:
            check_promotion(policy, cicd, model, "prod", "Revisor", latest_validation(staging, model))
        except PromotionRefused:
            refusals += 1  # not a named production approver
        check_promotion(policy, cicd, model, "prod", approver, latest_validation(staging, model))
        results["promotion_needs_confirmed_model_and_named_approver"] = refusals == 3 and confirmed_dev["validation"]["passed"] and staged["validation"]["passed"]

        report_md = morning_report(work, policy, now=datetime.now(timezone.utc))
        schedule = schedule_command(work, policy, python="python")
        results["morning_report_and_printed_schedule"] = (work / report_md["path"]).exists() and "/ST 09:00" in schedule["windows"] and "never creates" in schedule["note"]
        for item in (dev, staging):
            item.close()
        shutil.rmtree(work / "dw", ignore_errors=True)
    return results
