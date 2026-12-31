"""Synapse agent crews (Fase 10): a coordinator delegates to the specialists of a module.

Examples:
  python scripts/synapse_crew.py list
  python scripts/synapse_crew.py plan --crew data_engineering --source erp --model vendas --target dw_dev
  python scripts/synapse_crew.py run  --crew data_engineering --source erp --model vendas --target dw_dev [--workdir <projeto>] [--dry-run]
  python scripts/synapse_crew.py agents --sync     # Claude Code subagents in .claude/agents/crews
  python scripts/synapse_crew.py runs --last 5
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.crews import claude_agents  # noqa: E402
from scripts.synapse_lib.crews.coordinator import STATUS_LABEL, Coordinator, CrewError  # noqa: E402
from scripts.synapse_lib.crews.policy import load_policy, validate  # noqa: E402


def _print(payload: object) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse agent crews: coordinator + specialists per module.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    sub.add_parser("validate")
    for name in ("plan", "run"):
        command = sub.add_parser(name)
        command.add_argument("--crew", required=True)
        command.add_argument("--workdir", default=str(ROOT), help="project folder where the tools run (default: the Synapse)")
        command.add_argument("--source")
        command.add_argument("--model", help="data model name (synapse_de --project)")
        command.add_argument("--target")
        command.add_argument("--dataset", help="curated dataset (crew ml)")
        command.add_argument("--label", help="target column of the model (crew ml)")
        command.add_argument("--task", help="crew ml without --label: clustering, anomaly, association or forecasting")
        if name == "run":
            command.add_argument("--dry-run", action="store_true", help="show what each specialist would run")
            command.add_argument("--no-llm", action="store_true", help="skip the optional LLM briefings")
            command.add_argument("--by", default="", help="who started the run (audit)")
    agents = sub.add_parser("agents")
    agents.add_argument("--sync", action="store_true", help="write the Claude Code subagents")
    runs = sub.add_parser("runs")
    runs.add_argument("--last", type=int, default=10)
    args = parser.parse_args()

    policy = load_policy(ROOT)
    try:
        if args.command == "list":
            _print([{"crew": c["id"], "label": c["label"], "status": c["status"],
                     "specialists": [s["label"] for s in c.get("specialists", [])]} for c in policy["crews"]])
            return 0
        if args.command == "validate":
            problems = validate(policy, ROOT) + [f"stale subagent: {p}" for p in claude_agents.stale(ROOT, policy)]
            _print({"ok": not problems, "problems": problems})
            return 0 if not problems else 1
        if args.command == "agents":
            if args.sync:
                _print({"written": claude_agents.sync(ROOT, policy)})
                return 0
            stale = claude_agents.stale(ROOT, policy)
            _print({"in_sync": not stale, "stale": stale, "fix": "python scripts/synapse_crew.py agents --sync" if stale else None})
            return 0 if not stale else 1
        if args.command == "runs":
            path = ROOT / policy["audit"]["runs"]
            lines = path.read_text(encoding="utf-8").splitlines()[-args.last:] if path.exists() else []
            _print([json.loads(line) for line in lines if line.strip()])
            return 0
        params = {"source": args.source, "model": args.model, "target": args.target, "dataset": args.dataset, "label": args.label, "task": args.task}
        workdir = Path(args.workdir).resolve()
        if args.command == "plan":
            plan = Coordinator(ROOT, policy).plan(args.crew, workdir, params)
            for step in plan["steps"]:
                step["status_label"] = STATUS_LABEL.get(step["status"], step["status"])
            _print(plan)
            return 0
        coordinator = Coordinator(ROOT, policy, use_llm=not args.no_llm)
        result = coordinator.run(args.crew, workdir, params, by=args.by or getpass.getuser(), dry_run=args.dry_run)
        _print({key: result[key] for key in ("run_id", "outcome", "usage", "steps", "next", "report")})
        return 1 if result["outcome"] == "failed" else 0
    except (CrewError, ValueError) as error:
        _print({"ok": False, "error": str(error)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
