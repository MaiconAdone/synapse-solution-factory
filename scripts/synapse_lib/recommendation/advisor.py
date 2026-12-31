"""Data-driven recommendation: the simplest universe the real data supports.

Ladder analytics -> ml -> chatbolt -> ia -> hybrid. The problem statement (when given)
says which rung is needed; the data signals say whether that rung is supported. The
result is advisory: the user confirms the universe in chat.
"""

from __future__ import annotations

from typing import Any

from scripts.synapse_lib.recommendation.signals import normalize

LADDER = ["analytics", "ml", "chatbolt", "ia", "hybrid"]


def _needs(problem: str, policy: dict[str, Any]) -> set[str]:
    text = normalize(problem)
    return {universe for universe, hints in policy["problem_hints"].items() if any(hint in text for hint in hints)}


def unsupervised_tasks(problem: str, policy: dict[str, Any]) -> list[str]:
    """Segmentation, anomaly or association tasks the problem text asks for (policy unsupervised_hints)."""
    text = normalize(problem)
    return [task for task, hints in policy.get("unsupervised_hints", {}).items() if any(hint in text for hint in hints)]


def forecasting_wanted(problem: str, policy: dict[str, Any]) -> bool:
    """The problem text asks for future sales or demand (policy forecast_hints)."""
    text = normalize(problem)
    return any(hint in text for hint in policy.get("forecast_hints", []))


def _viability(signals: list[dict[str, Any]], policy: dict[str, Any], tasks: list[str] | None = None) -> dict[str, dict[str, Any]]:
    limits = policy["thresholds"]
    rows = max((s["rows"] for s in signals), default=0)
    analytics = [s["table"] for s in signals if s["rows"] >= limits["min_rows_analytics"] and (s["measures"] or s["categories"])]
    labels = [
        {"table": s["table"], **label} for s in signals if s["rows"] >= limits["min_rows_ml"]
        for label in s["label_candidates"] if label["enough_rows_per_class"]
    ]
    labels.sort(key=lambda item: not item["named_like_target"])
    forecast = [
        s["table"] for s in signals
        if s["rows"] >= limits["min_rows_ml"] and s["history_days"] >= limits["min_history_days_forecast"] and s["measures"]
    ]
    text = [
        {"table": s["table"], **column} for s in signals if s["rows"] >= limits["min_text_rows"] for column in s["free_text"]
    ]
    # Segmentation / anomaly problems need no label: enough rows and numeric measures (Han; Aggarwal).
    unsupervised = [
        s["table"] for s in signals
        if set(tasks or []) - {"association"} and s["rows"] >= limits["min_rows_ml"] and len(s["measures"]) >= limits.get("min_measures_unsupervised", 2)
    ]
    # Market basket problems need a transaction column and a different item column.
    if "association" in (tasks or []):
        for s in signals:
            basket = s.get("basket_columns", {})
            transactions, items = set(basket.get("transaction", [])), set(basket.get("item", []))
            if s["rows"] >= limits["min_rows_ml"] and transactions and items and len(transactions | items) > 1 and s["table"] not in unsupervised:
                unsupervised.append(s["table"])
    ml_ok, ai_ok = bool(labels or forecast or unsupervised), bool(text)
    return {
        "analytics": {"viable": bool(analytics), "evidence": {"tables": analytics},
                      "missing": [] if analytics else [f"a table with >= {limits['min_rows_analytics']} rows and a measure or category"]},
        "ml": {"viable": ml_ok, "evidence": {"label_candidates": labels[:5], "forecast_tables": forecast,
                                             "unsupervised_tables": unsupervised, "unsupervised_tasks": tasks or []},
               "missing": [] if ml_ok else [f"a label with >= {limits['min_rows_per_class']} rows per class in a table with >= {limits['min_rows_ml']} rows, or >= {limits['min_history_days_forecast']} days of dated history with a measure"]},
        "chatbolt": {"viable": ai_ok, "evidence": {"free_text": text[:5]},
                     "missing": [] if ai_ok else [f"free-text columns (average length >= {limits['free_text_min_avg_length']}) or documents for RAG"]},
        "ia": {"viable": ai_ok, "evidence": {"free_text": text[:5]},
               "missing": [] if ai_ok else ["free-text knowledge or documents, plus the tasks and tools to automate"]},
        "hybrid": {"viable": ml_ok and ai_ok, "evidence": {},
                   "missing": [] if ml_ok and ai_ok else ["ML signals and AI signals at the same time"]},
        "_rows": {"max_rows": rows},
    }


def recommend(signals: list[dict[str, Any]], policy: dict[str, Any], problem: str | None = None, requested: str | None = None) -> dict[str, Any]:
    tasks = unsupervised_tasks(problem or "", policy)
    viability = _viability(signals, policy, tasks)
    viability.pop("_rows")
    needs = _needs(problem or "", policy)
    if {"ml"} <= needs and needs & {"chatbolt", "ia"}:
        target = "hybrid"
    elif "ia" in needs:
        target = "ia"
    elif "chatbolt" in needs:
        target = "chatbolt"
    elif "ml" in needs:
        target = "ml"
    elif "analytics" in needs or not needs:
        target = "analytics"
    else:
        target = "analytics"
    status = "ready"
    if not viability[target]["viable"]:
        # Step down to the heaviest supported rung below the target; never step up alone.
        supported = [u for u in LADDER[: LADDER.index(target)] if viability[u]["viable"]]
        recommended = supported[-1] if supported else target
        status = "insufficient_data"
    else:
        recommended = target
    readiness = min((s["readiness"] for s in signals), default=0.0)
    blockers = [dict(b, table=s["table"]) for s in signals for b in s["blockers"]]
    if status == "ready" and (readiness < policy["thresholds"]["readiness_min"] or blockers):
        status = "needs_data_work"
    opportunities = [u for u in LADDER if viability[u]["viable"] and LADDER.index(u) > LADDER.index(recommended)]
    decisions = list(policy["pending_user_decisions"])
    if recommended not in {"ml", "hybrid"} or (tasks and not viability["ml"]["evidence"]["label_candidates"]):
        decisions.remove("confirm_target_column")
    if recommended in {"ml", "hybrid"} and tasks:
        decisions.append("confirm_ml_task")
    if problem:
        decisions.remove("confirm_business_problem")
    return {
        "schema": "synapse-data-driven-recommendation.v1",
        "recommended_universe": recommended,
        "problem_needs": target if needs else "not_stated",
        "status": status,
        "status_meaning": policy["status_values"][status],
        "readiness": round(readiness, 3),
        "blockers": blockers[:10],
        "ladder": [{"universe": u, **viability[u]} for u in LADDER],
        "opportunities": opportunities,
        "requested_universe": requested,
        "universe_confirmation": "" if not requested or requested == recommended
        else f"The data supports '{recommended}' while '{requested}' was requested; confirm the universe with the user in chat.",
        "pending_user_decisions": decisions,
        "rule": policy["rule"],
    }
