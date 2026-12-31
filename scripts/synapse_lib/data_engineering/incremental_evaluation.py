"""End-to-end eval of incremental loads (phase 8d) on synthetic SQLite source and target:
proposal -> first load -> rerun with no change -> updates/inserts/deletes -> late change in the
lookback window -> null and duplicate keys -> stable SCD 1 keys -> backfill in slices ->
watermark reset with approval -> micro-batch stream rules."""

from __future__ import annotations

import copy
import json
import sqlite3
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector, load_policy as load_access_policy
from scripts.synapse_lib.data_engineering.design import propose_model
from scripts.synapse_lib.data_engineering.evaluation import NOW, build_source
from scripts.synapse_lib.data_engineering.incremental import last_watermark, reset_watermark
from scripts.synapse_lib.data_engineering.modeling import refine
from scripts.synapse_lib.data_engineering.service import build_and_validate
from scripts.synapse_lib.data_engineering.stream import stream
from scripts.synapse_lib.data_engineering.target import Target, load_policy
from scripts.synapse_lib.data_quality.profiler import DataQualityProfiler

STAMP = "%Y-%m-%d %H:%M:%S"


def build_incremental_source(path: Path) -> None:
    """vendas with a change-date column spread over 30 days, clientes without one (CDC)."""
    build_source(path)
    with sqlite3.connect(path) as connection:
        connection.execute("ALTER TABLE vendas ADD COLUMN atualizado_em TEXT")
        for i in range(1, 601):
            connection.execute("UPDATE vendas SET atualizado_em = ? WHERE id = ?", ((NOW - timedelta(hours=1 + (i * 72) % 720)).strftime(STAMP), i))
        connection.execute("CREATE TABLE clientes (cliente_id INTEGER, segmento TEXT)")
        connection.executemany("INSERT INTO clientes VALUES (?, ?)", [(i, ["varejo", "atacado", "online"][i % 3]) for i in range(1, 61)])


def _money(text: str) -> float:
    return float(text.replace(",", "."))


