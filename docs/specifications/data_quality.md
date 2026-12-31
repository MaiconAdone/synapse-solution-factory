# Data Discovery and Data Quality Specification

Applies to every universe. Source of truth: `config/data_quality_policy.json`.
Implementation: `scripts/synapse_lib/data_quality/` over the read-only connectors
(`docs/specifications/data_access.md`).

## Principle

Diagnose before building. Profiling never changes data: corrections happen in the
data treatment step (`scripts/treat_dataset.py`, `config/data_treatment_policy.json`)
or in the curated layer. Shared thresholds (quasi-constant ratio, IQR multiplier)
come from the data treatment policy, so diagnosis and treatment agree.

## Discovery

`python scripts/synapse_data.py discover --source <id>` returns the catalog of the
allowlisted tables: columns, types, nullability, sensitive-column flags, row counts
and relationships - declared in `config/data_sources.json`
(`relationships: [{"from": "schema.tabela.coluna", "to": "schema.tabela.coluna"}]`)
or inferred from `<nome>_id` columns pointing to an allowlisted `<nome>`/`<nome>s`
table with an `id` column. Foreign keys of the database catalog enter with origin
`database` and win over the name of the column.

## Structure: keys, grain and relationships

`quality` also profiles the structure (`scripts/synapse_lib/data_quality/structure.py`,
limits in `data_quality_policy.json#structure`); `python scripts/synapse_data.py structure
--source <id>` prints it. Names suggest, values decide:

- Keys: primary and unique keys of the catalog; single columns unique over the whole
  table; when there is none, combinations of 2 or 3 columns, discarded on the sample
  first and then counted on the whole table. A key with up to 2% of repeated rows is
  reported as repeated, never hidden.
- Grain: what one row represents (`uma linha por pedido_id + item`), including history
  (`cod_produto + mes`), with its confidence.
- Relationships: a candidate by name is trusted only when at least 95% of its distinct
  values exist in the parent (80% is medium; below that it is rejected and leaves the
  catalog). A match only by value is shown as a possible coincidence and never used.
  Each one has cardinality, optionality and rows per parent.
- Probable role (fact, dimension, bridge) and dependencies between columns (city
  determines state).

Only SELECT aggregates run, with a query limit; what could not be checked is listed in
`notes`. Nothing is adopted silently: `declare` has the `primary_keys` and
`relationships` for the data owner to confirm and copy to the source. The model draft
uses the primary key of the database, the proved relationships and the grain, and it
still needs a person's confirmation. A composite foreign key is listed for manual review.

## Quality checks

| Dimension | Checks |
|-----------|--------|
| Completeness | empty table, column all null, null rate (warning 5%, high 30%) |
| Uniqueness | duplicated or null keys (declared `primary_keys` or `id`-like columns), duplicate rows |
| Validity | numbers or dates stored as text, outliers beyond Tukey fences (1.5 x IQR), far-out values (3 x IQR) |
| Consistency | constant columns, categories that differ only by case/whitespace |
| Timeliness | most recent date older than 30 days, dates in the future |
| Integrity | orphan foreign keys (LEFT JOIN count, read-only) |
| Privacy | sensitive column names, e-mail/CPF/secrets inside free text |

Counts, nulls and distinct values come from SQL aggregates over the whole table;
distribution checks use the capped, masked sample. When the table is larger than
the cap the sample is random and never sorts the table (`TABLESAMPLE BERNOULLI`
on PostgreSQL, `TABLESAMPLE PERCENT` on SQL Server, `SAMPLE` on Oracle,
`WHERE RAND() < p` on MySQL and Firebird; random order only on SQLite), never the
first rows; the method is in `__sample__`.
Outlier checks skip identifier columns.

Per-source options (`config/data_sources.json`):

- `optional_columns` (`COLUMN` or `table.COLUMN`): nulls expected by the process;
  `null_rate_high` becomes `null_rate_optional` (low).
- `historical_tables`: historical snapshots; `stale_data` is not raised and the
  age is still reported with `historical: true`.
- `pii_scan_exclude`: columns the owner confirmed as false positives of
  `pii_in_free_text` (e.g. order or policy numbers shaped like a CPF); the values
  stay masked, only the issue is not raised.

## Score

Issues add penalties (critical 25, high 10, medium 4, low 1). Critical, high and
table-level issues count in full; medium and low column issues count by density
(`10 * sum / columns`), so a wide table is not punished for its width. Markers
(`sensitive_column`, `null_rate_optional`) describe a column and do not lower the
score. Score = `100 * 100 / (100 + total)`: one critical issue gives 80 and it
never reaches 0, so a bad table still ranks against a worse one. Bands: good >= 85, attention >= 60,
critical below. Every issue
carries its dimension, severity and the suggested action from the data treatment
vocabulary (e.g. `exact_duplicate_removal`, `iqr_outlier_flagging`); domain
decisions stay with people.

## Outputs

`python scripts/synapse_data.py quality --source <id> [--table <t>]` writes, under
`artifacts/data_quality/<source>/<timestamp>/` (outside git):
`catalog.json`, `quality_report.json`, `quality_report.md` and
`data_contract_draft.yaml` (to be reviewed with the data owner). Reports contain
statistics and issues only - never row values. The command exits with 1 when
there are critical issues.

## Eval gate

`python scripts/run_evals.py data_quality` builds a clean synthetic SQLite
database and plants one defect per case (`evals/data_quality_cases.jsonl`): every
defect must be found and the clean database must raise nothing at medium severity
or above. The gate runs in the local CI/CD of every universe.

## Connections

- Harness: component `data_quality`.
- ADR: the `data_access` section carries the discovery and quality commands.
- Next phases: the QA layer consumes these issues as defects and acceptance
  criteria; the curated layer applies the treatments; the Analysis universe and
  the solution recommendation read the data profile.
