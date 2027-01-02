"""Architecture advisor: pattern and local platform from the data QA report, with evidence.

Advisory only: every recommendation lists its evidence and the alternatives discarded,
and the user confirms pattern and platform in chat. Statistics only, never row values.
"""

from __future__ import annotations

from typing import Any

from scripts.synapse_lib.data_engineering.structure_watch import structure_of


def report_profile(report: dict[str, Any]) -> dict[str, Any]:
    tables = [t for t in report.get("tables", [])]
    live = [t for t in tables if t.get("row_count")]
    columns = [stats for t in live for name, stats in t.get("columns", {}).items() if not name.startswith("__")]
    codes = [issue["code"] for t in live for issue in t.get("issues", [])]
    text_long = sum(1 for stats in columns if stats.get("kind") == "text" and (stats.get("avg_length") or 0) >= 60)
    return {
        "tables": len(tables),
        "tables_with_rows": len(live),
        "total_rows": sum(t.get("row_count", 0) for t in live),
        "largest_table_rows": max((t.get("row_count", 0) for t in live), default=0),
        "columns": len(columns),
        "relationships": len(report.get("catalog", {}).get("relationships", []) or report.get("relationships", []) or []),
        "dead_columns": codes.count("column_all_null") + codes.count("constant_column"),
        "pii_in_free_text": codes.count("pii_in_free_text"),
        "key_issues": sum(1 for c in codes if c.startswith("key_")),
        "long_text_columns": text_long,
        "measure_tables": sum(1 for t in live if any(s.get("kind") == "numeric" for n, s in t.get("columns", {}).items() if not n.startswith("__"))),
        "historical_tables": sum(1 for t in live if t.get("columns", {}).get("__freshness__", {}).get("historical")),
    }


def advise(report: dict[str, Any], source: dict[str, Any], policy: dict[str, Any], needs_low_latency: bool = False) -> dict[str, Any]:
    p = report_profile(report)
    limits = policy["advisor_thresholds"]
    patterns = policy["patterns"]

    def rec(pattern: str, why: str) -> dict[str, Any]:
        phase = patterns[pattern]["phase"]
        return {"pattern": pattern, "phase": phase, "available_now": phase <= policy["phase"], "evidence": why}

    recommended = [rec("medallion", "every source needs an immutable raw copy (bronze), treated data (silver) and modeled data (gold)")]
    if p["measure_tables"]:
        recommended.append(rec("star_schema", f"{p['measure_tables']} table(s) with numeric measures for facts; categories become dimensions"))
    candidates = []
    if p["measure_tables"]:
        candidates.append(rec("snowflake_schema", "hierarchies between categories are found in dev silver after the first build (synapse_de.py suggest); "
                                                "confirm each one in chat"))
    if p["tables_with_rows"] >= limits["vault_min_tables"] and p["relationships"] == 0:
        candidates.append(rec("data_vault_2", f"{p['tables_with_rows']} tables and no declared relationships: hubs/links keep history and lineage"))
    if p["tables_with_rows"] >= limits["marts_min_tables"]:
        candidates.append(rec("data_marts", f"{p['tables_with_rows']} tables: business areas get their own marts over gold"))
    if source.get("engine") == "files":
        candidates.append(rec("data_lake", "the source is a folder of files: keep them as the raw zone (Parquet by load date) before modeling"))
        candidates.append(rec("delta_lake", "Delta tables add versions (time travel), atomic writes and compaction to the lake files"))
    if p["long_text_columns"] or source.get("engine") == "files":
        candidates.append(rec("lakehouse", f"{p['long_text_columns']} long free-text column(s) or file sources: files plus SQL in one lakehouse"))
    if p["largest_table_rows"] >= limits["large_table_rows"] or needs_low_latency:
        reason = "low latency requested" if needs_low_latency else f"largest table has {p['largest_table_rows']:,} rows"
        candidates.append(rec("incremental_watermark", f"{reason}: load only what changed"))
        candidates.append(rec("cdc_by_query", "changes detected by watermark and row hash, sources stay read-only"))
    if p["dead_columns"] >= max(1, int(p["columns"] * limits["dead_column_share_for_pruning"])):
        candidates.append({"pattern": "silver_pruning", "phase": policy["phase"], "available_now": True,
                           "evidence": f"{p['dead_columns']} empty or constant columns: prune in silver after confirmation"})

    platforms = policy["advisable_platforms"]
    if p["total_rows"] > limits["postgresql_comfort_rows"]:
        platform, why = "duckdb_parquet_delta", f"{p['total_rows']:,} rows exceed the single-server comfort zone"
    else:
        platform, why = "postgresql", f"{p['total_rows']:,} rows fit one PostgreSQL server; open source, no license"
    def alternative_reason(name: str, spec: dict[str, Any]) -> str:
        if spec["build"]:
            return f"buildable now: {spec['fits']}; prefer it if the client already licenses and operates it"
        return f"phase {spec['phase']}: {spec['fits']}"

    alternatives = [{"platform": name, "phase": spec["phase"], "build_available": spec["build"], "why_not_now": alternative_reason(name, spec)}
                    for name, spec in platforms.items() if name != platform]
    if source.get("engine") in platforms and source.get("engine") != platform:
        alternatives = [a for a in alternatives if a["platform"] != source["engine"]]
        alternatives.insert(0, {"platform": source["engine"], "phase": platforms[source["engine"]]["phase"], "build_available": platforms[source["engine"]]["build"],
                                "why_not_now": "same engine as the source: fewer skills to learn; use a separate database and writer login, never the operational one"})
    return {
        "source": source.get("id"),
        "source_structure": structure_of(report),  # a newer profile with another structure asks for new advice
        "profile": p,
        "recommended": recommended,
        "candidates": candidates,
        "platform": {"recommended": platform, "target_engine": platforms[platform].get("engine", platform), "evidence": why,
                     "build_available": platforms[platform]["build"], "alternatives": alternatives,
                     "before_building": "python scripts/synapse_de.py doctor --target <id> (install references of the chosen target)"},
        "pii": "masked at extraction; free-text PII stays masked in bronze and silver" if p["pii_in_free_text"] else "no free-text PII found",
        "pending_user_decisions": ["confirm_pattern", "confirm_platform", "confirm_grain_and_dimensions", "confirm_pruning", "load_window"],
        "rule": "advisory: confirm pattern and platform in chat before designing",
    }


def explain_with_llm(advice: dict[str, Any], root: Any) -> dict[str, Any]:
    """Optional explanation by the data-architect agent through the LlmGateway (statistics only)."""
    import json  # noqa: PLC0415
    import os  # noqa: PLC0415

    if not os.getenv("ANTHROPIC_API_KEY"):
        return {"used": False, "reason": "ANTHROPIC_API_KEY not set; deterministic evidence above is complete"}
    from scripts.synapse_lib.llm_gateway import AnthropicAdapter, LlmGateway, LlmRequest  # noqa: PLC0415

    gateway = LlmGateway({"anthropic": AnthropicAdapter()}, root=root)
    request = LlmRequest(
        task_type="architecture_review", agent_id="data-architect", prompt_id="data-architecture-explain", prompt_version="1",
        stable_context="You explain data architecture recommendations to a business owner in Portuguese, in at most 8 bullet points, using only the statistics given. Never invent numbers.",
        user_message=json.dumps({k: advice[k] for k in ("profile", "recommended", "candidates", "platform")}, ensure_ascii=False),
        profile=None,
    )
    return {"used": True, **gateway.complete(request)}
