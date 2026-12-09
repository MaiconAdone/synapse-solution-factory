"""Eval for the data layers: extract a synthetic database with known problems,
clean it and check each expected property (one case per property)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector, load_policy as load_access_policy
from scripts.synapse_lib.data_layers.clean import clean
from scripts.synapse_lib.data_layers.extract import extract
from scripts.synapse_lib.data_layers.store import DatasetStore, load_policy


def _database(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute('CREATE TABLE vendas ("ID Venda" INTEGER, "Valor Total" TEXT, "Data Venda" TEXT, Canal TEXT, Vazia TEXT, email TEXT)')
        rows = [(i, f" {100 + i % 9},50 ", f"{(i % 28) + 1:02d}/03/2026", ["Loja", "loja ", "App"][i % 3], None, f"c{i}@x.com") for i in range(1, 61)]
        connection.executemany("INSERT INTO vendas VALUES (?, ?, ?, ?, ?, ?)", rows + rows[:4])
        connection.commit()
    finally:
        connection.close()


def run_scenario(root: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "data").mkdir()
        _database(work / "data" / "eval.db")
        source = {"id": "eval", "engine": "sqlite", "path": "data/eval.db", "allowed_tables": ["vendas"]}
        connector = ReadOnlyConnector(source, load_access_policy(root), work)
        store = DatasetStore(work, load_policy(root))
        try:
            raw = extract(connector, store, "vendas", table="vendas")
            again = extract(connector, store, "vendas", table="vendas")
        finally:
            connector.close()
        cleaned = clean(store, "vendas")
        header, rows, _ = store.read("clean", "vendas")
        steps = {step["step"]: step for step in cleaned["transformations"]}
        lineage = store.lineage("vendas", layer="clean")
        return {
            "raw_masks_sensitive_columns": raw["source"]["masked_columns"] == ["email"] and all(r[header.index("email")] == "<masked>" for r in rows),
            "raw_is_content_addressed": raw["version"] == again["version"] and len(raw["version"]) == 12,
            "names_standardized": header[:4] == ["id_venda", "valor_total", "data_venda", "canal"],
            "empty_column_dropped": "vazia" not in header and "drop_all_null_columns" in steps,
            "numeric_text_cast": "valor_total" in [s.get("column") for s in cleaned["transformations"] if s["step"] == "cast_numeric_text"] and rows[0][1] == "101.5",
            "dates_parsed": rows[0][2] == "2026-03-02",
            "categories_normalized": {r[3] for r in rows} == {"loja", "App"},
            "duplicates_removed": steps.get("drop_exact_duplicates", {}).get("count") == 4 and cleaned["rows"] == 60,
            "lineage_complete_and_verified": [item["layer"] for item in lineage] == ["clean", "raw"] and all(item["verified"] for item in lineage),
            "clean_is_deterministic": clean(store, "vendas")["version"] == cleaned["version"],
            "manifest_has_required_fields": all(field in cleaned for field in load_policy(root)["manifest_fields"]),
            "no_values_in_manifest": "c1@x.com" not in json.dumps(cleaned),
        }
