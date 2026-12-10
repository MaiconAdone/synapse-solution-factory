"""Eval for continuous operation: a synthetic SQLite source changes between runs and the
monitor must alert exactly on regressions, open improvement-loop cases for serious
alerts, keep row values out of the history and only print schedule commands."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector, load_policy as load_access_policy
from scripts.synapse_lib.data_quality.evaluation import NOW, build_database
from scripts.synapse_lib.data_quality.profiler import DataQualityProfiler
from scripts.synapse_lib.improvement_loop import ImprovementLoop
from scripts.synapse_lib.operations.monitor import DataOpsMonitor, load_policy
from scripts.synapse_lib.operations.schedule import schedule_commands


def _mutate(path: Path, change: str) -> None:
    connection = sqlite3.connect(path)
    try:
        if change == "null_spike":
            connection.execute("UPDATE pedidos SET status = NULL WHERE id % 2 = 0")
        elif change == "row_drop":
            connection.execute("DELETE FROM pedidos WHERE id > 40")
        elif change == "table_dropped":
            connection.execute("DROP TABLE clientes")
        connection.commit()
    finally:
        connection.close()


def run_scenario(root: Path) -> dict[str, bool]:
    policy = load_policy(root)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "data").mkdir()
        database = work / "data" / "eval.db"
        build_database(database, None)
        sources = {"loja": {"id": "loja", "engine": "sqlite", "path": "data/eval.db", "allowed_tables": ["clientes", "pedidos"]},
                   "fora": {"id": "fora", "engine": "sqlite", "path": "data/nao_existe.db", "allowed_tables": ["x"]}}

        def profile(source: str) -> dict[str, Any]:
            connector = ReadOnlyConnector(sources[source], load_access_policy(root), work)
            try:
                return DataQualityProfiler(connector, root, now=NOW).profile_source()
            finally:
                connector.close()

        loop = ImprovementLoop(work)
        drift_calls: list[dict[str, Any]] = []

        def drift(pair: dict[str, Any]) -> dict[str, Any]:
            drift_calls.append(pair)
            return {"status": "drift" if pair["current"] == "mudou.csv" else "stable"}

        monitor = DataOpsMonitor(work, profile, policy, capture=loop.capture, drift=drift)
        kinds = lambda status: {a["kind"] for a in status["alerts"]}  # noqa: E731
        baseline = monitor.run(["loja"])
        unchanged = monitor.run(["loja"])
        _mutate(database, "null_spike")
        spiked = monitor.run(["loja"])
        cases_after_spike = len(loop.pending_reviews())
        _mutate(database, "row_drop")
        dropped = monitor.run(["loja"])
        _mutate(database, "table_dropped")
        missing = monitor.run(["loja"])
        unreachable = monitor.run(["fora"])
        drifted = monitor.run([], drift_pairs=[{"reference": "dataset:vendas", "current": "mudou.csv"}, {"reference": "dataset:vendas", "current": "igual.csv"}])
        history = monitor.history_path.read_text(encoding="utf-8")
        commands = schedule_commands(work, "loja", policy, python="python")
        return {
            "baseline_has_no_alerts": baseline["alerts"] == [] and baseline["sources"][0]["status"] == "baseline" and baseline["passed"],
            "unchanged_run_has_no_alerts": unchanged["alerts"] == [] and unchanged["sources"][0]["status"] == "compared",
            "null_spike_alerts": {"null_rate_increase", "new_high_issue"} <= kinds(spiked) and spiked["passed"],
            "serious_alerts_open_improvement_cases": spiked["improvement_loop_cases"] >= 1 and cases_after_spike >= 1,
            "row_drop_alerts": "row_count_drop" in kinds(dropped),
            "missing_table_is_critical": "table_missing" in kinds(missing) and not missing["passed"],
            "unreachable_source_is_critical": "source_unreachable" in kinds(unreachable) and not unreachable["passed"],
            "drift_pairs_raise_alerts": kinds(drifted) == {"drift"} and len(drift_calls) == 2,
            "history_has_no_row_values": "Cliente 7" not in history and "entregar no horario" not in history,
            "schedule_is_printed_not_created": commands["windows"].startswith("schtasks /Create") and "synapse_ops.py" in commands["windows"]
            and "run --trigger scheduled" in commands["cron"] and "never creates" in commands["note"],
        }
