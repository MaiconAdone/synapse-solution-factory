"""Data discovery and data quality diagnosis: checks, score, reports without values, eval gate, CLI and wiring."""

import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer
from scripts.synapse_lib.connectors import ReadOnlyConnector, load_policy
from scripts.synapse_lib.data_quality import DataQualityProfiler, render_contract, render_markdown, write_outputs
from scripts.synapse_lib.data_quality.evaluation import build_database
from scripts.synapse_lib.eval_service import EvalService
from scripts.synapse_lib.harness_service import HarnessAuditor

ROOT = Path(__file__).resolve().parents[1]
ACCESS = load_policy(ROOT)
NOW = datetime(2026, 6, 30, tzinfo=timezone.utc)


def database(tmp_path, defect=None, **source_extra):
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    build_database(tmp_path / "data" / "q.db", defect)
    source = {"id": "q", "engine": "sqlite", "path": "data/q.db", "allowed_tables": ["clientes", "pedidos"], **source_extra}
    return ReadOnlyConnector(source, ACCESS, tmp_path)


def issues(report, code=None):
    found = [issue for table in report["tables"] for issue in table["issues"]]
    return [issue for issue in found if code is None or issue["code"] == code]


def test_clean_data_scores_good_and_catalog_infers_relationships(tmp_path):
    connector = database(tmp_path)
    report = DataQualityProfiler(connector, ROOT, now=NOW).profile_source()
    connector.close()
    assert {t["table"]: t["band"] for t in report["tables"]} == {"clientes": "good", "pedidos": "good"}
    assert report["catalog"]["relationships"] == [{"from": "pedidos.cliente_id", "to": "clientes.id", "origin": "inferred"}]
    assert report["summary"]["critical_issues"] == 0 and report["summary"]["tables_needing_attention"] == []


def test_defects_lower_the_score_with_dimension_and_action(tmp_path):
    connector = database(tmp_path, "key_duplicated")
    report = DataQualityProfiler(connector, ROOT, now=NOW).profile_source()
    connector.close()
    (issue,) = issues(report, "key_duplicated")
    assert issue["severity"] == "critical" and issue["dimension"] == "uniqueness" and "upstream" in issue["action"]
    pedidos = next(t for t in report["tables"] if t["table"] == "pedidos")
    # critical key issue counts in full (25); the low constant "observacao" column counts by density
    columns = len([name for name in pedidos["columns"] if not name.startswith("__")])
    assert pedidos["score"] == round(100 * 100 / (100 + 25 + 10 * 1 / columns), 1) and pedidos["band"] == "attention"


def test_declared_keys_and_relationships_override_inference(tmp_path):
    connector = database(
        tmp_path, "orphan_foreign_keys",
        primary_keys={"pedidos": ["id"]},
        relationships=[{"from": "pedidos.cliente_id", "to": "clientes.id"}],
    )
    report = DataQualityProfiler(connector, ROOT, now=NOW).profile_source()
    connector.close()
    assert [r["origin"] for r in report["catalog"]["relationships"]] == ["declared"]
    assert "(declared)" in issues(report, "orphan_foreign_keys")[0]["detail"]


def test_shared_thresholds_come_from_the_treatment_policy(tmp_path):
    connector = database(tmp_path, "far_out_values")
    profiler = DataQualityProfiler(connector, ROOT, now=NOW, treatment={"iqr_multiplier": 1.5, "quasi_constant_ratio": 0.99})
    assert issues(profiler.profile_source(), "far_out_values")
    connector.close()
    treatment = json.loads((ROOT / "config/data_treatment_policy.json").read_text(encoding="utf-8-sig"))["default_thresholds"]
    assert DataQualityProfiler(database(tmp_path / "b"), ROOT).treatment == treatment


def test_reports_carry_statistics_but_never_row_values(tmp_path):
    connector = database(tmp_path, "pii_in_free_text")
    report = DataQualityProfiler(connector, ROOT, now=NOW).profile_source()
    connector.close()
    target = write_outputs(report, tmp_path, "artifacts/data_quality")
    written = "".join(path.read_text(encoding="utf-8") for path in target.iterdir())
    assert {path.name for path in target.iterdir()} == {"catalog.json", "quality_report.json", "quality_report.md", "data_contract_draft.yaml"}
    assert "maria@empresa.com" not in written and "Cliente 1" not in written and "entregar no horario" not in written
    assert issues(report, "pii_in_free_text")[0]["severity"] == "high"
    assert "| pedidos |" in render_markdown(report)
    contract = render_contract(report)
    assert "owner: <confirmar com o usuario>" in contract and "- name: cliente_id" in contract


