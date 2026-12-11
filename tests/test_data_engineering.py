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
    assert len(outcome) == 14 and all(outcome.values()), [name for name, ok in outcome.items() if not ok]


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
    assert isinstance(advice["platform"]["evidence"], str) and advice["platform"]["alternatives"][0]["build_available"]
    assert "snowflake_schema" in candidates and next(c for c in advice["candidates"] if c["pattern"] == "data_vault_2")["available_now"]


def test_targets_reject_inline_credentials_and_unbuildable_engines(tmp_path):
    (tmp_path / "config").mkdir()
    for spec, message in [({"id": "t", "engine": "postgresql", "password": "x"}, "environment variable names"),
                          ({"id": "t", "engine": "oracle"}, "cannot be built"), ({"id": "t", "engine": "duckdb_parquet_delta"}, "cannot be built")]:
        (tmp_path / "config" / "data_targets.json").write_text(json.dumps({"targets": [spec]}), encoding="utf-8")
        with pytest.raises(TargetError, match=message):
            load_target(tmp_path, "t", POLICY)


def test_analyzer_records_data_architecture():
    analysis = BusinessSolutionAnalyzer(ROOT).analyze(project_goal="dw de vendas", business_problem="consolidar dados", requested_universe="Analise e Visualizacao")
    section = analysis["data_architecture"]
    assert section["active"] and section["phase"] == "8d" \
        and {"medallion", "star_schema", "snowflake_schema", "data_marts", "data_vault_2", "data_lake", "delta_lake", "lakehouse",
             "incremental_watermark", "cdc_by_query", "streaming_micro_batch"} <= set(section["patterns_now"]) \
        and "doctor" in section["before_building"] and "incremental_load_per_table" in section["pending_user_decisions"]


