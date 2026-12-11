"""End-to-end eval of the lakehouse (phase 8c): a folder of CSV/Excel/JSON files goes through
QA -> advise -> design -> build dev on Delta tables -> 12 gates -> catalog -> snowflake/mart/vault
-> time travel -> optimize -> vacuum rules -> path guard -> staging, in temporary folders."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector, load_policy as load_access_policy
from scripts.synapse_lib.data_engineering.advisor import advise
from scripts.synapse_lib.data_engineering.design import propose_model
from scripts.synapse_lib.data_engineering.doctor import check_engine
from scripts.synapse_lib.data_engineering.evaluation import NOW, build_source
from scripts.synapse_lib.data_engineering.guard import GuardRejected
from scripts.synapse_lib.data_engineering.lake import LakePathGuard, LakeTarget
from scripts.synapse_lib.data_engineering.modeling import detect_hierarchies, refine
from scripts.synapse_lib.data_engineering.service import PromotionRefused, build_and_validate, check_promotion, latest_validation
from scripts.synapse_lib.data_engineering.target import TargetError, load_policy, load_target
from scripts.synapse_lib.data_quality.profiler import DataQualityProfiler


def dependencies_ready() -> bool:
    import importlib.util  # noqa: PLC0415

    return all(importlib.util.find_spec(name) for name in ("duckdb", "pyarrow", "deltalake"))


def _files_source(folder: Path) -> None:
    """vendas.csv (from the synthetic store), clientes.xlsx and metas.json."""
    import pandas  # noqa: PLC0415

    db = folder.parent / "loja.db"
    build_source(db)
    with sqlite3.connect(db) as connection:
        frame = pandas.read_sql_query("SELECT * FROM vendas", connection)
    folder.mkdir(parents=True, exist_ok=True)
    frame.to_csv(folder / "vendas.csv", index=False)
    pandas.DataFrame({"cliente_id": range(1, 61), "segmento": ["varejo", "atacado", "online"] * 20}).to_excel(folder / "clientes.xlsx", index=False)
    (folder / "metas.json").write_text(json.dumps([{"mes": m, "meta": 1000 + m} for m in range(1, 13)]), encoding="utf-8")


def run_lake_scenario(root: Path) -> dict[str, bool]:
    policy = load_policy(root)
    quality_policy = json.loads((root / "config" / "data_quality_policy.json").read_text(encoding="utf-8-sig"))
    cicd = json.loads((root / "config" / "cicd_policy.json").read_text(encoding="utf-8-sig"))
    id_hints = json.loads((root / "config" / "solution_recommendation_policy.json").read_text(encoding="utf-8-sig"))["id_name_hints"]
    access = load_access_policy(root)
    approver = cicd["approvers"]["prod"][0]
    results: dict[str, bool] = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as lake_tmp:
        work, lake = Path(tmp), Path(lake_tmp)
        _files_source(work / "arquivos")
        source = {"id": "arquivos", "engine": "files", "path": "arquivos", "allowed_tables": ["vendas", "clientes", "metas"],
                  "sensitive_columns": ["nome_cliente"]}

        def open_source() -> ReadOnlyConnector:
            return ReadOnlyConnector(source, access, work)

        connector = open_source()
        report = DataQualityProfiler(connector, root, now=NOW).profile_source()
        connector.close()
        profiled = {t["table"]: t for t in report["tables"]}
        advice = advise(report, source, policy)
        candidates = {c["pattern"]: c for c in advice["candidates"]}
        results["files_source_profiled_and_lake_advised"] = (
            set(profiled) == {"vendas", "clientes", "metas"} and profiled["vendas"]["row_count"] == 600 and profiled["clientes"]["row_count"] == 60
            and all(candidates.get(p, {}).get("available_now") for p in ("data_lake", "delta_lake", "lakehouse"))
            and (work / "arquivos" / "vendas.csv").exists() and not any(p.suffix == ".wal" for p in (work / "arquivos").iterdir())
        )

        spec = {"id": "lake", "engine": "lakehouse", "path": str(lake)}
        (work / "config").mkdir(exist_ok=True)
        (work / "config" / "data_targets.json").write_text(json.dumps({"targets": [spec, {**spec, "id": "dentro", "path": "lake"}]}), encoding="utf-8")
        try:
            load_target(work, "dentro", policy)
            inside_refused = False
        except TargetError:
            inside_refused = True
        model = propose_model("loja", source, "lake", report, policy, id_hints, tables=["vendas"])
        dev = LakeTarget(load_target(work, "lake", policy), work, "loja", "dev", policy, environ={})
        first = build_and_validate(work, policy, quality_policy, model, dev, open_source, now=NOW)
        bronze = lake / "loja" / "dev" / "bronze" / "vendas"
        results["lake_dev_build_passes_12_gates"] = first["run"]["status"] == "built" and first["validation"]["passed"] and inside_refused
        results["bronze_is_parquet_partitioned_by_load_date"] = (
            any(p.name.startswith("_load_date=") for p in bronze.iterdir()) and bool(list(bronze.glob("_load_date=*/*.parquet")))
            and not any(name in p.read_bytes().decode("latin-1") for p in bronze.glob("_load_date=*/*.parquet") for name in ("Ana Souza", "Bruno Lima"))
        )
        second = build_and_validate(work, policy, quality_policy, model, dev, open_source, now=NOW)
        idem = next(g for g in second["validation"]["gates"] if g["gate"] == "idempotency")
        results["rerun_is_idempotent_on_delta"] = second["validation"]["passed"] and "same gold signature" in idem["detail"]

        hierarchies = detect_hierarchies(dev, model)
        refine(model, snowflake=[f"{h['child']}:{h['parent']}" for h in hierarchies], attributes=["dim_produto:fornecedor"], scd2=["dim_produto"],
               marts=["comercial=valor,quantidade:dim_regiao,dim_cidade"], vault="on")
        modeled = build_and_validate(work, policy, quality_policy, model, dev, open_source, now=NOW)
        catalog = modeled["run"].get("catalog", {})
        catalog_ok = False
        if catalog.get("published"):
            import duckdb  # noqa: PLC0415

            reader = duckdb.connect(catalog["path"], read_only=True)
            try:
                reader.execute("LOAD delta")
                view_sum = reader.execute('SELECT SUM("valor") FROM "loja_dev_mart"."comercial_fact"').fetchall()[0][0]
                fact_sum = reader.execute('SELECT SUM("valor") FROM "loja_dev_gold"."fact_vendas"').fetchall()[0][0]
                catalog_ok = abs(float(view_sum) - float(fact_sum)) < 1e-6
            finally:
                reader.close()
        elif "extension unavailable" in str(catalog.get("reason")):
            catalog_ok = not check_engine(policy, "lakehouse")["system_checks"][0]["ok"]  # offline machine: reported, not hidden
        results["lakehouse_8b_structures_and_catalog"] = modeled["validation"]["passed"] and catalog_ok and \
            [(h["child"], h["parent"]) for h in hierarchies] == [("dim_cidade", "dim_regiao")]

        history = dev.history("bronze", "vendas")  # append-only: every run is a version (dev rebuilds gold from scratch)
        first_version = dev.read_version("bronze", "vendas", 0)
        writes = dev.query(f'SELECT COUNT(*) FROM {dev.q("meta", "de_writes")} WHERE "operation" = {dev.dialect.param}', ["append"])[0][0]
        second_version = dev.read_version("bronze", "vendas", 1)
        results["time_travel_and_write_log"] = len(history) >= 4 and first_version.num_rows == 0 and second_version.num_rows == 600 and writes > 0

        optimized = {item["table"]: item for item in dev.optimize()}
        results["optimize_compacts_bronze_files"] = (optimized["loja_dev_bronze.vendas"]["files_removed"] or 0) >= 2 \
            and dev.query(f'SELECT COUNT(DISTINCT "_batch_id") FROM {dev.q("bronze", "vendas")}')[0][0] == 3

        refusals = 0
        for days, who in ((7, approver), (30, "")):
            try:
                dev.vacuum(days, who, cicd["approvers"]["prod"])
            except GuardRejected:
                refusals += 1
        dry = dev.vacuum(30, approver, cicd["approvers"]["prod"], dry_run=True)
        results["vacuum_needs_approver_and_30_days"] = refusals == 2 and all(item["files"] == 0 for item in dry) and dev.read_version("bronze", "vendas", 1).num_rows == 600

        guard_staging = LakePathGuard(lake, "loja", "staging", policy["layers"])
        blocked = 0
        for path, action, owned in ((lake / "outro" / "dev" / "gold" / "x", "write", True), (lake / "loja" / "staging" / "gold" / "x", "remove", True),
                                    (lake / "loja" / "staging" / "../../../fora", "write", True)):
            try:
                guard_staging.check(path, action, owned)
            except GuardRejected:
                blocked += 1
        try:
            LakePathGuard(lake, "loja", "dev", policy["layers"]).check(lake / "loja" / "dev" / "gold" / "y", "remove", owned=False)
        except GuardRejected:
            blocked += 1
        results["path_guard_blocks_outside_and_unsafe_removal"] = blocked == 4

        model.update({"status": "confirmed", "confirmed_by": approver})
        confirmed = build_and_validate(work, policy, quality_policy, model, dev, open_source, now=NOW)
        try:
            check_promotion(policy, cicd, model, "staging", "", latest_validation(dev, model))
            refused = False
        except PromotionRefused:
            refused = True
        check_promotion(policy, cicd, model, "staging", "Revisor", latest_validation(dev, model))
        staging = LakeTarget(spec, work, "loja", "staging", policy, environ={})
        staged = build_and_validate(work, policy, quality_policy, model, staging, open_source, trigger="promote", now=NOW)
        results["staging_promotion_on_lake"] = refused and confirmed["validation"]["passed"] and staged["validation"]["passed"] \
            and (lake / "loja" / "staging" / "gold" / "fact_vendas" / "_delta_log").exists()

        results["incremental_merge_on_delta"] = _incremental_on_lake(root, work, lake, policy, quality_policy, id_hints, access)

        lake_check = check_engine(policy, "lakehouse")
        results["doctor_gives_install_references"] = lake_check["ok"] and "requirements-lake.txt" in lake_check["pip"] \
            and all(engine in policy["install"] for engine in policy["build_engines"])
        for item in (dev, staging):
            item.close()
    return results


def _incremental_on_lake(root: Path, work: Path, lake: Path, policy: dict[str, Any], quality_policy: dict[str, Any], id_hints: list[str], access: dict[str, Any]) -> bool:
    """Phase 8d on Delta: watermark + key scan, upserts and soft deletes through the Delta merge."""
    from scripts.synapse_lib.data_engineering.incremental_evaluation import STAMP, build_incremental_source  # noqa: PLC0415

    db = work / "inc" / "loja.db"
    build_incremental_source(db)
    source = {"id": "inc", "engine": "sqlite", "path": "inc/loja.db", "allowed_tables": ["vendas"], "sensitive_columns": ["nome_cliente"]}

    def open_source() -> ReadOnlyConnector:
        return ReadOnlyConnector(source, access, work)

    connector = open_source()
    report = DataQualityProfiler(connector, root, now=NOW).profile_source()
    connector.close()
    model = propose_model("lojainc", source, "lake", report, policy, id_hints)
    refine(model, load=["vendas=proposal"])
    target = LakeTarget({"id": "lake", "engine": "lakehouse", "path": str(lake)}, work, "lojainc", "dev", policy, environ={})
    try:
        first = build_and_validate(work, policy, quality_policy, model, target, open_source, now=NOW)
        stamp = NOW.strftime(STAMP)
        with sqlite3.connect(db) as connection:
            connection.execute("UPDATE vendas SET valor = '900,00', atualizado_em = ? WHERE id BETWEEN 10 AND 14", (stamp,))
            connection.executemany("INSERT INTO vendas VALUES (?, '2026-06-29', 'Norte', 'A', '50,00', 1, 'Ana Souza', 1, 'Manaus', 'Alfa', ?)",
                                   [(i, stamp) for i in range(601, 611)])
            connection.execute("DELETE FROM vendas WHERE id IN (1, 2, 3)")
        second = build_and_validate(work, policy, quality_policy, model, target, open_source, now=NOW)
        stats = second["run"]["tables"]["vendas"]
        operations = {item.get("operation") for item in target.history("silver", "vendas")}
        deleted = target.query(f'SELECT COUNT(*) FROM {target.q("gold", "fact_vendas")} WHERE "_deleted" = 1')[0][0]
        return (first["validation"]["passed"] and second["validation"]["passed"] and (stats["inserted"], stats["updated"], stats["deleted"]) == (10, 5, 3)
                and "MERGE" in operations and deleted == 3)
    finally:
        target.close()


def skipped_result(root: Path) -> dict[str, Any]:
    """Not in use: no lake libraries and no lakehouse target declared. Declared without libraries fails."""
    targets = root / "config" / "data_targets.json"
    declared = targets.exists() and any(t.get("engine") == "lakehouse" for t in json.loads(targets.read_text(encoding="utf-8-sig")).get("targets", []))
    return {"skipped": not declared, "reason": "lakehouse not in use (requirements-lake.txt not installed, no lakehouse target)" if not declared
            else "a lakehouse target is declared but duckdb/pyarrow/deltalake are missing: pip install -r requirements-lake.txt"}
