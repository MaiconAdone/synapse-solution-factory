"""Read-only access to company databases (config/data_sources_policy.json).

    python scripts/synapse_data.py engines
    python scripts/synapse_data.py validate
    python scripts/synapse_data.py tables   --source <id>
    python scripts/synapse_data.py describe --source <id> --table <schema.tabela>
    python scripts/synapse_data.py sample   --source <id> --table <schema.tabela> [--limit 20]
    python scripts/synapse_data.py named    --source <id> --name <consulta> [--param inicio=2026-01-01]
    python scripts/synapse_data.py query    --source <id> --sql "SELECT ..." [--param chave=valor]
    python scripts/synapse_data.py discover --source <id>                 # catalogo + relacionamentos
    python scripts/synapse_data.py quality  --source <id> [--table <t>]   # QA de dados + relatorio
    python scripts/synapse_data.py structure --source <id>                # chaves, granularidade e relacionamentos provados pelos valores
    python scripts/synapse_data.py recommend --source <id> [--problem "..."]   # solucao mais simples que os dados sustentam
    python scripts/synapse_data.py extract  --source <id> --table <t> --dataset <nome>   # camada bruta
    python scripts/synapse_data.py clean    --dataset <nome>                # camada limpa
    python scripts/synapse_data.py curate   --dataset <nome> [--winsorize]  # camada pronta (treat_dataset)
    python scripts/synapse_data.py datasets | lineage --dataset <nome> | verify --dataset <nome>

Credentials come only from the environment variables named in config/data_sources.json.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.connectors import ConnectorError, QueryRejected, load_policy, open_connector, validate_sources  # noqa: E402
from scripts.synapse_lib.data_layers import DataLayerError, DatasetStore, clean, curate, extract  # noqa: E402
from scripts.synapse_lib.data_quality import DataQualityProfiler, write_outputs  # noqa: E402
from scripts.synapse_lib.data_quality import load_policy as load_quality_policy  # noqa: E402


def _params(items: list[str] | None) -> dict[str, str]:
    params = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise QueryRejected(f"parameter must be chave=valor: {item}")
        params[key] = value
    return params


def _print(payload) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def _installed(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse read-only data access.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("engines")
    sub.add_parser("validate")
    for name in ("tables", "describe", "sample", "named", "query", "discover", "quality", "structure"):
        command = sub.add_parser(name)
        command.add_argument("--source", required=True)
        if name in {"describe", "sample"}:
            command.add_argument("--table", required=True)
        if name == "sample":
            command.add_argument("--limit", type=int)
        if name == "named":
            command.add_argument("--name", required=True)
        if name == "query":
            command.add_argument("--sql", required=True)
        if name in {"named", "query"}:
            command.add_argument("--param", action="append")
        if name in {"quality", "structure"}:
            command.add_argument("--table", action="append", help="limit to these tables (repeatable)")
    extraction = sub.add_parser("extract")
    extraction.add_argument("--source", required=True)
    extraction.add_argument("--dataset", required=True)
    extraction.add_argument("--table")
    extraction.add_argument("--name", help="named query instead of a table")
    extraction.add_argument("--param", action="append")
    for name in ("clean", "curate", "lineage", "verify"):
        command = sub.add_parser(name)
        command.add_argument("--dataset", required=True)
        if name == "curate":
            command.add_argument("--winsorize", action="store_true")
        if name in {"lineage", "verify"}:
            command.add_argument("--layer", default="curated", choices=("raw", "clean", "curated"))
    sub.add_parser("datasets")
    advice = sub.add_parser("recommend", help="simplest solution the data supports (config/solution_recommendation_policy.json)")
    advice.add_argument("--source", required=True)
    advice.add_argument("--problem", help="business problem in the user's words")
    advice.add_argument("--universe", help="universe requested by the user, to compare")
    args = parser.parse_args()
    policy = load_policy(ROOT)

    try:
        if args.command == "recommend":
            from scripts.synapse_lib.recommendation import latest_report, load_policy as load_recommendation_policy, recommend, report_signals  # noqa: PLC0415

            rec_policy = load_recommendation_policy(ROOT)
            report_path = latest_report(ROOT, args.source)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            signals = report_signals(report, rec_policy)
            result = recommend(signals, rec_policy, args.problem, args.universe)
            result["data_quality_report"] = report_path.relative_to(ROOT).as_posix()
            result["signals"] = signals
            _print(result)
            return 0
        store = DatasetStore(ROOT)
        if args.command in {"clean", "curate", "datasets", "lineage", "verify"}:
            if args.command == "clean":
                _print(clean(store, args.dataset))
            elif args.command == "curate":
                _print(curate(store, args.dataset, winsorize_outliers=args.winsorize))
            elif args.command == "datasets":
                _print(store.catalog())
            elif args.command == "lineage":
                _print(store.lineage(args.dataset, layer=args.layer))
            else:
                verified = store.verify(args.layer, args.dataset)
                _print({"dataset": args.dataset, "layer": args.layer, "verified": verified})
                return 0 if verified else 1
            return 0
        if args.command == "engines":
            _print({
                name: {"driver": spec["driver_module"], "installed": _installed(spec["driver_module"]), "install": spec["pip"]}
                for name, spec in policy["engines"].items()
            })
            return 0
        if args.command == "validate":
            path = ROOT / policy["sources_file"]
            if not path.exists():
                _print({"ok": False, "error": f"{policy['sources_file']} not found; copy {policy['reference_implementation']['sources_template']}"})
                return 1
            problems = validate_sources(json.loads(path.read_text(encoding="utf-8-sig")), policy)
            _print({"ok": not problems, "problems": problems})
            return 0 if not problems else 1
        connector = open_connector(ROOT, args.source)
        try:
            if args.command == "tables":
                _print(connector.list_tables())
            elif args.command == "describe":
                _print(connector.describe_table(args.table))
            elif args.command == "sample":
                _print(connector.sample_rows(args.table, args.limit).as_dict())
            elif args.command == "named":
                _print(connector.run_named(args.name, _params(args.param)).as_dict())
            elif args.command == "query":
                _print(connector.run_query(args.sql, _params(args.param)).as_dict())
            elif args.command == "extract":
                _print(extract(connector, store, args.dataset, table=args.table, query_name=args.name, params=_params(args.param)))
                operations = ROOT / "config" / "operations.json"
                if operations.exists() and json.loads(operations.read_text(encoding="utf-8-sig")).get("on_load", True):
                    # Fase 7: data QA runs on every load (config/operations_policy.json -> triggers.on_load)
                    import subprocess  # noqa: PLC0415

                    subprocess.run([sys.executable, str(ROOT / "scripts" / "synapse_ops.py"), "run", "--source", args.source, "--trigger", "on_load"], check=False)
            elif args.command == "discover":
                _print(DataQualityProfiler(connector, ROOT).discover())
            elif args.command in {"quality", "structure"}:
                quality_policy = load_quality_policy(ROOT)
                report = DataQualityProfiler(connector, ROOT, policy=quality_policy).profile_source(args.table)
                target = write_outputs(report, ROOT, quality_policy["outputs"]["reports_dir"])
                if args.command == "structure":
                    _print({**report["structure"], "reports": str(target.relative_to(ROOT)),
                            "next": "confirme com o dono dos dados e copie declare para a fonte em config/data_sources.json"})
                    return 0
                _print({"summary": report["summary"], "scores": {t["table"]: t["score"] for t in report["tables"]}, "reports": str(target.relative_to(ROOT))})
                return 0 if report["summary"]["critical_issues"] == 0 else 1
        finally:
            connector.close()
    except (ConnectorError, QueryRejected, DataLayerError, ValueError) as error:
        _print({"ok": False, "error": str(error)})
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
