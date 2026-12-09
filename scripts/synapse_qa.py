"""QA workspace command line (config/qa_policy.json).

    python scripts/synapse_qa.py plan [--force]                       # rascunho do plano a partir do ADR
    python scripts/synapse_qa.py plan --approve --approver "<nome>"   # confirmar plano e criterios
    python scripts/synapse_qa.py defect add --title "..." --severity high --origin test [--description "..."]
    python scripts/synapse_qa.py defect move --id DEF-0001 --status fixed --actor "<nome>" [--regression-case ...] [--reason ...]
    python scripts/synapse_qa.py defect list [--open]
    python scripts/synapse_qa.py sync                                 # defeitos de QA de dados, loop de melhoria e drift
    python scripts/synapse_qa.py uat --version <v> --approver "<nome>" --decision accepted|rejected [--notes "..."]
    python scripts/synapse_qa.py trace [--version <v>]
    python scripts/synapse_qa.py report [--version <v>]
    python scripts/synapse_qa.py perf
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.qa import QaError, QaWorkspace, load_policy  # noqa: E402
from scripts.synapse_lib.qa.perf import run_perf  # noqa: E402


def _print(payload) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse QA workspace.")
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--force", action="store_true")
    plan.add_argument("--approve", action="store_true")
    plan.add_argument("--approver", default="")
    defect = sub.add_parser("defect")
    defect_sub = defect.add_subparsers(dest="action", required=True)
    add = defect_sub.add_parser("add")
    add.add_argument("--title", required=True)
    add.add_argument("--severity", required=True)
    add.add_argument("--origin", required=True)
    add.add_argument("--description", default="")
    move = defect_sub.add_parser("move")
    move.add_argument("--id", required=True)
    move.add_argument("--status", required=True)
    move.add_argument("--actor", required=True)
    move.add_argument("--regression-case")
    move.add_argument("--reason")
    listing = defect_sub.add_parser("list")
    listing.add_argument("--open", action="store_true")
    sub.add_parser("sync")
    uat = sub.add_parser("uat")
    uat.add_argument("--version", required=True)
    uat.add_argument("--approver", required=True)
    uat.add_argument("--decision", required=True, choices=("accepted", "rejected"))
    uat.add_argument("--notes", default="")
    for name in ("trace", "report"):
        command = sub.add_parser(name)
        command.add_argument("--version")
    sub.add_parser("perf")
    args = parser.parse_args()

    workspace = QaWorkspace(ROOT)
    try:
        if args.command == "plan":
            result = workspace.approve_plan(args.approver) if args.approve else workspace.generate_plan(force=args.force)
            _print({"status": result["status"], "criteria": [c["id"] for c in result["acceptance_criteria"]], "plan": "qa/qa_plan.md"})
        elif args.command == "defect":
            if args.action == "add":
                _print(workspace.add_defect(args.title, args.severity, args.origin, args.description))
            elif args.action == "move":
                _print(workspace.move_defect(args.id, args.status, args.actor, args.regression_case, args.reason))
            else:
                _print(workspace.open_defects() if args.open else list(workspace.defects().values()))
        elif args.command == "sync":
            _print({"defects": [d["id"] for d in workspace.sync()]})
        elif args.command == "uat":
            _print(workspace.record_uat(args.version, args.approver, args.decision, args.notes))
        elif args.command == "trace":
            _print(workspace.trace(args.version))
        elif args.command == "report":
            report = workspace.report(args.version)
            _print({key: value for key, value in report.items() if key != "traceability"} | {"files": "artifacts/qa/"})
        elif args.command == "perf":
            result = run_perf(ROOT, load_policy(ROOT))
            _print(result)
            return 0 if result["passed"] else 1
    except QaError as error:
        _print({"ok": False, "error": str(error)})
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
