"""Versioned dataset store (config/data_layers_policy.json): datasets/<layer>/<dataset>/<version>/.

Versions are content-addressed (SHA-256 of data.csv), so writing the same data
twice yields the same version. Every version has a manifest with parents
(lineage) and the transformations applied; ``current.json`` points to the latest
version of each layer. Standard library only.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

LAYERS = ("raw", "clean", "curated")
DATASET_NAME = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")


class DataLayerError(ValueError):
    pass


def load_policy(root: Path) -> dict[str, Any]:
    path = root / "config" / "data_layers_policy.json"
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / "config" / "data_layers_policy.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_csv(path: Path, header: list[str], rows: Iterable[list[Any]]) -> int:
    count = 0
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        for row in rows:
            writer.writerow(["" if value is None else value for value in row])
            count += 1
    return count


def read_csv(path: Path) -> tuple[list[str], list[list[Any]]]:
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, [])
        return header, [[None if value == "" else value for value in row] for row in reader]


class DatasetStore:
    def __init__(self, root: Path, policy: dict[str, Any] | None = None) -> None:
        self.root = root.resolve()
        self.policy = policy or load_policy(self.root)
        self.base = self.root / self.policy["root"]

    def _dir(self, layer: str, dataset: str) -> Path:
        if layer not in LAYERS:
            raise DataLayerError(f"layer must be one of {LAYERS}")
        if not DATASET_NAME.match(dataset or ""):
            raise DataLayerError("dataset name: lowercase letters, digits and underscore (max 64)")
        return self.base / layer / dataset

    # --- writing --------------------------------------------------------------------------
    def write_rows(self, layer: str, dataset: str, header: list[str], rows: Iterable[list[Any]], **meta: Any) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / "data.csv"
            count = write_csv(staged, header, rows)
            return self.write_file(layer, dataset, staged, header=header, rows=count, **meta)

    def write_file(self, layer: str, dataset: str, data_file: Path, header: list[str] | None = None, rows: int | None = None,
                   parents: list[dict[str, Any]] | None = None, transformations: list[dict[str, Any]] | None = None,
                   source: dict[str, Any] | None = None, attachments: dict[str, Path] | None = None) -> dict[str, Any]:
        folder = self._dir(layer, dataset)
        sha = file_sha256(data_file)
        version = sha[:12]
        target = folder / version
        if header is None or rows is None:
            header, body = read_csv(data_file)
            rows = len(body)
        if not (target / "manifest.json").exists():
            target.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(data_file, target / "data.csv")
            for name, path in (attachments or {}).items():
                shutil.copyfile(path, target / name)
            manifest = {
                "schema": "synapse-dataset-manifest.v1",
                "dataset": dataset, "layer": layer, "version": version, "sha256": sha,
                "rows": rows, "columns": header,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "parents": parents or [], "transformations": transformations or [], "source": source or {},
                "attachments": sorted(attachments or {}),
            }
            (target / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
        (folder / "current.json").write_text(json.dumps({"version": version, "updated_at": datetime.now(timezone.utc).isoformat()}, indent=2), encoding="utf-8")
        size_mb = (target / "data.csv").stat().st_size / 1024 / 1024
        manifest["warnings"] = [self.policy["versioning"]["large_file_advice"]] if size_mb > self.policy["versioning"]["large_file_warning_mb"] else []
        return manifest

    # --- reading --------------------------------------------------------------------------
    def current_version(self, layer: str, dataset: str) -> str | None:
        pointer = self._dir(layer, dataset) / "current.json"
        return json.loads(pointer.read_text(encoding="utf-8"))["version"] if pointer.exists() else None

    def manifest(self, layer: str, dataset: str, version: str | None = None) -> dict[str, Any]:
        version = version or self.current_version(layer, dataset)
        path = self._dir(layer, dataset) / str(version) / "manifest.json"
        if not version or not path.exists():
            raise DataLayerError(f"no {layer} version of {dataset}; run the previous step first")
        return json.loads(path.read_text(encoding="utf-8"))

    def data_path(self, layer: str, dataset: str, version: str | None = None) -> Path:
        manifest = self.manifest(layer, dataset, version)
        return self._dir(layer, dataset) / manifest["version"] / "data.csv"

    def read(self, layer: str, dataset: str, version: str | None = None) -> tuple[list[str], list[list[Any]], dict[str, Any]]:
        manifest = self.manifest(layer, dataset, version)
        header, rows = read_csv(self._dir(layer, dataset) / manifest["version"] / "data.csv")
        return header, rows, manifest

    def verify(self, layer: str, dataset: str, version: str | None = None) -> bool:
        manifest = self.manifest(layer, dataset, version)
        return file_sha256(self.data_path(layer, dataset, manifest["version"])) == manifest["sha256"]

    def lineage(self, dataset: str, layer: str = "curated", version: str | None = None) -> list[dict[str, Any]]:
        chain = []
        manifest: dict[str, Any] | None = self.manifest(layer, dataset, version)
        while manifest:
            chain.append({
                "layer": manifest["layer"], "dataset": manifest["dataset"], "version": manifest["version"],
                "rows": manifest["rows"], "verified": self.verify(manifest["layer"], manifest["dataset"], manifest["version"]),
                "transformations": len(manifest["transformations"]), "source": manifest.get("source") or None,
            })
            parent = manifest["parents"][0] if manifest["parents"] else None
            manifest = self.manifest(parent["layer"], parent["dataset"], parent["version"]) if parent else None
        return chain

    def catalog(self) -> list[dict[str, Any]]:
        entries = []
        for layer in LAYERS:
            folder = self.base / layer
            for dataset_dir in sorted(p for p in folder.glob("*") if p.is_dir()) if folder.exists() else []:
                versions = sorted(p.name for p in dataset_dir.iterdir() if (p / "manifest.json").exists())
                entries.append({"layer": layer, "dataset": dataset_dir.name, "current": self.current_version(layer, dataset_dir.name), "versions": versions})
        return entries
