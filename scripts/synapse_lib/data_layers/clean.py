"""Clean layer: structural, deterministic cleaning of the current raw version.

Each step comes from config/data_layers_policy.json (clean_steps) and is detected
from the data with the same criteria as the data quality profiler, so every
action maps to a quality check. Nothing statistical happens here: no imputation,
no outlier removal and no business filtering (those belong to the curated layer
or to people). Masked columns are never touched.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from scripts.synapse_lib.data_layers.store import DatasetStore
from scripts.synapse_lib.data_quality.profiler import _parse_date, _parse_number, is_no_date

MASKED = "<masked>"


def snake_case(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    plain = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", plain)
    return re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_") or "coluna"


def _unique(names: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    result = []
    for name in names:
        seen[name] = seen.get(name, 0) + 1
        result.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    return result


def clean_rows(header: list[str], rows: list[list[Any]], parse_rate: float = 0.95) -> tuple[list[str], list[list[Any]], list[dict[str, Any]]]:
    actions: list[dict[str, Any]] = []
    new_header = _unique([snake_case(name) for name in header])
    renamed = {old: new for old, new in zip(header, new_header) if old != new}
    if renamed:
        actions.append({"step": "standardize_column_names", "detail": renamed})
    table = [list(row) for row in rows]

    trimmed = emptied = 0
    for row in table:
        for index, value in enumerate(row):
            if isinstance(value, str):
                stripped = value.strip()
                if stripped != value:
                    trimmed += 1
                if stripped == "":
                    emptied += 1
                    row[index] = None
                else:
                    row[index] = stripped
    if trimmed:
        actions.append({"step": "trim_whitespace", "count": trimmed})
    if emptied:
        actions.append({"step": "empty_strings_to_null", "count": emptied})

    keep = [i for i in range(len(new_header)) if any(row[i] is not None for row in table)] if table else list(range(len(new_header)))
    dropped = [new_header[i] for i in range(len(new_header)) if i not in keep]
    if dropped:
        actions.append({"step": "drop_all_null_columns", "issue": "column_all_null", "columns": dropped})
        new_header = [new_header[i] for i in keep]
        table = [[row[i] for i in keep] for row in table]

    for index, name in enumerate(new_header):
        values = [row[index] for row in table if row[index] is not None]
        if not values or any(value == MASKED for value in values):
            continue
        texts = [value for value in values if isinstance(value, str)]
        if not texts:
            continue
        numbers = [_parse_number(value) for value in values]
        if sum(n is not None for n in numbers) / len(values) >= parse_rate:
            invalid = 0
            integral = all(n is None or float(n).is_integer() for n in numbers)
            for row in table:
                if row[index] is None:
                    continue
                parsed = _parse_number(row[index])
                invalid += parsed is None
                row[index] = None if parsed is None else (int(parsed) if integral else parsed)
            actions.append({"step": "cast_numeric_text", "issue": "numeric_stored_as_text", "column": name, "invalid_to_null": invalid})
            continue
        dates = [_parse_date(value) for value in values if not is_no_date(value)]
        if dates and sum(d is not None for d in dates) / len(dates) >= parse_rate:
            invalid = 0
            for row in table:
                if row[index] is None:
                    continue
                moment = _parse_date(row[index])
                invalid += moment is None and not is_no_date(row[index])
                row[index] = None if moment is None else moment.date().isoformat()
            actions.append({"step": "parse_date_text", "issue": "date_stored_as_text", "column": name, "invalid_to_null": invalid})
            continue
        counts: dict[str, int] = {}
        for value in texts:
            counts[value] = counts.get(value, 0) + 1
        if len(counts) <= max(2, len(texts) * 0.5):
            groups: dict[str, list[str]] = {}
            for value in counts:
                groups.setdefault(re.sub(r"\s+", " ", value.lower()), []).append(value)
            mapping = {variant: max(variants, key=lambda v: counts[v]) for variants in groups.values() if len(variants) > 1 for variant in variants}
            changed = {k: v for k, v in mapping.items() if k != v}
            if changed:
                for row in table:
                    if row[index] in changed:
                        row[index] = changed[row[index]]
                actions.append({"step": "normalize_category_case", "issue": "inconsistent_categories", "column": name, "mapping": changed})

    seen: set[tuple[Any, ...]] = set()
    unique_rows = []
    for row in table:
        key = tuple(row)
        if key not in seen:
            seen.add(key)
            unique_rows.append(row)
    if len(unique_rows) < len(table):
        actions.append({"step": "drop_exact_duplicates", "issue": "duplicate_rows", "count": len(table) - len(unique_rows)})
    return new_header, unique_rows, actions


def clean(store: DatasetStore, dataset: str) -> dict[str, Any]:
    header, rows, raw = store.read("raw", dataset)
    new_header, new_rows, actions = clean_rows(header, rows)
    parents = [{"layer": "raw", "dataset": dataset, "version": raw["version"], "sha256": raw["sha256"]}]
    return store.write_rows("clean", dataset, new_header, new_rows, parents=parents, transformations=actions, source=raw.get("source"))