def test_keyword_named_columns_do_not_break_profiling(tmp_path):
    (tmp_path / "data").mkdir()
    connection = sqlite3.connect(tmp_path / "data/k.db")
    connection.execute('CREATE TABLE eventos (id INTEGER, "set" TEXT)')
    connection.executemany("INSERT INTO eventos VALUES (?, ?)", [(i, "a") for i in range(30)])
    connection.commit()
    connection.close()
    source = {"id": "k", "engine": "sqlite", "path": "data/k.db", "allowed_tables": ["eventos"]}
    connector = ReadOnlyConnector(source, ACCESS, tmp_path)
    report = DataQualityProfiler(connector, ROOT, now=NOW).profile_source()
    connector.close()
    assert report["tables"][0]["row_count"] == 30


def test_eval_gate_recall_and_no_false_alarms():
    result = EvalService(root=ROOT).run_data_quality_eval()
    assert result["passed"], result["results"]
    assert result["metrics"]["detection_recall"] == 1.0 and result["metrics"]["clean_false_alarms"] == 0.0
    assert result["cases_total"] >= 16


def test_cli_quality_writes_reports_and_flags_critical(tmp_path):
    project = tmp_path / "proj"
    (project / "config").mkdir(parents=True)
    connector = database(project, "key_duplicated")
    connector.close()
    (project / "config/data_sources.json").write_text(json.dumps({"sources": [connector.source]}), encoding="utf-8")
    code = (
        "import sys, runpy; sys.argv = ['synapse_data.py', 'quality', '--source', 'q'];"
        f"import scripts.synapse_data as cli; cli.ROOT = __import__('pathlib').Path(r'{project}');"
        "raise SystemExit(cli.main())"
    )
    completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
    assert completed.returncode == 1, completed.stdout + completed.stderr  # critical issue present
    output = json.loads(completed.stdout)
    assert output["summary"]["critical_issues"] == 1 and (project / output["reports"] / "quality_report.md").exists()


def test_data_quality_is_wired_into_harness_cicd_and_adr():
    for universe in ("ml", "ia", "chatbolt", "hybrid"):
        audit = HarnessAuditor(root=ROOT).audit(universe)
        assert "data_quality" in {c["id"] for c in audit["components"]} and audit["harness_ready"]
    cicd = json.loads((ROOT / "config/cicd_policy.json").read_text(encoding="utf-8-sig"))
    assert all(modes[0] == "data_quality" for modes in cicd["evals_by_universe"].values())
    analysis = BusinessSolutionAnalyzer(root=ROOT).analyze(project_goal="x", business_problem="dados no sql server e postgres", requested_universe="ML")
    assert analysis["data_access"]["engines_mentioned"] == ["postgresql", "sqlserver"]
    assert analysis["data_access"]["quality_command"].endswith("quality --source <id>")


def test_profiler_is_stdlib_only():
    code = "import sys; [sys.modules.__setitem__(m, None) for m in ('numpy', 'pandas', 'pydantic')]; sys.path.insert(0, '.'); import scripts.synapse_lib.data_quality; print('ok')"
    completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)
    assert completed.returncode == 0, completed.stderr


# --- calibration with real data: score, sample, optional columns, historical tables ----------


def test_score_never_saturates_and_keeps_ranking(tmp_path):
    from scripts.synapse_lib.data_quality.profiler import TableReport

    profiler = DataQualityProfiler(database(tmp_path), ROOT, now=NOW)
    bad, worse = TableReport("a", 1, 1, False), TableReport("b", 1, 1, False)
    bad.issues = [profiler._issue("key_null", "a", "id", "x")] * 8
    worse.issues = [profiler._issue("key_null", "b", "id", "x")] * 16
    profiler._score(bad)
    profiler._score(worse)
    profiler.connector.close()
    assert 0 < worse.score < bad.score < 60 and worse.band == "critical"


def test_markers_do_not_lower_and_width_does_not_punish(tmp_path):
    from scripts.synapse_lib.data_quality.profiler import TableReport

    profiler = DataQualityProfiler(database(tmp_path), ROOT, now=NOW)
    narrow, wide = TableReport("n", 1, 1, False), TableReport("w", 1, 1, False)
    narrow.columns = {f"c{i}": {} for i in range(4)}
    wide.columns = {f"c{i}": {} for i in range(40)}
    medium = profiler._issue("numeric_stored_as_text", "x", "c0", "x")
    narrow.issues = [medium] * 2
    wide.issues = [medium] * 20 + [profiler._issue("sensitive_column", "w", "c1", "x"), profiler._issue("null_rate_optional", "w", "c2", "x")] * 10
    profiler._score(narrow)
    profiler._score(wide)
    profiler.connector.close()
    assert narrow.score == wide.score  # same share of affected columns, markers ignored


