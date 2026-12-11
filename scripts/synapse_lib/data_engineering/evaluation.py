"""End-to-end eval for agentic data engineering: a synthetic SQLite source goes through
QA -> advise -> design -> plan -> build dev -> 12 gates -> suggest/refine (snowflake, SCD 2,
marts, vault) -> promote, with planted failures (dirty data, oversized load, forbidden DDL,
halt, missing approvals) and a source change that must create one SCD 2 version."""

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
from scripts.synapse_lib.data_engineering.modeling import detect_hierarchies, refine
from scripts.synapse_lib.data_engineering.morning import morning_report, schedule_command
from scripts.synapse_lib.data_engineering.service import PromotionRefused, build_and_validate, check_promotion, latest_validation, plan, set_halt
from scripts.synapse_lib.data_engineering.target import SqliteDialect, Target, load_policy
from scripts.synapse_lib.data_quality.profiler import DataQualityProfiler

NOW = datetime(2026, 6, 30, tzinfo=timezone.utc)
CLIENT_NAMES = ["Ana Souza", "Bruno Lima", "Carla Dias"]


CITIES = {"Manaus": ["Norte", "norte "], "Belem": ["Norte", "norte "], "Curitiba": ["SUL", "Sul"], "Joinville": ["SUL", "Sul"],
          "Recife": ["Leste"], "Salvador": ["Leste"], "Cuiaba": ["Oeste"], "Goiania": ["Oeste"]}
SUPPLIERS = {"A": "Alfa", "B": "Alfa", "C": "Beta", "D": "Beta", "E": "Gama"}


def build_source(path: Path, rows: int = 600, bad_share: float = 0.0, seed: int = 7, supplier_change: bool = False) -> None:
    """supplier_change: product A moves from Alfa to Delta (one new SCD 2 version, new satellite rows)."""
    rng = random.Random(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE vendas (id INTEGER, data TEXT, regiao TEXT, produto TEXT, valor TEXT, quantidade INTEGER, nome_cliente TEXT, "
                       "cliente_id INTEGER, cidade TEXT, fornecedor TEXT)")
    suppliers = {**SUPPLIERS, "A": "Delta"} if supplier_change else SUPPLIERS
    data = []
    for i in range(1, rows + 1):
        day = (NOW - timedelta(days=rng.randint(0, 20))).date().isoformat()
        value = f"{rng.uniform(10, 500):.2f}".replace(".", ",")
        if rng.random() < bad_share:
            value = "n/d"
        city = rng.choice(sorted(CITIES))
        product = rng.choice(["A", "B", "C", "D", "E"])
        data.append((i, day, rng.choice(CITIES[city]), product, value, rng.randint(1, 9), rng.choice(CLIENT_NAMES),
                     rng.randint(1, 60), city, suppliers[product]))
    connection.executemany("INSERT INTO vendas VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", data)
    connection.commit()
    connection.close()


def _phase_8b(work: Path, policy: dict[str, Any], quality_policy: dict[str, Any], model: dict[str, Any], dev: Target,
              open_source: Any, source: dict[str, Any]) -> dict[str, bool]:
    """Snowflake from detected hierarchy, SCD 2, a mart and the data vault, built and validated in dev."""
    results: dict[str, bool] = {}
    hierarchies = detect_hierarchies(dev, model)
    refine(model, snowflake=[f"{h['child']}:{h['parent']}" for h in hierarchies], attributes=["dim_produto:fornecedor"], scd2=["dim_produto"],
           marts=["comercial=valor,quantidade:dim_regiao,dim_cidade"], vault="on")
    built = build_and_validate(work, policy, quality_policy, model, dev, open_source, now=NOW)
    fact_columns = set(dev.columns_of("gold", "fact_vendas"))
    city_columns = set(dev.columns_of("gold", "dim_cidade"))
    mart_sum = dev.query(f'SELECT SUM("valor") FROM {dev.q("mart", "comercial_fact")}')[0][0]
    gold_sum = dev.query(f'SELECT SUM("valor") FROM {dev.q("gold", "fact_vendas")}')[0][0]
    results["snowflake_scd2_mart_and_vault_pass_12_gates"] = (
        [(h["child"], h["parent"]) for h in hierarchies] == [("dim_cidade", "dim_regiao")]
        and built["validation"]["passed"] and "regiao_key" not in fact_columns and "regiao_key" in city_columns
        and abs(float(mart_sum) - float(gold_sum)) < 1e-6
        and dev.query(f'SELECT COUNT(*) FROM {dev.q("vault", "hub_id")}')[0][0] == 600
        and dev.query(f'SELECT COUNT(*) FROM {dev.q("vault", "link_vendas")}')[0][0] == 600
    )
    again = build_and_validate(work, policy, quality_policy, model, dev, open_source, now=NOW)
    sat_before = dev.query(f'SELECT COUNT(*) FROM {dev.q("vault", "sat_vendas")}')[0][0]
    versions_before = dev.query(f'SELECT COUNT(*) FROM {dev.q("gold", "dim_produto")} WHERE "produto_key" > 0')[0][0]
    idem = next(g for g in again["validation"]["gates"] if g["gate"] == "idempotency")
    build_source(work / "data" / "fornecedor.db", supplier_change=True)
    changed = build_and_validate(work, policy, quality_policy, model, dev, lambda: open_source({**source, "path": "data/fornecedor.db"}), now=NOW)
    versions = dev.query(f'SELECT "fornecedor" FROM {dev.q("gold", "dim_produto")} WHERE "produto" = {dev.dialect.param} ORDER BY "produto_key"', ["A"])
    sat_after = dev.query(f'SELECT COUNT(*) FROM {dev.q("vault", "sat_vendas")}')[0][0]
    hub_after = dev.query(f'SELECT COUNT(*) FROM {dev.q("vault", "hub_id")}')[0][0]
    rows_a = dev.query(f'SELECT COUNT(*) FROM {dev.q("bronze", "vendas")} WHERE "_batch_id" = {dev.dialect.param} AND "produto" = {dev.dialect.param}',
                       [changed["run"]["run_id"], "A"])[0][0]
    results["scd2_versions_and_vault_history_are_insert_only"] = (
        again["validation"]["passed"] and "same gold signature" in idem["detail"] and versions_before == 5
        and changed["validation"]["passed"] and [v[0].upper() for v in versions] == ["ALFA", "DELTA"]
        and hub_after == 600 and sat_after == sat_before + rows_a
    )
    return results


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
            and {d["column"] for d in star["dimensions"]} == {"regiao", "produto", "cidade"}
            and {h["column"] for h in model["vault"]["hubs"]} == {"id", "cliente_id"} and not model["vault"]["enabled"]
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

        results.update(_phase_8b(work, policy, quality_policy, model, dev, open_source, source))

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
