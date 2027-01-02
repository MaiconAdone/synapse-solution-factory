"""High-level operations used by the CLI and the eval: plan, build + validate, promote, halt/resume."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib.data_engineering import vault
from scripts.synapse_lib.data_engineering.build import QUARANTINE, Builder, bronze_columns, layers_in_use, silver_columns
from scripts.synapse_lib.data_engineering.gold import gold_objects, mart_views
from scripts.synapse_lib.data_engineering.design import model_hash, validate_model
from scripts.synapse_lib.data_engineering.gates import GateRunner, runs
from scripts.synapse_lib.data_engineering.guard import DdlGuard, GuardRejected
from scripts.synapse_lib.data_engineering.structure_watch import require_usable
from scripts.synapse_lib.data_engineering.target import DIALECTS, Target


class PromotionRefused(PermissionError):
    pass


def plan(policy: dict[str, Any], model: dict[str, Any], engine: str, env: str, estimated_rows: int) -> dict[str, Any]:
    """Dry-run: the SQL that would run, checked by the DDL guard, without touching the target."""

    class Names:  # naming only, no connection
        def __init__(self) -> None:
            self.dialect = DIALECTS[engine]()
            self.project, self.env, self.policy = model["project"], env, policy
            self.meta = policy["meta_schema"].format(project=self.project)

        def schema(self, layer: str) -> str:
            return str(policy["schema_name"].format(project=self.project, env=env, layer=layer))

        def q(self, layer: str, table: str) -> str:
            return self.dialect.qualify(self.meta if layer == "meta" else self.schema(layer), table)

    names = Names()
    confirmed = model.get("status") == "confirmed"
    statements: list[str] = []

    def create(layer: str, table: str, columns: list[tuple[str, str]]) -> None:
        body = ", ".join(f'"{c}" {names.dialect.types[k]}' for c, k in columns)
        statements.append(names.dialect.create_table(names.q(layer, table), body))

    load_ts = datetime.now(timezone.utc)
    for table in model["tables"]:
        create("bronze", table["name"], bronze_columns(table))
        create("silver", table["name"], silver_columns(model, table, confirmed))
        create("quarantine", table["name"], QUARANTINE)
    live = {t["name"]: silver_columns(model, t, confirmed) for t in model["tables"]}
    for obj in vault.vault_objects(names, model, live, load_ts, "<run_id>"):
        create("vault", obj["name"], obj["columns"])
        statements += [sql for sql, _ in obj["loads"]]
    for obj in gold_objects(names, model, load_ts):
        create("gold", obj["name"], obj["columns"])
        statements += [sql for sql, _ in obj["loads"]]
        if obj.get("upsert"):  # incremental fact: rows of the keys changed in the run
            columns = ", ".join(f'"{c}"' for c, _ in obj["columns"])
            statements += [f'DELETE FROM {names.q("gold", obj["name"])} WHERE "_key_hash" IN ({obj["upsert"]["keys_run"]})',
                           f'INSERT INTO {names.q("gold", obj["name"])} ({columns}) {obj["upsert"]["select_run"]}']
    statements += [f'CREATE VIEW {names.q("mart", view["name"])} AS {view["select"]}' for view in mart_views(names, model)]
    owned = {f"{names.schema(layer)}.{t}" for layer in policy["layers"] for t in [*(x["name"] for x in model["tables"])]}
    guard = DdlGuard(policy, names.dialect, {names.schema(layer) for layer in policy["layers"]} | {names.meta}, env, owned)
    checked = []
    for sql in statements:
        try:
            guard.check(sql)
            checked.append({"sql": sql, "guard": "ok"})
        except GuardRejected as error:
            checked.append({"sql": sql, "guard": f"rejected: {error}"})
    return {
        "project": model["project"], "env": env, "engine": engine, "model_hash": model_hash(model), "model_status": model.get("status"),
        "dry_run": True, "writes": 0, "estimated_source_rows": estimated_rows,
        "within_limit": estimated_rows <= int(policy["limits"]["max_source_rows_per_run"]),
        "model_problems": validate_model(model), "statements": checked,
        "guard_ok": all(item["guard"] == "ok" for item in checked),
        "pruning": "applied (model confirmed)" if confirmed else "not applied until the model is confirmed",
        "layers": layers_in_use(policy, model),
        "loads": {t["name"]: t.get("load", {"mode": "full"}) for t in model["tables"]},
    }


def build_and_validate(root: Path, policy: dict[str, Any], quality_policy: dict[str, Any], model: dict[str, Any], target: Target,
                       open_source: Callable[[], Any], trigger: str = "manual", now: datetime | None = None) -> dict[str, Any]:
    require_usable(root / quality_policy.get("outputs", {}).get("reports_dir", "artifacts/data_quality"), model)
    record = Builder(root, policy, model, target, open_source).run(trigger)
    validation = GateRunner(root, policy, quality_policy, model, target, now=now).run(record)
    return {"run": record, "validation": validation}


def latest_validation(target: Target, model: dict[str, Any]) -> dict[str, Any] | None:
    found = [r for r in runs(target) if r.get("type") == "validation" and r.get("model_hash") == model_hash(model)]
    return found[-1] if found else None


def check_promotion(policy: dict[str, Any], cicd_policy: dict[str, Any], model: dict[str, Any], to_env: str, approver: str | None,
                    from_validation: dict[str, Any] | None) -> None:
    rule = policy["promotion"].get(to_env)
    if rule is None:
        raise PromotionRefused(f"cannot promote to {to_env}; dev is built directly")
    if model.get("status") != "confirmed":
        raise PromotionRefused("model is a draft: confirm grain, dimensions and pruning in chat first (synapse_de.py confirm)")
    if not from_validation or not from_validation.get("passed"):
        raise PromotionRefused(f"the last run in {rule['from']} for this model did not pass the 12 gates")
    if not (approver or "").strip():
        raise PromotionRefused(f"promotion to {to_env} needs --approver")
    if "named_approver" in rule["requires"] and approver not in cicd_policy.get("approvers", {}).get("prod", []):
        raise PromotionRefused(f"{approver!r} is not a named production approver (config/cicd_policy.json approvers.prod)")


def set_halt(root: Path, policy: dict[str, Any], active: bool, who: str, reason: str, cicd_policy: dict[str, Any],
             target: Target | None = None) -> dict[str, Any]:
    path = root / policy["outputs"]["halt"]
    if not active and who not in cicd_policy.get("approvers", {}).get("prod", []):
        raise PromotionRefused(f"resume needs a named approver (config/cicd_policy.json approvers.prod); got {who!r}")
    if active:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"by": who, "reason": reason, "at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
    elif path.exists():
        path.unlink()
    if target is not None:
        target.set_halt(active, who, reason)
    return {"halt": active, "by": who, "reason": reason}