def test_sample_is_random_when_table_exceeds_the_cap(tmp_path):
    connector = database(tmp_path)
    connector.limits = {**connector.limits, "max_rows": 5}
    seen = []
    original = connector.run_query
    connector.run_query = lambda sql, *a, **k: (seen.append(sql), original(sql, *a, **k))[1]
    report = DataQualityProfiler(connector, ROOT, now=NOW).profile_source()
    connector.close()
    assert any("ORDER BY RANDOM()" in sql for sql in seen)  # sqlite has no TABLESAMPLE: random order fallback
    assert {t["columns"]["__sample__"]["method"] for t in report["tables"]} == {"random"}


def test_engines_sample_without_sorting_large_tables():
    from scripts.synapse_lib.connectors.engines import get_engine

    queries = {name: get_engine(name).sample_query("t", 0.35) for name in ("postgresql", "sqlserver", "oracle", "mysql", "firebird")}
    assert queries["postgresql"] == "SELECT * FROM t TABLESAMPLE BERNOULLI (0.3500)"
    assert queries["sqlserver"] == "SELECT * FROM t TABLESAMPLE (0.3500 PERCENT)"
    assert queries["oracle"] == "SELECT * FROM t SAMPLE (0.3500)"
    assert queries["mysql"] == queries["firebird"] == "SELECT * FROM t WHERE RAND() < 0.003500"
    assert not any("ORDER BY" in sql for sql in queries.values())


def test_optional_columns_downgrade_null_rate(tmp_path):
    plain = DataQualityProfiler(database(tmp_path / "a", "null_rate_high"), ROOT, now=NOW).profile_source()
    (issue,) = issues(plain, "null_rate_high")
    column = issue["column"]
    optional = DataQualityProfiler(database(tmp_path / "b", "null_rate_high", optional_columns=[f"{issue['table']}.{column}"]), ROOT, now=NOW).profile_source()
    assert not issues(optional, "null_rate_high")
    assert [i["severity"] for i in issues(optional, "null_rate_optional")] == ["low"]


def test_historical_tables_are_not_flagged_stale(tmp_path):
    stale = DataQualityProfiler(database(tmp_path / "a", "stale_data"), ROOT, now=NOW).profile_source()
    (issue,) = issues(stale, "stale_data")
    historical = DataQualityProfiler(database(tmp_path / "b", "stale_data", historical_tables=[issue["table"]]), ROOT, now=NOW).profile_source()
    assert not issues(historical, "stale_data")
    table = next(t for t in historical["tables"] if t["table"] == issue["table"])
    assert table["columns"]["__freshness__"]["historical"] is True


def test_pii_scan_exclude_drops_only_confirmed_false_positives(tmp_path):
    found = DataQualityProfiler(database(tmp_path / "a", "pii_in_free_text"), ROOT, now=NOW).profile_source()
    (issue,) = issues(found, "pii_in_free_text")
    excluded = DataQualityProfiler(database(tmp_path / "b", "pii_in_free_text", pii_scan_exclude=[issue["column"]]), ROOT, now=NOW).profile_source()
    assert not issues(excluded, "pii_in_free_text")
    table = next(t for t in excluded["tables"] if t["table"] == issue["table"])
    assert table["columns"][issue["column"]]["pii_scan_excluded"] is True


def test_exact_sensitive_names_and_option_validation():
    from scripts.synapse_lib.connectors import validate_sources

    connector = ReadOnlyConnector({"id": "s", "engine": "sqlite", "path": "x.db", "allowed_tables": ["t"], "sensitive_columns": ["=SEGURADO"]}, ACCESS, ROOT)
    assert connector._sensitive.search("SEGURADO") and not connector._sensitive.search("SEGURADORA")
    problems = validate_sources({"sources": [{"id": "s", "engine": "sqlite", "path": "x.db", "allowed_tables": ["t"], "optional_columns": "x"}]}, ACCESS)
    assert any("optional_columns" in p for p in problems)


def test_a_timeout_on_a_big_table_splits_the_counts_instead_of_stopping(tmp_path):
    connector = database(tmp_path)
    whole = DataQualityProfiler(connector, ROOT, now=NOW).profile_source()
    run, failed = connector.run_query, []

    def slow(sql, *args, **kwargs):
        if sql.count("COUNT(DISTINCT") > 1 or ('COUNT("valor")' in sql):
            failed.append(sql)
            raise TimeoutError("statement timeout")
        return run(sql, *args, **kwargs)

    connector.run_query = slow
    split = DataQualityProfiler(connector, ROOT, now=NOW).profile_source()
    connector.close()
    assert failed and [t["row_count"] for t in split["tables"]] == [t["row_count"] for t in whole["tables"]]
    assert split["tables"][0]["columns"] == whole["tables"][0]["columns"]
