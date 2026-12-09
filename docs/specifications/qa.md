# Quality Assurance Specification

Applies to every universe. Source of truth: `config/qa_policy.json`.
Implementation: `scripts/synapse_lib/qa/` and the CLI `scripts/synapse_qa.py`.

## QA, QC and Testing on the existing structure

| Layer | Question | In Synapse |
|-------|----------|------------|
| QA (process) | does the process prevent defects? | QA plan drafted from the ADR, acceptance criteria (Dado / Quando / Entao), traceability, defects, UAT |
| QC (product) | does the product meet the criteria? | the existing gates: eval gates per universe, smoke, no regression, fine-tuning release (IA universes), data quality |
| Testing (evidence) | what ran and with which result? | pytest, evals, ML QA, lint, types, coverage, latency |

QC is not duplicated: the QA layer reads the evidence the local CI/CD already
produces (`artifacts/cicd/runs.jsonl`) and the data quality reports.

## QA plan and acceptance criteria

`python scripts/synapse_qa.py plan` drafts `qa/qa_plan.json` and `qa/qa_plan.md`
from `config/business_solution_analysis.json`: scope, risks (pending decisions of
every ADR section), test types from the universe capabilities, QC gates and
acceptance criteria - business success metric, reliable data, ML QA (ML
universes), governed agents (AI universes) and release to production. Each
criterion lists the evidence that verifies it: `eval:<mode>`, `test:<path>[::name]`,
`data_quality:<source>`, `uat` or `manual:<descricao>`. The plan stays a draft
until the user confirms it: `python scripts/synapse_qa.py plan --approve --approver "<nome>"`.
The factory drafts the plan when a project is created.

## Traceability

`python scripts/synapse_qa.py trace [--version <v>]` resolves every criterion
against the latest CI run, data quality reports and UAT: `passing`, `failing`,
`not_run`, `manual` or `uncovered`, plus the share of criteria covered.

## Defects

Append-only `qa/defects.jsonl` with severity (critical, high, medium, low),
origin (test, eval, data_quality, drift, guardrail, production, uat, review) and
lifecycle open -> in_progress -> fixed -> verified -> closed (plus wont_fix).
Moving to `verified` requires a regression case (test or eval) and `wont_fix`
requires a reason. `python scripts/synapse_qa.py sync` opens defects for new
critical/high data quality issues, quarantined failures of the improvement loop
and drift retraining requests, without duplicates.

## UAT and release to production

`python scripts/synapse_qa.py uat --version <v> --approver "<nome>" --decision accepted|rejected`.
UAT is required for prod when the ADR risk is medium, high, critical or unknown.
Prod promotion (`python scripts/synapse_ci.py promote --env prod ...`) now also
requires no open critical defects and, when required, UAT accepted for that
version. A rejected UAT opens a high defect.

## ML QA

`python scripts/run_evals.py ml_qa` gates the ML QA toolkit
(`scripts/synapse_lib/qa/ml_qa.py`) with planted defects: split leakage, target
leakage, segment gap (slice-based evaluation), calibration (ECE), fairness
(demographic parity and equal opportunity gaps), robustness (prediction flips
under 1% noise) and reproducibility. Projects call `run_ml_qa` with their own
test data, predictions and predict function. The gate runs in the CI/CD of the
ML and Hybrid universes.

## Code quality and latency

The local CI/CD now runs: `lint` (ruff, `ruff.toml`: pycodestyle errors and
pyflakes, no line length), `types` (mypy on the typed modules listed in the policy;
older modules are not blocking) and `coverage` (pytest-cov; minimum 70%, and never
more than 1 point below the best recorded value, kept in
`artifacts/cicd/coverage_baseline.json`). Synapse measures `scripts/synapse_lib`;
generated projects measure their own `src/` once it exists.
`python scripts/synapse_qa.py perf` checks local p95 latency of the FastAPI health
endpoint and of the LLM gateway overhead; real load tests come later.

## QA report

`python scripts/synapse_qa.py report [--version <v>]` writes
`artifacts/qa/qa_report.md` and `artifacts/qa/traceability.md` with the QA score:
40% criteria coverage, 30% QC gates of the latest CI, 20% open defects (penalties
50/20/5/1) and 10% UAT.

## Roles

`qa-lead` owns the plan, criteria and UAT flow; `qc-engineer` owns gates and
defect triage; `testing-qa` owns test and eval execution.
