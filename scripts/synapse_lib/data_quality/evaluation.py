"""Eval for the data quality profiler: plant one known defect per case in a clean
synthetic SQLite database and check that the profiler finds it (recall), and
that the clean database raises nothing at medium severity or above (false alarms).
"""

from __future__ import annotations

import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector, load_policy as load_access_policy
from scripts.synapse_lib.data_quality.profiler import DataQualityProfiler

NOW = datetime(2026, 6, 30, tzinfo=timezone.utc)
SEVERE = {"critical", "high", "medium"}


def _clean_rows() -> tuple[list[tuple], list[tuple]]:
    clientes = [(i, f"Cliente {i}", ["sul", "norte", "leste"][i % 3]) for i in range(1, 41)]
    pedidos = [
        (i, (i % 40) + 1, 100.0 + (i * 37) % 50, ["novo", "pago", "enviado"][i % 3], (NOW - timedelta(days=i % 10)).date().isoformat(), "entregar no horario comercial")
        for i in range(1, 121)
    ]
    return clientes, pedidos


def _inject(defect: str | None, clientes: list[list], pedidos: list[list]) -> tuple[str, str]:
    """Mutate rows in place; return (pedidos valor type, pedidos data type)."""
    valor_type, data_type = "REAL", "DATE"
    if defect == "key_duplicated":
        pedidos[5][0] = pedidos[4][0]
    elif defect == "key_null":
        pedidos[5][0] = None
    elif defect == "null_rate_high":
        for row in pedidos[:50]:
            row[3] = None
    elif defect == "column_all_null":
        for row in pedidos:
            row[5] = None
    elif defect == "duplicate_rows":
        pedidos.extend([list(row) for row in pedidos[:10]])
        for offset, row in enumerate(pedidos[-10:]):
            row[0] = 1000 + offset
        pedidos.extend([list(row) for row in pedidos[-10:]])
    elif defect == "numeric_stored_as_text":
        valor_type = "TEXT"
        for row in pedidos:
            row[2] = str(row[2])
    elif defect == "date_stored_as_text":
        data_type = "TEXT"
        for row in pedidos:
            row[4] = datetime.fromisoformat(row[4]).strftime("%d/%m/%Y")
    elif defect == "far_out_values":
        pedidos[7][2] = 1_000_000.0
    elif defect == "constant_column":
        for row in pedidos:
            row[5] = "mesma observacao"
            row[3] = "pago"
    elif defect == "inconsistent_categories":
        for row in pedidos[::4]:
            row[3] = row[3].upper() + " "
    elif defect == "stale_data":
        for row in pedidos:
            row[4] = (datetime.fromisoformat(row[4]) - timedelta(days=200)).date().isoformat()
    elif defect == "future_dates":
        pedidos[3][4] = (NOW + timedelta(days=40)).date().isoformat()
    elif defect == "orphan_foreign_keys":
        pedidos[9][1] = 9999
    elif defect == "pii_in_free_text":
        pedidos[2][5] = "cliente pediu contato em maria@empresa.com"
    elif defect == "table_empty":
        pedidos.clear()
    elif defect is not None:
        raise ValueError(f"unknown defect {defect}")
    return valor_type, data_type


def build_database(path: Path, defect: str | None) -> None:
    clientes, pedidos = (list(map(list, rows)) for rows in _clean_rows())
    valor_type, data_type = _inject(defect, clientes, pedidos)
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE clientes (id INTEGER, nome TEXT, regiao TEXT)")
        connection.execute(f"CREATE TABLE pedidos (id INTEGER, cliente_id INTEGER, valor {valor_type}, status TEXT, data_pedido {data_type}, observacao TEXT)")
        connection.executemany("INSERT INTO clientes VALUES (?, ?, ?)", clientes)
        connection.executemany("INSERT INTO pedidos VALUES (?, ?, ?, ?, ?, ?)", pedidos)
        connection.commit()
    finally:
        connection.close()  # sqlite3's context manager commits but does not close (file stays locked on Windows)


def evaluate_case(case: dict[str, Any], root: Path) -> dict[str, Any]:
    if case.get("scenario") == "structure":  # known keys, grain and relationships of an invented legacy database
        from scripts.synapse_lib.data_quality.structure_evaluation import profile_legacy, structure_checks  # noqa: PLC0415

        checks = structure_checks(profile_legacy(root))
        right = sorted(name for name, ok in checks.items() if ok)
        return {"id": case["id"], "expected": sorted(checks), "found": right, "recall": len(right) / len(checks), "false_alarms": [], "passed": len(right) == len(checks)}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "data").mkdir()
        build_database(work / "data" / "eval.db", case.get("inject"))
        source = {"id": "eval", "engine": "sqlite", "path": "data/eval.db", "allowed_tables": ["clientes", "pedidos"]}
        connector = ReadOnlyConnector(source, load_access_policy(root), work)
        try:
            report = DataQualityProfiler(connector, root, now=NOW).profile_source()
        finally:
            connector.close()
    found = {(issue["code"], issue["severity"]) for table in report["tables"] for issue in table["issues"]}
    codes = {code for code, _ in found}
    expected = set(case.get("expect", []))
    severe = sorted(code for code, severity in found if severity in SEVERE)
    clean = case.get("inject") is None
    return {
        "id": case["id"],
        "expected": sorted(expected),
        "found": sorted(codes),
        "recall": (len(expected & codes) / len(expected)) if expected else 1.0,
        "false_alarms": severe if clean else [],
        "passed": expected <= codes and (not clean or not severe),
    }
