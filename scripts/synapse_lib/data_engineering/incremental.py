"""Incremental loads (phase 8d): watermark, CDC by query, soft deletes, backfill slices and micro-batches.

A table's `load` in the model says how it is read (confirmed in chat):

- full: the whole table every run (phases 8a-8c; silver rebuilt from the run).
- watermark: rows whose watermark column is >= the last value minus a lookback window,
  ordered by it; above the row limit the initial load continues in slices (backfill).
  Optional `deletes: key_scan` reads only the key columns to find rows gone from the source.
- cdc: the whole table, compared row by row with silver by key hash and row hash
  (inserts, updates and deletes); the table must fit the row limit.

Silver keeps the current version per key (`_key_hash`); unchanged rows are skipped. Rows
deleted in the source become `_deleted = 1` with `_changed_at` in silver and gold: nothing is
physically removed. Writes are upserts by key (delete + insert in one transaction, the Delta
merge in the lakehouse). Watermarks live in the meta table de_watermarks; a reset forces a
full reread and needs an approver (named approver in prod).
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable

from scripts.synapse_lib.data_engineering import vault

MODES = ("full", "watermark", "cdc")
DELETES = ("none", "key_scan")
BRONZE_EXTRA = [("_op", "text"), ("_key_hash", "key")]
SILVER_EXTRA = [("_key_hash", "key"), ("_deleted", "integer"), ("_changed_at", "timestamp")]
WATERMARK_TYPES = {"timestamp", "integer", "numeric"}


def load_spec(table: dict[str, Any]) -> dict[str, Any]:
    return table.get("load") or {"mode": "full"}


def is_incremental(table: dict[str, Any] | None) -> bool:
    return bool(table) and load_spec(table or {}).get("mode", "full") != "full"


def key_hash(values: list[Any]) -> str:
    return vault.hash_key(values)


def short(digest: str) -> int:
    """128 bits of the key hash: compact for the sets of keys seen in a run."""
    return int(digest[:32], 16)


# --- watermark values ------------------------------------------------------------------------------
def encode(value: Any, pending: bool = False) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        kind, text = "datetime", value.isoformat()
    elif isinstance(value, date):
        kind, text = "date", value.isoformat()
    elif isinstance(value, bool):
        kind, text = "int", str(int(value))
    elif isinstance(value, int):
        kind, text = "int", str(value)
    elif isinstance(value, (float, Decimal)):
        kind, text = "decimal", str(value)
    else:
        kind, text = "str", str(value)
    return json.dumps({"type": kind, "value": text, "pending": pending})


def decode(text: str | None) -> tuple[Any, bool]:
    if not text:
        return None, False
    item = json.loads(text)
    raw, kind = item["value"], item["type"]
    parsers: dict[str, Callable[[str], Any]] = {"datetime": datetime.fromisoformat, "date": date.fromisoformat, "int": int, "decimal": Decimal}
    value = parsers.get(kind, str)(raw)
    return value, bool(item.get("pending"))


def since(value: Any, lookback_days: float) -> Any:
    """Start of the next read: the last watermark minus the lookback window (late changes are caught again)."""
    delta = timedelta(days=lookback_days)
    if isinstance(value, datetime) or isinstance(value, date):
        return value - delta
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return value
        if len(value) == 10:
            return (parsed - delta).date().isoformat()
        sep = value[10] if len(value) > 10 else "T"
        return (parsed - delta).isoformat(sep=sep)
    return value  # numeric watermarks (ids, versions) have no time window


def last_watermark(target: Any, table_name: str) -> tuple[Any, bool]:
    rows = target.query(f'SELECT "value", "at" FROM {target.q("meta", "de_watermarks")} WHERE "env" = {target.dialect.param} '
                        f'AND "table_name" = {target.dialect.param} ORDER BY "at" DESC', [target.env, table_name])
    return decode(rows[0][0]) if rows else (None, False)


def save_watermark(target: Any, table_name: str, encoded: str, run_id: str, by: str) -> None:
    target.insert_rows("meta", "de_watermarks", ["env", "table_name", "value", "run_id", "by_whom", "at"],
                       [[target.env, table_name, encoded, run_id, by, datetime.now(timezone.utc).isoformat()]])


def reset_watermark(target: Any, table_name: str, approver: str, named_approvers: list[str], reason: str) -> dict[str, Any]:
    """Forces a full reread of the table on the next run (unchanged rows are still skipped)."""
    if not (approver or "").strip():
        raise PermissionError("watermark reset needs --approver")
    if target.env == "prod" and approver not in named_approvers:
        raise PermissionError(f"{approver!r} is not a named production approver (config/cicd_policy.json approvers.prod)")
    if not (reason or "").strip():
        raise PermissionError("watermark reset needs --reason")
    save_watermark(target, table_name, "", f"reset: {reason}"[:200], approver)
    target.commit()
    return {"table": table_name, "env": target.env, "reset_by": approver, "next_run": "full reread (unchanged rows skipped)"}


def watermarks(target: Any, model: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for table in model["tables"]:
        spec = load_spec(table)
        value, pending = last_watermark(target, table["name"]) if spec.get("mode") == "watermark" else (None, False)
        out.append({"table": table["name"], "mode": spec.get("mode", "full"), "watermark_column": spec.get("watermark"),
                    "last_value": None if value is None else str(value), "backfill_pending": pending})
    return out


# --- proposal, chat decision and validation -------------------------------------------------------
def propose_load(table: dict[str, Any], policy: dict[str, Any], id_hints: list[str]) -> dict[str, Any]:
    """What the profile supports; the decision is the user's (refine --load)."""
    rules = policy["incremental"]
    limit = int(policy["limits"]["max_source_rows_per_run"])
    rows = int(table.get("row_count") or 0)
    live = [c for c in table["columns"] if not c.get("prune") and not c.get("sensitive")]

    def id_like(name: str) -> bool:
        lowered = name.lower()
        return lowered == "id" or lowered.endswith("_id") or any(lowered.startswith(h) or lowered.endswith(h) for h in id_hints)

    keys = [c for c in live if id_like(c["name"]) and c.get("null_rate", 1) == 0 and rows and c.get("distinct") == rows]
    marks = [c for c in live if c["type"] == "timestamp" and c.get("null_rate", 1) == 0
             and any(h in c["name"].lower() for h in rules["watermark_name_hints"])]
    lookback = rules["lookback_days_default"]
    if keys and marks:
        return {"mode": "watermark", "key": [keys[0]["name"]], "watermark": marks[0]["name"], "lookback_days": lookback, "deletes": "key_scan",
                "why": f"{marks[0]['name']} records changes and {keys[0]['name']} is unique: read only what changed; deletes by key scan"}
    if keys and rows <= limit:
        return {"mode": "cdc", "key": [keys[0]["name"]],
                "why": f"no change-date column; {keys[0]['name']} is unique and {rows} rows fit the limit: compare row hashes by key"}
    if keys and keys[0]["type"] in {"integer", "numeric"}:
        return {"mode": "watermark", "key": [keys[0]["name"]], "watermark": keys[0]["name"], "lookback_days": 0, "deletes": "none",
                "why": f"{rows} rows above the limit and no change-date column: increasing {keys[0]['name']} captures inserts only; confirm the table is append-only"}
    return {"mode": "full", "why": "no unique, non-sensitive key in the profile: full load (tables above the limit wait for a key)"}


