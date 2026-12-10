import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer  # noqa: E402
from scripts.synapse_lib.data_engineering import DdlGuard, GuardRejected, advise, load_policy, propose_model, validate_model  # noqa: E402
from scripts.synapse_lib.data_engineering.evaluation import run_scenario  # noqa: E402
from scripts.synapse_lib.data_engineering.target import PostgresDialect, SqliteDialect, TargetError, load_target, snake  # noqa: E402
from scripts.synapse_lib.data_engineering.transforms import TransformFailed, apply  # noqa: E402

POLICY = load_policy(ROOT)


def test_end_to_end_scenario_passes_every_check():
    outcome = run_scenario(ROOT)
    assert len(outcome) == 12 and all(outcome.values()), [name for name, ok in outcome.items() if not ok]


@pytest.mark.parametrize("sql", [
    'DROP TABLE "p_prod_gold"."fact_x"',
    'INSERT INTO "erp"."clientes" ("a") VALUES (1)',
    'UPDATE "p_dev_silver"."x" SET "a" = 1',
    'DELETE FROM "p_dev_silver"."x"; DROP TABLE "p_dev_silver"."x"',
    'GRANT SELECT ON "p_dev_gold"."x" TO public',
    "SELECT 1",
])
def test_guard_rejects_unsafe_statements(sql):
    guard = DdlGuard(POLICY, PostgresDialect(), {"p_prod_gold", "p_dev_silver", "p_meta"}, "prod", set())
    with pytest.raises(GuardRejected):
        guard.check(sql)


def test_guard_allows_project_writes_and_dev_drop_of_own_objects():
    guard = DdlGuard(POLICY, PostgresDialect(), {"p_dev_silver", "p_meta"}, "dev", {"p_dev_silver.x"})
    for sql in ['CREATE SCHEMA IF NOT EXISTS "p_dev_silver"', 'DROP TABLE IF EXISTS "p_dev_silver"."x"',
                'INSERT INTO "p_dev_silver"."x" ("update") SELECT \'GRANT\' FROM "p_dev_silver"."x"', 'COPY "p_dev_silver"."x" ("a") FROM STDIN']:
        assert guard.check(sql) == sql
    with pytest.raises(GuardRejected, match="created by the engine"):
        guard.check('DROP TABLE IF EXISTS "p_dev_silver"."other"')


def test_transforms_cast_normalize_and_fail_into_quarantine():
    numeric = {"name": "v", "type": "numeric", "transforms": [{"name": "cast_numeric"}]}
    assert apply(numeric, "1.234,56") == Decimal("1234.56") and apply(numeric, " 12,5 ") == Decimal("12.5")
    with pytest.raises(TransformFailed):
        apply(numeric, "n/d")
    category = {"name": "r", "type": "text", "transforms": [{"name": "trim"}, {"name": "normalize_category"}]}
    assert apply(category, "  norte  sul ") == "NORTE SUL" and apply(category, "   ") is None
    assert apply({"name": "d", "type": "timestamp", "transforms": []}, "31/12/2025").year == 2025


def test_statements_without_parameters_are_sent_without_placeholder_parsing(tmp_path):
    from scripts.synapse_lib.data_engineering.target import Target

    calls = []

    class Cursor:
        def execute(self, *args):
            calls.append(args)

    class Connection:
        def cursor(self):
            return Cursor()

    spec = {"id": "dw", "engine": "postgresql", "database": "x"}
    target = Target(spec, tmp_path, "pp", "dev", POLICY, environ={}, connect=lambda *a: Connection())
    target.execute('INSERT INTO "pp_dev_gold"."dim_date" ("k") SELECT k % 100 FROM "pp_dev_silver"."t"')
    target.execute('SELECT 1 FROM "pp_dev_gold"."t" WHERE a = %s', [1])
    assert len(calls[0]) == 1 and calls[1][1] == [1]


def test_dialects_qualify_and_adapt():
    assert PostgresDialect().qualify("p_dev_gold", "fact") == '"p_dev_gold"."fact"'
    assert SqliteDialect().qualify("p_dev_gold", "fact") == '"p_dev_gold__fact"'
    assert SqliteDialect().referenced_objects('SELECT * FROM "p_dev_gold__fact_x"') == [("p_dev_gold", "fact_x")]
    assert snake("Valor Total (R$)") == "valor_total_r" and snake("2024") == "c_2024"


