"""Handler that gives agents the approved numbers through the MCP gateway.

Use with templates/mcp/server.py: SYNAPSE_TOOL_HANDLERS=scripts.synapse_lib.analytics.mcp_handlers
(several modules are separated by commas). No agent has the tool until the user adds it to the
blueprint, because whoever talks to that agent will be able to read the company's numbers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[3]


def approved_number(args: dict[str, Any], dry_run: bool) -> dict[str, Any]:
    if dry_run:
        return {"would_read": args, "writes": False}
    from scripts.synapse_lib.analytics.approved_numbers import ApprovedNumbers

    return ApprovedNumbers(ROOT).answer(str(args["question"])) or {"status": "not_a_number_question", "numbers": [], "sources": [], "text": ""}


HANDLERS: dict[str, Callable[[dict[str, Any], bool], Any]] = {"approved_number": approved_number}
