# Data Layers Specification

Applies to every universe. Source of truth: `config/data_layers_policy.json`.
Implementation: `scripts/synapse_lib/data_layers/` and the CLI `scripts/synapse_data.py`.

## Layers

| Layer | Label | Rule |
|-------|-------|------|
| `raw` | bruto | exactly what the read-only connector returned (sensitive columns masked); immutable |
| `clean` | limpo | structural, deterministic cleaning only, each action justified |
| `curated` | pronto para uso | statistical treatment by `scripts/treat_dataset.py` under `config/data_treatment_policy.json` |

Data lives in the project as versioned files:
`datasets/<layer>/<dataset>/<version>/data.csv` plus `manifest.json`, and
`datasets/<layer>/<dataset>/current.json` points to the current version. The
version id is the first 12 hex characters of the SHA-256 of `data.csv`: the same
data always produces the same version. Manifests carry rows, columns, parents
(lineage), transformations and the source (connector, table or named query,
masked columns, truncation) - never row values of sensitive columns. Files above
50 MB raise a warning: keep the manifest in git and the data in Git LFS.

## Flow

```powershell
python scripts/synapse_data.py quality --source <id>                                  # diagnose first
python scripts/synapse_data.py extract --source <id> --table <tabela> --dataset <nome>  # raw
python scripts/synapse_data.py clean   --dataset <nome>                                # clean
python scripts/synapse_data.py curate  --dataset <nome> [--winsorize]                  # curated
python scripts/synapse_data.py lineage --dataset <nome>                                # curated -> clean -> raw -> source
python scripts/synapse_data.py verify  --dataset <nome> [--layer raw|clean|curated]
python scripts/synapse_data.py datasets
```

Extraction goes only through the read-only connectors (allowlist, masking,
audit), up to 200,000 rows per extraction (`extraction.max_rows`).

## Clean steps

Each step maps to a data quality check and is detected from the data with the
profiler's criteria: standardize column names (snake_case, unique), trim
whitespace, empty strings to null, drop all-null columns (`column_all_null`), cast
numbers stored as text (`numeric_stored_as_text`), parse dates stored as text
(`date_stored_as_text`, ISO dates), unify categories that differ only by
case/whitespace (`inconsistent_categories`, most frequent spelling wins) and drop
exact duplicate rows (`duplicate_rows`). Never in clean: imputation, outlier
removal or business filtering. Masked columns are not touched.

## Curated

The curated layer runs the existing data treatment engine on the clean version
(imputation, rare categories - never periods such as `2026-08`, nor columns where
grouping would erase most rows, `max_rare_share` -, outlier flags or optional winsorization) and stores
its report as `treatment_report.md` beside the curated version. Nothing is
reimplemented.

## Connections

- Drift: `python scripts/synapse_ci.py drift --reference dataset:<nome> --current <arquivo>`
  uses the current curated version as the reference.
- CI/CD: `datasets/curated` is part of the release bundle, so each release
  carries the data versions it was validated with; the `data_layers` eval gate
  runs in every universe.
- Harness: component `data_layers`. ADR: the `data_access` section lists the
  layer commands.