def run_incremental_scenario(root: Path) -> dict[str, bool]:
    policy = load_policy(root)
    quality_policy = json.loads((root / "config" / "data_quality_policy.json").read_text(encoding="utf-8-sig"))
    cicd = json.loads((root / "config" / "cicd_policy.json").read_text(encoding="utf-8-sig"))
    id_hints = json.loads((root / "config" / "solution_recommendation_policy.json").read_text(encoding="utf-8-sig"))["id_name_hints"]
    access = load_access_policy(root)
    approver = cicd["approvers"]["prod"][0]
    results: dict[str, bool] = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        db = work / "data" / "loja.db"
        build_incremental_source(db)
        source = {"id": "loja", "engine": "sqlite", "path": "data/loja.db", "allowed_tables": ["vendas", "clientes"], "sensitive_columns": ["nome_cliente"]}

        def open_source() -> ReadOnlyConnector:
            return ReadOnlyConnector(source, access, work)

        def run(sql: str, params: tuple[Any, ...] = ()) -> None:
            with sqlite3.connect(db) as connection:
                connection.execute(sql, params)

        connector = open_source()
        report = DataQualityProfiler(connector, root, now=NOW).profile_source()
        connector.close()
        model = propose_model("loja", source, "dw", report, policy, id_hints)
        proposals = {t["name"]: t["load_proposal"] for t in model["tables"]}
        results["load_proposed_from_profile"] = (
            proposals["vendas"]["mode"] == "watermark" and proposals["vendas"]["watermark"] == "atualizado_em"
            and proposals["vendas"]["key"] == ["id"] and proposals["vendas"]["deletes"] == "key_scan"
            and proposals["clientes"]["mode"] == "cdc" and proposals["clientes"]["key"] == ["cliente_id"]
            and model["star"]["fact"]["from"] == "vendas"
        )
        refine(model, load=["vendas=proposal", "clientes=proposal"], marts=["comercial=valor,quantidade:dim_regiao,dim_cidade"])
        spec = {"id": "dw", "engine": "sqlite", "path": "dw/dw.db"}
        dev = Target(spec, work, "loja", "dev", policy, environ={})

        def build(target: Target = dev, pol: dict[str, Any] = policy, mdl: dict[str, Any] = model) -> dict[str, Any]:
            return build_and_validate(work, pol, quality_policy, mdl, target, open_source, now=NOW)

        def count(sql: str, target: Target = dev) -> Any:
            return target.query(sql)[0][0]

        first = build()
        vendas = first["run"]["tables"]["vendas"]
        results["first_incremental_load_passes_12_gates"] = (
            first["validation"]["passed"] and vendas["inserted"] == 600 and first["run"]["tables"]["clientes"]["inserted"] == 60
            and last_watermark(dev, "vendas")[0] is not None and count(f'SELECT COUNT(*) FROM {dev.q("gold", "fact_vendas")}') == 600
        )

        second = build()
        vendas = second["run"]["tables"]["vendas"]
        idem = next(g for g in second["validation"]["gates"] if g["gate"] == "idempotency")
        results["rerun_reads_window_only_and_changes_nothing"] = (
            second["validation"]["passed"] and second["run"]["changes"] == 0 and 0 < vendas["read"] < 100
            and vendas["unchanged"] == vendas["read"] and "no source change" in idem["detail"]
        )

        dims_before = dict(dev.query(f'SELECT "produto", "produto_key" FROM {dev.q("gold", "dim_produto")} WHERE "produto_key" > 0'))
        now = NOW.strftime(STAMP)
        for i in range(10, 15):
            run("UPDATE vendas SET valor = '1000,00', atualizado_em = ? WHERE id = ?", (now, i))
        for i in range(601, 611):
            run("INSERT INTO vendas VALUES (?, '2026-06-29', 'Norte', ?, '50,00', 1, 'Ana Souza', 1, 'Manaus', 'Alfa', ?)", (i, "F" if i == 610 else "A", now))
        run("DELETE FROM vendas WHERE id IN (1, 2, 3)")
        run("UPDATE clientes SET segmento = 'premium' WHERE cliente_id IN (1, 2)")
        run("DELETE FROM clientes WHERE cliente_id = 60")
        run("INSERT INTO clientes VALUES (61, 'varejo')")
        changed = build()
        vendas, clientes = changed["run"]["tables"]["vendas"], changed["run"]["tables"]["clientes"]
        with sqlite3.connect(db) as connection:
            source_sum = sum(_money(v) for (v,) in connection.execute("SELECT valor FROM vendas"))
        live_sum = float(count(f'SELECT SUM("valor") FROM {dev.q("gold", "fact_vendas")} WHERE "_deleted" = 0'))
        marts = [m["name"] for m in model.get("marts", []) if "valor" in m["measures"]]
        mart_ok = bool(marts) and all(abs(float(count(f'SELECT SUM("valor") FROM {dev.q("mart", name + "_fact")}')) - live_sum) < 1e-6 for name in marts)
        results["updates_inserts_deletes_reach_gold"] = (
            changed["validation"]["passed"] and (vendas["inserted"], vendas["updated"], vendas["deleted"]) == (10, 5, 3)
            and (clientes["inserted"], clientes["updated"], clientes["deleted"]) == (1, 2, 1)
            and abs(live_sum - source_sum) < 1e-6 and mart_ok
        )
        results["soft_deletes_keep_history"] = (
            count(f'SELECT COUNT(*) FROM {dev.q("silver", "vendas")}') == 610
            and count(f'SELECT COUNT(*) FROM {dev.q("silver", "vendas")} WHERE "_deleted" = 1 AND "_changed_at" IS NOT NULL') == 3
            and count(f'SELECT COUNT(*) FROM {dev.q("gold", "fact_vendas")} WHERE "_deleted" = 1') == 3
            and count(f'SELECT COUNT(*) FROM {dev.q("gold", "fact_vendas")}') == 610
        )
        dims_after = dict(dev.query(f'SELECT "produto", "produto_key" FROM {dev.q("gold", "dim_produto")} WHERE "produto_key" > 0'))
        results["scd1_keys_stay_stable"] = (
            all(dims_after.get(value) == key for value, key in dims_before.items()) and dims_after.get("F") == max(dims_before.values()) + 1
        )

        last, _ = last_watermark(dev, "vendas")
        late = (NOW - timedelta(hours=12)).strftime(STAMP)
        run("UPDATE vendas SET quantidade = 7, atualizado_em = ? WHERE id = 20", (late,))
        run("INSERT INTO vendas VALUES (NULL, '2026-06-29', 'Norte', 'A', '5,00', 1, 'Ana Souza', 1, 'Manaus', 'Alfa', ?)", (now,))
        run("INSERT INTO vendas VALUES (11, '2026-06-29', 'Norte', 'A', '6,00', 1, 'Ana Souza', 1, 'Manaus', 'Alfa', ?)", (now,))
        flagged = build()
        vendas = flagged["run"]["tables"]["vendas"]
        rules = {row[0] for row in dev.query(f'SELECT "rule" FROM {dev.q("quarantine", "vendas")} WHERE "_batch_id" = ?', [flagged["run"]["run_id"]])}
        results["late_change_in_lookback_is_caught"] = late < str(last) and vendas["updated"] >= 1 and flagged["validation"]["passed"] \
            and dev.query(f'SELECT "quantidade" FROM {dev.q("silver", "vendas")} WHERE "id" = 20')[0][0] == 7
        results["null_and_duplicate_keys_quarantined"] = {"null_key", "duplicate_key"} <= rules and flagged["validation"]["passed"]

        small = copy.deepcopy(policy)
        small["limits"]["max_source_rows_per_run"] = 250
        sliced_model = copy.deepcopy(model)
        sliced_model["project"] = "lojab"
        sliced_model["tables"] = [t for t in sliced_model["tables"] if t["name"] == "vendas"]
        sliced_model["star"]["dimensions"] = [d for d in sliced_model["star"]["dimensions"] if d.get("table", "vendas") == "vendas"]
        backfill = Target(spec, work, "lojab", "dev", small, environ={})
        slices = [build(backfill, small, sliced_model) for _ in range(4)]
        pending = [s["run"]["tables"]["vendas"]["backfill_pending"] for s in slices]
        with sqlite3.connect(db) as connection:
            source_rows = connection.execute("SELECT COUNT(*) FROM vendas WHERE id IS NOT NULL").fetchone()[0]
        live_keys = count(f'SELECT COUNT(DISTINCT "_key_hash") FROM {backfill.q("silver", "vendas")}', backfill)
        results["backfill_in_slices_until_caught_up"] = (
            pending[:2] == [True, True] and pending[-1] is False and all(s["validation"]["passed"] for s in slices)
            and live_keys == source_rows - 1  # duplicate id 11 is one key
        )

        refusals = 0
        for who, why in (("", "reprocess"), (approver, "")):
            try:
                reset_watermark(dev, "vendas", who, cicd["approvers"]["prod"], why)
            except PermissionError:
                refusals += 1
        prod = Target(spec, work, "loja", "prod", policy, environ={})
        prod.ensure_schemas()
        try:
            reset_watermark(prod, "vendas", "Revisor", cicd["approvers"]["prod"], "reprocess")
        except PermissionError:
            refusals += 1
        reset_watermark(dev, "vendas", approver, cicd["approvers"]["prod"], "reprocess after source fix")
        reread = build()
        results["watermark_reset_needs_approval_and_rereads"] = (
            refusals == 3 and reread["run"]["tables"]["vendas"]["read"] >= 600 and reread["run"]["tables"]["vendas"]["bronze"] <= 2
            and reread["validation"]["passed"]
        )

        sleeps: list[float] = []
        cycles = stream(work, policy, quality_policy, model, dev, open_source, 300, max_cycles=2, sleep=sleeps.append, now=NOW)
        refused = 0
        for env, interval, who in (("prod", 300, approver), ("dev", 30, ""), ("staging", 300, "")):
            try:
                other = prod if env == "prod" else Target(spec, work, "loja", env, policy, environ={})
                stream(work, policy, quality_policy, model, other, open_source, interval, approver=who, max_cycles=1, sleep=sleeps.append, now=NOW)
            except (PermissionError, ValueError):
                refused += 1
        dev.set_halt(True, "eval", "stream halt test")
        halted = stream(work, policy, quality_policy, model, dev, open_source, 300, max_cycles=3, sleep=sleeps.append, now=NOW)
        dev.set_halt(False, approver, "resume after test")
        results["stream_cycles_and_rules"] = (
            len(cycles["cycles"]) == 2 and all(c["passed"] for c in cycles["cycles"]) and sleeps == [300]
            and refused == 3 and halted["stopped"] == "halt is active" and not halted["cycles"]
        )
        rejected = [r for r in (first, second, changed, flagged, reread) if r["run"]["guard_rejections"]]
        results["guard_without_update_or_merge"] = not rejected and "UPDATE" in policy["ddl_guard"]["forbidden_everywhere"]
        for item in (dev, backfill, prod):
            item.close()
    return results
