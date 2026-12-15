"""Runtime agents readiness command line (config/solution_agents.json).

    python scripts/scaffold_solution_agents.py            # rascunho dos agentes a partir do ADR
    python scripts/synapse_agents.py check                # contrato + harness + eval pass^k + inventario de ferramentas
    python scripts/synapse_agents.py confirm --approver "<responsavel>"   # aprova ferramentas e permissoes
    python scripts/synapse_agents.py status
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.agent_readiness import AgentReadiness, AgentReadinessError  # noqa: E402


def _print(payload) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse runtime agents readiness.")
    parser.add_argument("command", choices=("check", "confirm", "status"))
    parser.add_argument("--approver", default="", help="confirm: who answers for tools and permissions")
    args = parser.parse_args()
    try:
        agents = AgentReadiness(ROOT)
        if args.command == "check":
            record = agents.check()
            _print({k: record[k] for k in ("architecture", "agents", "tool_inventory", "example_tools", "passed", "reasons")})
            return 0 if record["passed"] else 1
        if args.command == "confirm":
            _print({"confirmed": agents.confirm(args.approver)})
            return 0
        _print({"agents": agents.agents_path.exists(), "checked": bool(agents.readiness()),
                "passed": bool((agents.readiness() or {}).get("passed")), "approved": bool(agents.approval())})
        return 0
    except (AgentReadinessError, OSError, ValueError) as error:
        _print({"error": str(error)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
