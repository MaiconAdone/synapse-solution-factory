"""Handlers that expose the read-only connectors to agents through the MCP gateway.

Use with templates/mcp/server.py: SYNAPSE_TOOL_HANDLERS=scripts.synapse_lib.connectors.mcp_handlers.
Agents get catalog tools and named queries only (never ad-hoc SQL); every call
still passes the runtime guard, and dry runs describe the call without touching
the database.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib.connectors.connector import open_connector

ROOT = Path(__file__).resolve().parents[3]


def _with_connector(action: Callable[[Any, dict[str, Any]], Any]) -> Callable[[dict[str, Any], bool], Any]:
    def handler(args: dict[str, Any], dry_run: bool) -> Any:
        if dry_run:
            return {"would_read": args, "writes": False}
        connector = open_connector(ROOT, args["source_id"], actor="agent")
        try:
            return action(connector, args)
        finally:
            connector.close()

    return handler


HANDLERS: dict[str, Callable[[dict[str, Any], bool], Any]] = {
    "db_list_tables": _with_connector(lambda c, a: c.list_tables()),
    "db_describe_table": _with_connector(lambda c, a: c.describe_table(a["table"])),
    "db_sample_rows": _with_connector(lambda c, a: c.sample_rows(a["table"], a.get("limit")).as_dict()),
    "db_run_named_query": _with_connector(lambda c, a: c.run_named(a["query_name"], a.get("params") or {}).as_dict()),
}
