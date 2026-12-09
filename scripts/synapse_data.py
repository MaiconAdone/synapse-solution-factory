"""Read-only access to company databases (config/data_sources_policy.json).

    python scripts/synapse_data.py engines
    python scripts/synapse_data.py validate
    python scripts/synapse_data.py tables   --source <id>
    python scripts/synapse_data.py describe --source <id> --table <schema.tabela>
    python scripts/synapse_data.py sample   --source <id> --table <schema.tabela> [--limit 20]
    python scripts/synapse_data.py named    --source <id> --name <consulta> [--param inicio=2026-01-01]
    python scripts/synapse_data.py query    --source <id> --sql "SELECT ..." [--param chave=valor]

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


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse read-only data access.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("engines")
    sub.add_parser("validate")
    for name in ("tables", "describe", "sample", "named", "query"):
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
    args = parser.parse_args()
    policy = load_policy(ROOT)

    try:
        if args.command == "engines":
            _print({
                name: {"driver": spec["driver_module"], "installed": importlib.util.find_spec(spec["driver_module"]) is not None, "install": spec["pip"]}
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
        finally:
            connector.close()
    except (ConnectorError, QueryRejected) as error:
        _print({"ok": False, "error": str(error)})
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