@pytest.mark.parametrize("args", [["schedule"], ["morning"], ["plan", "--project", "nao_existe"]])
def test_cli_smoke(args):
    completed = subprocess.run([sys.executable, "scripts/synapse_de.py", *args], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
    if args[0] == "plan":
        assert completed.returncode == 2 and "no model" in completed.stdout
    else:
        assert completed.returncode == 0, completed.stderr[-1500:]
    if args[0] == "schedule":
        assert "/ST 09:00" in completed.stdout


def _star_model():
    columns = [{"source": n, "name": n, "type": t, "transforms": [], "sensitive": False, "prune": False, "sample_distinct": d}
               for n, t, d in [("id", "numeric", 900), ("cidade", "text", 8), ("regiao", "text", 4), ("produto", "text", 5), ("fornecedor", "text", 3),
                               ("valor", "numeric", 800), ("data", "timestamp", 20)]]
    dims = [{"name": f"dim_{c}", "column": c, "attributes": [], "parents": [], "scd": 1, "reason": "test"} for c in ("cidade", "regiao", "produto")]
    return {"project": "loja", "source": "erp", "target": "dw", "status": "confirmed", "confirmed_by": "x",
            "tables": [{"name": "vendas", "source_table": "vendas", "columns": columns}],
            "star": {"fact": {"name": "fact_vendas", "from": "vendas", "measures": ["valor"], "date": "data"}, "dimensions": dims},
            "marts": [], "vault": {"enabled": False, "hubs": [], "links": [], "satellites": []}}


@pytest.mark.parametrize("engine", ["postgresql", "sqlserver", "mysql", "lakehouse", "sqlite"])
def test_plan_for_every_build_engine_is_guarded(engine):
    from scripts.synapse_lib.data_engineering import plan
    from scripts.synapse_lib.data_engineering.modeling import propose_vault, refine

    model = _star_model()
    model["vault"] = propose_vault(model["tables"], ["id"], True, "test")
    refine(model, snowflake=["dim_cidade:dim_regiao"], attributes=["dim_produto:fornecedor"], scd2=["dim_produto"], marts=["comercial=valor:dim_cidade,dim_regiao"])
    result = plan(POLICY, model, engine, "staging", 900)
    assert result["guard_ok"] and result["model_problems"] == [], [s for s in result["statements"] if s["guard"] != "ok"]
    sql = " ".join(item["sql"] for item in result["statements"])
    assert "CREATE VIEW" in sql and "hub_id" in sql and set(result["layers"]) >= {"vault", "mart"}
    expected = {"sqlserver": ("NVARCHAR(MAX)", "CONVERT(CHAR(8)"), "mysql": ("DIV", "DATE_FORMAT("), "postgresql": ("to_char(", "IF NOT EXISTS"),
                "sqlite": ("strftime(", "IF NOT EXISTS"), "lakehouse": ("k // 100", "AS VARCHAR")}[engine]
    assert all(token in sql for token in expected)
    if engine == "sqlserver":
        assert "IF NOT EXISTS" not in sql and "LIMIT" not in sql


def test_dialect_specifics():
    from scripts.synapse_lib.data_engineering.dialects import MySqlDialect, SqlServerDialect

    assert SqlServerDialect().top(5) == "TOP 5 " and SqlServerDialect().limit(5) == "" and PostgresDialect().limit(5) == " LIMIT 5"
    assert SqlServerDialect().schema_of_create('CREATE SCHEMA "p_dev_gold"') == "p_dev_gold"
    assert SqlServerDialect().schema_exists_query("x") == ("SELECT 1 FROM sys.schemas WHERE name = ?", ["x"])
    assert MySqlDialect().idiv("k", "100") == "k DIV 100" and MySqlDialect().text('"a"') == 'CAST("a" AS CHAR)'


def test_guard_allows_drop_view_of_own_views_in_any_environment():
    guard = DdlGuard(POLICY, PostgresDialect(), {"p_prod_mart", "p_prod_gold", "p_meta"}, "prod", {"p_prod_mart.v"})
    assert guard.check('DROP VIEW IF EXISTS "p_prod_mart"."v"')
    assert guard.check('CREATE VIEW "p_prod_mart"."v" AS SELECT "a" FROM "p_prod_gold"."fact"')
    for sql in ['DROP VIEW IF EXISTS "p_prod_mart"."other"', 'DROP TABLE IF EXISTS "p_prod_gold"."fact"', 'CREATE VIEW "erp"."v" AS SELECT 1 FROM "p_prod_gold"."f"']:
        with pytest.raises(GuardRejected):
            guard.check(sql)


def test_vault_hash_keys_are_normalized_sha256_with_null_key():
    from decimal import Decimal

    from scripts.synapse_lib.data_engineering.vault import NULL_KEY, hash_key, hashdiff

    assert hash_key([" abc "]) == hash_key(["ABC"]) and len(hash_key(["x"])) == 64
    assert hash_key([Decimal("10.0")]) == hash_key([10]) == hash_key(["10"])
    assert hash_key([None]) == NULL_KEY and hash_key(["", None]) == NULL_KEY
    assert hashdiff(["a", None]) != hashdiff([None, "a"])


def test_marts_are_proposed_by_business_area():
    from scripts.synapse_lib.data_engineering.modeling import propose_marts

    star = {"fact": {"measures": ["vl_entrada", "score"]},
            "dimensions": [{"name": f"dim_{c}", "column": c} for c in ("segmento_cliente", "categoria_plano_comercial", "regra", "statusatual")]}
    marts = {m["name"]: m for m in propose_marts(star, POLICY)}
    assert set(marts) == {"comercial", "operacao"} and marts["comercial"]["measures"] == ["vl_entrada", "score"]
    assert marts["operacao"]["dimensions"] == ["dim_regra", "dim_statusatual"] and all(m["reason"] for m in marts.values())


@pytest.mark.parametrize("change, message", [
    ({"scd2": ["dim_produto"]}, "needs at least one attribute"),
    ({"snowflake": ["dim_cidade:dim_regiao", "dim_regiao:dim_cidade"]}, "cycle"),
    ({"marts": ["Comercial=valor:dim_cidade"]}, "lowercase"),
    ({"marts": ["comercial=lucro:dim_cidade"]}, "unknown measures"),
    ({"attributes": ["dim_produto:nao_existe"]}, "not a silver column"),
    ({"snowflake": ["dim_cidade:dim_x"]}, "unknown dimension"),
    ({"vault": "on"}, "enabled without hubs"),
])
def test_refine_rejects_invalid_decisions(change, message):
    from scripts.synapse_lib.data_engineering.modeling import refine

    with pytest.raises(ValueError, match=message):
        refine(_star_model(), **change)


def test_refine_returns_model_to_draft_and_changes_its_hash():
    from scripts.synapse_lib.data_engineering.design import model_hash
    from scripts.synapse_lib.data_engineering.modeling import refine

    model = _star_model()
    before = model_hash(model)
    refine(model, snowflake=["dim_cidade:dim_regiao"])
    assert model["status"] == "draft" and model["confirmed_by"] is None and model_hash(model) != before
