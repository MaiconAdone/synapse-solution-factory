"""Raw layer: extract a table or a named query through the read-only connector.

Rows arrive already masked by the connector (sensitive columns become <masked>,
secrets/PII in text are redacted) and are stored unchanged as the raw version.
"""

from __future__ import annotations

from typing import Any

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector
from scripts.synapse_lib.data_layers.store import DataLayerError, DatasetStore


def extract(
    connector: ReadOnlyConnector,
    store: DatasetStore,
    dataset: str,
    table: str | None = None,
    query_name: str | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if bool(table) == bool(query_name):
        raise DataLayerError("give exactly one of table or query_name")
    limit = int(store.policy["extraction"]["max_rows"])
    if table:
        from scripts.synapse_lib.connectors.guard import check_identifier  # noqa: PLC0415

        check_identifier(table, connector.allowed)
        result = connector.run_query(f"SELECT * FROM {connector.engine.quote_table(table)}", max_rows=limit)
        origin: dict[str, Any] = {"table": table}
    else:
        result = connector.run_named(str(query_name), params or {}, max_rows=limit)
        origin = {"named_query": query_name, "parameters": sorted((params or {}).keys())}
    masked = [column for column in result.columns if connector._sensitive.search(column)]  # noqa: SLF001
    source = {
        "source_id": connector.source["id"], "engine": connector.source["engine"], **origin,
        "masked_columns": masked, "truncated": result.truncated, "max_rows": limit,
    }
    return store.write_rows("raw", dataset, result.columns, result.rows, source=source)
