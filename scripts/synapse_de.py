"""Agentic data engineering (config/data_engineering_policy.json), phase 8d.

    python scripts/synapse_de.py advise   --source <id> [--low-latency] [--explain]
    python scripts/synapse_de.py design   --project <p> --source <id> --target <t> [--table <t> ...]
    python scripts/synapse_de.py suggest  --project <p>                         # hierarquias (snowflake) na silver de dev
    python scripts/synapse_de.py refine   --project <p> [--snowflake dim_filho:dim_pai] [--attribute dim:coluna]
                                          [--scd2 dim] [--scd1 dim] [--mart nome=medida,...:dim_x,...] [--drop-mart nome]
                                          [--vault on|off] [--load tabela=watermark,watermark=col,key=id,lookback=1,deletes=key_scan]
                                          [--load tabela=cdc,key=id] [--load tabela=proposal|full]   # volta o modelo para rascunho
    python scripts/synapse_de.py confirm  --project <p> --approver "<nome>"     # depois de confirmar no chat
    python scripts/synapse_de.py plan     --project <p> [--env dev]             # dry-run, nao escreve
    python scripts/synapse_de.py build    --project <p>                         # dev: carga + 12 portoes
    python scripts/synapse_de.py promote  --project <p> --to staging|prod --approver "<nome>"
    python scripts/synapse_de.py status   [--last 10] | rejections [--last 20] | morning | schedule
    python scripts/synapse_de.py halt     --by "<quem>" --reason "..."  |  resume --approver "<nome>"
    python scripts/synapse_de.py doctor   [--target <t>]                        # o que instalar antes de construir
    python scripts/synapse_de.py lake     optimize|history|vacuum --project <p> [--env dev] [--layer gold --table fact_x]
                                          [--retention-days 30 --approver "<nome>" --execute]   # vacuum: dry-run por padrao
    python scripts/synapse_de.py watermark --project <p> [--env dev] [--reset --table <t> --approver "<nome>" --reason "..."]
    python scripts/synapse_de.py stream   --project <p> [--env dev|staging] [--interval 300] [--cycles N] [--approver "<nome>"]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.data_engineering import (  # noqa: E402
    PromotionRefused, Target, TargetError, advise, detect_hierarchies, refine, build_and_validate, check_promotion, latest_validation, load_model, load_policy,
    load_target, morning_report, plan, propose_model, save_model, schedule_command, set_halt,
)
from scripts.synapse_lib.data_engineering.advisor import explain_with_llm  # noqa: E402
from scripts.synapse_lib.data_engineering.structure_watch import accept, require_usable  # noqa: E402


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def _json(relative: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((ROOT / relative).read_text(encoding="utf-8-sig"))
    return data


def _source(source_id: str) -> dict[str, Any]:
    path = ROOT / "config" / "data_sources.json"
    if not path.exists():
        raise TargetError("config/data_sources.json not found")
    sources = {item["id"]: item for item in json.loads(path.read_text(encoding="utf-8-sig")).get("sources", [])}
    if source_id not in sources:
        raise TargetError(f"unknown source {source_id}")
    return sources[source_id]


def _report(source_id: str) -> dict[str, Any]:
    from scripts.synapse_lib.recommendation import latest_report  # noqa: PLC0415

    data: dict[str, Any] = json.loads(latest_report(ROOT, source_id).read_text(encoding="utf-8"))
    return data


def _open_source(source_id: str) -> Any:
    from scripts.synapse_lib.connectors import open_connector  # noqa: PLC0415

    return open_connector(ROOT, source_id, actor="data-engineering")


def _target(policy: dict[str, Any], model: dict[str, Any], env: str) -> Target:
    from scripts.synapse_lib.data_engineering.lake import open_target  # noqa: PLC0415

    return open_target(load_target(ROOT, model["target"], policy), ROOT, model["project"], env, policy, dict(os.environ))


def _jsonl(relative: str, last: int) -> list[dict[str, Any]]:
    path = ROOT / relative
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [json.loads(line) for line in lines[-last:] if line.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse agentic data engineering (phase 8d).")
    sub = parser.add_subparsers(dest="command", required=True)
    a = sub.add_parser("advise")
    a.add_argument("--source", required=True)
    a.add_argument("--low-latency", action="store_true")
    a.add_argument("--explain", action="store_true", help="optional LLM explanation (statistics only)")
    d = sub.add_parser("design")
    d.add_argument("--project", required=True)
    d.add_argument("--source", required=True)
    d.add_argument("--target", required=True)
    d.add_argument("--table", action="append")
    d.add_argument("--force", action="store_true")
    sg = sub.add_parser("suggest")
    sg.add_argument("--project", required=True)
    rf = sub.add_parser("refine")
    rf.add_argument("--project", required=True)
    for flag in ("--snowflake", "--attribute", "--scd2", "--scd1", "--mart", "--drop-mart", "--load", "--key"):
        rf.add_argument(flag, action="append")
    rf.add_argument("--vault", choices=("on", "off"))
    c = sub.add_parser("confirm")
    c.add_argument("--project", required=True)
    c.add_argument("--approver", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--project", required=True)
    p.add_argument("--env", default="dev")
    b = sub.add_parser("build")
    b.add_argument("--project", required=True)
    pr = sub.add_parser("promote")
    pr.add_argument("--project", required=True)
    pr.add_argument("--to", required=True, choices=("staging", "prod"))
    pr.add_argument("--approver", default="")
    sv = sub.add_parser("serve", help="approved gold -> datasets/curated, compared with the warehouse, for KPIs, charts and models")
    sv.add_argument("--project", required=True)
    sv.add_argument("--env", default="dev", choices=("dev", "staging", "prod"))
    sv.add_argument("--dataset", help="name of the curated dataset (default: dw_<fact table>)")
    st = sub.add_parser("status")
    st.add_argument("--last", type=int, default=10)
    rj = sub.add_parser("rejections")
    rj.add_argument("--last", type=int, default=20)
    sub.add_parser("morning")
    sub.add_parser("schedule")
    h = sub.add_parser("halt")
    h.add_argument("--by", required=True)
    h.add_argument("--reason", required=True)
    r = sub.add_parser("resume")
    r.add_argument("--approver", required=True)
    wm = sub.add_parser("watermark")
    wm.add_argument("--project", required=True)
    wm.add_argument("--env", default="dev")
    wm.add_argument("--reset", action="store_true")
    wm.add_argument("--table")
    wm.add_argument("--approver", default="")
    wm.add_argument("--reason", default="")
    st = sub.add_parser("stream")
    st.add_argument("--project", required=True)
    st.add_argument("--env", default="dev")
    st.add_argument("--interval", type=int)
    st.add_argument("--cycles", type=int, help="stop after N cycles (default: until halt, a failed gate or Ctrl+C)")
    st.add_argument("--approver", default="")
    dr = sub.add_parser("doctor")
    dr.add_argument("--target")
    lk = sub.add_parser("lake")
    lk.add_argument("action", choices=("optimize", "history", "vacuum"))
    lk.add_argument("--project", required=True)
    lk.add_argument("--env", default="dev")
    lk.add_argument("--layer", default="gold")
    lk.add_argument("--table")
    lk.add_argument("--retention-days", type=int, default=30)
    lk.add_argument("--approver", default="")
    lk.add_argument("--execute", action="store_true", help="vacuum for real (default: dry-run)")
    args = parser.parse_args()

    policy = load_policy(ROOT)
    quality_policy = _json("config/data_quality_policy.json")
    cicd = _json("config/cicd_policy.json")
    reports_dir = ROOT / quality_policy["outputs"]["reports_dir"]
    try:
        if args.command == "advise":
            advice = advise(_report(args.source), _source(args.source), policy, args.low_latency)
            if args.explain:
                advice["explanation"] = explain_with_llm(advice, ROOT)
            out = ROOT / policy["outputs"]["dir"] / "advice" / f"{args.source}.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(advice, indent=2, ensure_ascii=False), encoding="utf-8")
            _print(advice)
            return 0
        if args.command == "design":
            existing = ROOT / policy["project_files"]["models_dir"] / f"{args.project}.json"
            if existing.exists() and not args.force:
                _print({"ok": False, "error": f"{existing.relative_to(ROOT).as_posix()} exists; use --force to replace the draft"})
                return 2
            load_target(ROOT, args.target, policy)
            hints = _json("config/solution_recommendation_policy.json")["id_name_hints"]
            model = propose_model(args.project, _source(args.source), args.target, _report(args.source), policy, hints, args.table)
            replaced = None
            if existing.exists():  # --force: the confirmed choices of the previous version stay readable
                replaced = ROOT / policy["outputs"]["dir"] / "models_replaced" / f"{args.project}_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
                replaced.parent.mkdir(parents=True, exist_ok=True)
                replaced.write_bytes(existing.read_bytes())
            path = save_model(ROOT, policy, model)
            _print({"model": path.relative_to(ROOT).as_posix(), "status": model["status"], "previous_version": replaced.relative_to(ROOT).as_posix() if replaced else None,
                    "tables": len(model["tables"]), "star": model["star"],
                    "unique_keys": {t["name"]: t.get("unique_key") for t in model["tables"]},
                    "marts": model["marts"], "vault": {k: model["vault"][k] for k in ("enabled", "reason")} | {"hubs": [h["name"] for h in model["vault"]["hubs"]]},
                    "next": "revise o modelo e confirme no chat grao, chaves unicas, dimensoes, poda, marts e vault; depois: synapse_de.py confirm"})
            return 0
        if args.command == "suggest":
            model = load_model(ROOT, policy, args.project)
            target = _target(policy, model, "dev")
            try:
                found = detect_hierarchies(target, model)
            finally:
                target.close()
            model.setdefault("proposals", {})["hierarchies"] = found
            save_model(ROOT, policy, model)
            _print({"project": args.project, "hierarchies": found,
                    "next": "confirme no chat; depois: synapse_de.py refine --project <p> --snowflake dim_filho:dim_pai"})
            return 0
        if args.command == "refine":
            model = load_model(ROOT, policy, args.project)
            refine(model, snowflake=args.snowflake, attributes=args.attribute, scd2=args.scd2, scd1=args.scd1, marts=args.mart,
                   drop_marts=args.drop_mart, vault=args.vault, load=args.load, key=args.key)
            save_model(ROOT, policy, model)
            _print({"project": args.project, "status": model["status"], "dimensions": (model.get("star") or {}).get("dimensions", []),
                    "marts": model.get("marts", []), "vault_enabled": (model.get("vault") or {}).get("enabled", False),
                    "loads": {t["name"]: t.get("load", {"mode": "full"}) for t in model["tables"]},
                    "unique_keys": {t["name"]: (t.get("unique_key") or {}).get("columns") for t in model["tables"]},
                    "next": "confirme no chat; depois: synapse_de.py confirm"})
            return 0
        if args.command == "confirm":
            model = load_model(ROOT, policy, args.project)
            accepted = accept(reports_dir, model)
            model.update({"status": "confirmed", "confirmed_by": args.approver, "confirmed_at": datetime.now(timezone.utc).isoformat()})
            save_model(ROOT, policy, model)
            _print({"project": args.project, "status": "confirmed", "confirmed_by": args.approver, "source_changes_accepted": accepted})
            return 0
        if args.command == "plan":
            model = load_model(ROOT, policy, args.project)
            spec = load_target(ROOT, model["target"], policy)
            estimated = sum(int(t.get("row_count", 0)) for t in model["tables"])
            result = plan(policy, model, spec["engine"], args.env, estimated)
            out = ROOT / policy["outputs"]["plans"] / f"{args.project}_{args.env}.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
            _print({k: v for k, v in result.items() if k != "statements"} | {"statements": len(result["statements"]), "plan_file": out.relative_to(ROOT).as_posix()})
            return 0 if result["guard_ok"] and result["within_limit"] else 1
        if args.command in {"build", "promote"}:
            model = load_model(ROOT, policy, args.project)
            env = "dev"
            warnings = require_usable(reports_dir, model, confirmation=args.command == "promote")
            if args.command == "promote":
                origin = _target(policy, model, policy["promotion"][args.to]["from"])
                try:
                    check_promotion(policy, cicd, model, args.to, args.approver, latest_validation(origin, model))
                finally:
                    origin.close()
                env = args.to
            target = _target(policy, model, env)
            try:
                result = build_and_validate(ROOT, policy, quality_policy, model, target, lambda: _open_source(model["source"]),
                                            trigger=args.command if not getattr(args, "approver", "") else f"promote by {args.approver}")
            finally:
                target.close()
            _print({"source_changes_to_review": warnings, "run": result["run"], "validation": {"passed": result["validation"]["passed"],
                    "failed": [g for g in result["validation"]["gates"] if not g["passed"]]}})
            return 0 if result["validation"]["passed"] else 1
        if args.command == "serve":
            from scripts.synapse_lib.data_engineering.serving import serve  # noqa: PLC0415

            model = load_model(ROOT, policy, args.project)
            require_usable(reports_dir, model)
            target = _target(policy, model, args.env)
            try:
                receipt = serve(ROOT, policy, model, target, args.dataset)
            finally:
                target.close()
            _print({**receipt, "next": "rascunhe os KPIs: python scripts/synapse_analytics.py init"})
            return 0
        if args.command == "status":
            _print(_jsonl(policy["outputs"]["runs"], args.last))
            return 0
        if args.command == "rejections":
            _print(_jsonl(policy["outputs"]["rejections"], args.last))
            return 0
        if args.command == "morning":
            _print(morning_report(ROOT, policy))
            return 0
        if args.command == "schedule":
            _print(schedule_command(ROOT, policy))
            return 0
        if args.command == "watermark":
            from scripts.synapse_lib.data_engineering.incremental import reset_watermark, watermarks  # noqa: PLC0415

            model = load_model(ROOT, policy, args.project)
            target = _target(policy, model, args.env)
            try:
                target.ensure_schemas()
                if args.reset:
                    if args.table not in {t["name"] for t in model["tables"]}:
                        raise TargetError(f"--reset needs --table, one of {[t['name'] for t in model['tables']]}")
                    _print(reset_watermark(target, args.table, args.approver, cicd.get("approvers", {}).get("prod", []), args.reason))
                else:
                    _print(watermarks(target, model))
            finally:
                target.close()
            return 0
        if args.command == "stream":
            from scripts.synapse_lib.data_engineering.stream import stream  # noqa: PLC0415

            model = load_model(ROOT, policy, args.project)
            target = _target(policy, model, args.env)
            interval = args.interval or int(policy["incremental"]["stream"]["default_interval_seconds"])
            try:
                result = stream(ROOT, policy, quality_policy, model, target, lambda: _open_source(model["source"]), interval,
                                approver=args.approver, max_cycles=args.cycles,
                                on_cycle=lambda cycle: print(json.dumps(cycle, ensure_ascii=False), flush=True))
            finally:
                target.close()
            _print(result)
            return 0 if all(c["passed"] for c in result["cycles"]) else 1
        if args.command == "doctor":
            from scripts.synapse_lib.data_engineering.doctor import doctor  # noqa: PLC0415

            spec = load_target(ROOT, args.target, policy) if args.target else None
            result = doctor(policy, spec, dict(os.environ))
            _print(result)
            return 0 if result["ok"] else 1
        if args.command == "lake":
            from scripts.synapse_lib.data_engineering.lake import LakeTarget  # noqa: PLC0415

            model = load_model(ROOT, policy, args.project)
            target = _target(policy, model, args.env)
            if not isinstance(target, LakeTarget):
                target.close()
                raise TargetError(f"target {model['target']} is not a lakehouse")
            try:
                if args.action == "optimize":
                    _print({"optimized": target.optimize()})
                elif args.action == "history":
                    if not args.table:
                        raise TargetError("history needs --table")
                    _print(target.history(args.layer, args.table))
                else:
                    _print({"dry_run": not args.execute, "vacuum": target.vacuum(args.retention_days, args.approver, cicd.get("approvers", {}).get("prod", []), dry_run=not args.execute)})
            finally:
                target.close()
            return 0
        if args.command == "halt":
            _print(set_halt(ROOT, policy, True, args.by, args.reason, cicd))
            return 0
        _print(set_halt(ROOT, policy, False, args.approver, "resume", cicd))
        return 0
    except (TargetError, PromotionRefused, ValueError, PermissionError) as error:
        _print({"ok": False, "error": str(error)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
