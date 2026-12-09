"""Curated layer: statistical treatment of the current clean version by the
existing engine (scripts/treat_dataset.py, config/data_treatment_policy.json).

The treatment report travels with the curated version (treatment_report.md);
nothing is reimplemented here.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from scripts.synapse_lib.data_layers.store import DataLayerError, DatasetStore


def curate(store: DatasetStore, dataset: str, winsorize_outliers: bool = False) -> dict[str, Any]:
    try:
        from scripts.treat_dataset import treat_dataset  # noqa: PLC0415 - pandas lives in the project environment
    except ImportError as error:
        raise DataLayerError(f"the data treatment engine needs its dependencies (pip install -r requirements.txt): {error}") from error
    clean_manifest = store.manifest("clean", dataset)
    source_file = store.data_path("clean", dataset)
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "curated.csv"
        report = Path(tmp) / "treatment_report.md"
        result = treat_dataset(input_path=source_file, output_path=output, report_path=report, winsorize_outliers=winsorize_outliers)
        transformations = [{
            "step": "statistical_treatment",
            "engine": "scripts/treat_dataset.py",
            "policy": "config/data_treatment_policy.json",
            "rows_before": result.rows_before, "rows_after": result.rows_after,
            "columns_before": result.columns_before, "columns_after": result.columns_after,
            "winsorize_outliers": winsorize_outliers, "report": "treatment_report.md",
        }]
        parents = [{"layer": "clean", "dataset": dataset, "version": clean_manifest["version"], "sha256": clean_manifest["sha256"]}]
        return store.write_file("curated", dataset, output, parents=parents, transformations=transformations,
                                source=clean_manifest.get("source"), attachments={"treatment_report.md": report})