def parse_load(spec: str, model: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """TABLE=MODE[,watermark=COL][,key=C1+C2][,lookback=DAYS][,deletes=none|key_scan], or TABLE=proposal."""
    name, _, rest = spec.partition("=")
    parts = [p.strip() for p in rest.split(",") if p.strip()]
    table = next((t for t in model["tables"] if t["name"] == name.strip()), None)
    if table is None:
        raise ValueError(f"unknown table {name!r}; model has {[t['name'] for t in model['tables']]}")
    if parts and parts[0] == "proposal":
        proposal = dict(table.get("load_proposal") or {})
        proposal.pop("why", None)
        if not proposal:
            raise ValueError(f"{table['name']}: no load proposal in the model (design again)")
        return table["name"], proposal
    if not parts or parts[0] not in MODES:
        raise ValueError(f"{spec!r}: mode must be one of {MODES}")
    load: dict[str, Any] = {"mode": parts[0]}
    for item in parts[1:]:
        key, _, value = item.partition("=")
        if key == "watermark":
            load["watermark"] = value
        elif key == "key":
            load["key"] = [v for v in value.split("+") if v]
        elif key == "lookback":
            load["lookback_days"] = float(value)
        elif key == "deletes":
            load["deletes"] = value
        else:
            raise ValueError(f"{spec!r}: unknown option {key!r}")
    if load["mode"] == "watermark":
        load.setdefault("lookback_days", 1)
        load.setdefault("deletes", "none")
    return table["name"], load


def validate_load(model: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    for table in model.get("tables", []):
        spec = load_spec(table)
        mode = spec.get("mode", "full")
        if mode not in MODES:
            problems.append(f"{table['name']}: load mode {mode!r} unknown")
            continue
        if mode == "full":
            continue
        columns = {c["name"]: c for c in table["columns"]}
        for name in spec.get("key") or []:
            column = columns.get(name)
            if column is None or column.get("prune"):
                problems.append(f"{table['name']}: key {name} is not a live column")
            elif column.get("sensitive"):
                problems.append(f"{table['name']}: key {name} is sensitive (arrives masked): choose another key")
        if not spec.get("key"):
            problems.append(f"{table['name']}: {mode} load needs a key")
        if mode == "watermark":
            column = columns.get(spec.get("watermark") or "")
            if column is None or column.get("prune"):
                problems.append(f"{table['name']}: watermark {spec.get('watermark')} is not a live column")
            elif column.get("sensitive") or column["type"] not in WATERMARK_TYPES:
                problems.append(f"{table['name']}: watermark {column['name']} must be a non-sensitive date or number")
            if spec.get("deletes", "none") not in DELETES:
                problems.append(f"{table['name']}: deletes must be one of {DELETES}")
            if float(spec.get("lookback_days", 0)) < 0:
                problems.append(f"{table['name']}: lookback_days must be >= 0")
        elif spec.get("watermark") or spec.get("deletes"):
            problems.append(f"{table['name']}: cdc reads the whole table: no watermark or deletes option")
    return problems