def _report():
    columns = {
        "id": {"kind": "numeric", "sample_distinct": 900},
        "valor": {"kind": "text", "parsed_as": "numeric", "sample_distinct": 800},
        "regiao": {"kind": "text", "sample_distinct": 4},
        "cpf": {"kind": "numeric", "sensitive": True, "sample_distinct": 900},
        "vazia": {"kind": "text", "sample_distinct": 0},
    }
    issues = [{"code": "numeric_stored_as_text", "column": "valor", "severity": "medium"},
              {"code": "column_all_null", "column": "vazia", "severity": "medium"}]
    return {"tables": [{"table": "dbo.vendas", "row_count": 900, "columns": columns, "issues": issues}]}


def test_design_keeps_sensitive_as_text_and_prunes_only_with_reason():
    model = propose_model("loja", {"id": "erp", "historical_tables": ["dbo.vendas"]}, "dw", _report(), POLICY, ["id"])
    cols = {c["name"]: c for c in model["tables"][0]["columns"]}
    assert cols["cpf"]["type"] == "text" and cols["cpf"]["transforms"] == []
    assert cols["valor"]["type"] == "numeric" and cols["vazia"]["prune"] and cols["vazia"]["prune_reason"]
    assert model["star"]["fact"]["measures"] == ["valor"] and model["tables"][0]["historical"] and model["status"] == "draft"
    assert validate_model(model) == []
    cols["valor"]["transforms"][0]["reason"] = ""
    assert validate_model(model)


def test_codes_and_flags_are_not_measures():
    from scripts.synapse_lib.data_engineering.design import _is_measure

    limits = POLICY["advisor_thresholds"]

    def col(name, distinct):
        return {"source": name, "name": name, "type": "numeric", "sample_distinct": distinct}

    assert _is_measure(col("vl_entrada", 900, ), limits, ["id"]) and _is_measure(col("quantidade", 9), limits, ["id"])
    assert not any(_is_measure(col(n, d), limits, ["id"]) for n, d in [("flag_bio", 2), ("cd_cli", 9000), ("filialorigem", 1000), ("diretoria", 7), ("cliente_id", 900)])


def test_advisor_flags_vault_marts_and_incremental_for_large_legacy():
    tables = [{"table": f"t{i}", "row_count": 2_000_000 if i == 0 else 10, "columns": {"v": {"kind": "numeric"}}, "issues": []} for i in range(25)]
    advice = advise({"tables": tables, "catalog": {"relationships": []}}, {"id": "erp", "engine": "mysql"}, POLICY)
    candidates = {c["pattern"] for c in advice["candidates"]}
    assert {"data_vault_2", "data_marts", "incremental_watermark", "cdc_by_query"} <= candidates
    assert advice["platform"]["recommended"] == "postgresql" and advice["platform"]["alternatives"][0]["platform"] == "mysql"


def test_targets_reject_inline_credentials_and_unbuildable_engines(tmp_path):
    (tmp_path / "config").mkdir()
    for spec, message in [({"id": "t", "engine": "postgresql", "password": "x"}, "environment variable names"),
                          ({"id": "t", "engine": "oracle"}, "cannot be built")]:
        (tmp_path / "config" / "data_targets.json").write_text(json.dumps({"targets": [spec]}), encoding="utf-8")
        with pytest.raises(TargetError, match=message):
            load_target(tmp_path, "t", POLICY)


def test_analyzer_records_data_architecture():
    analysis = BusinessSolutionAnalyzer(ROOT).analyze(project_goal="dw de vendas", business_problem="consolidar dados", requested_universe="Analise e Visualizacao")
    section = analysis["data_architecture"]
    assert section["active"] and section["phase"] == "8a" and {"medallion", "star_schema"} <= set(section["patterns_now"])


@pytest.mark.parametrize("args", [["schedule"], ["morning"], ["plan", "--project", "nao_existe"]])
def test_cli_smoke(args):
    completed = subprocess.run([sys.executable, "scripts/synapse_de.py", *args], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
    if args[0] == "plan":
        assert completed.returncode == 2 and "no model" in completed.stdout
    else:
        assert completed.returncode == 0, completed.stderr[-1500:]
    if args[0] == "schedule":
        assert "/ST 09:00" in completed.stdout
