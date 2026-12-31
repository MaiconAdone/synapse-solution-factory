"""Phase 8c: lakehouse on Delta + DuckDB, files sources, path guard, doctor and install references."""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.data_engineering import load_policy  # noqa: E402
from scripts.synapse_lib.data_engineering.doctor import check_engine, doctor  # noqa: E402
from scripts.synapse_lib.data_engineering.guard import GuardRejected  # noqa: E402
from scripts.synapse_lib.data_engineering.lake import LakePathGuard  # noqa: E402
from scripts.synapse_lib.data_engineering.lake_evaluation import dependencies_ready, run_lake_scenario, skipped_result  # noqa: E402
from scripts.synapse_lib.data_engineering.target import TargetError, load_target  # noqa: E402
from scripts.synapse_lib.data_engineering.transforms import apply  # noqa: E402

POLICY = load_policy(ROOT)
needs_lake = pytest.mark.skipif(not dependencies_ready(), reason="pip install -r requirements-lake.txt")


@needs_lake
def test_lakehouse_end_to_end_scenario_passes_every_check():
    outcome = run_lake_scenario(ROOT)
    assert len(outcome) == 12 and all(outcome.values()), [name for name, ok in outcome.items() if not ok]


def test_lake_folder_must_be_outside_the_repository(tmp_path):
    (tmp_path / "config").mkdir()
    for spec, message in [({"id": "t", "engine": "lakehouse", "path": "lake"}, "outside the repository"),
                          ({"id": "t", "engine": "lakehouse"}, "needs 'path'")]:
        (tmp_path / "config" / "data_targets.json").write_text(json.dumps({"targets": [spec]}), encoding="utf-8")
        with pytest.raises(TargetError, match=message):
            load_target(tmp_path, "t", POLICY)
    outside = tmp_path.parent / "lake_fora"
    (tmp_path / "config" / "data_targets.json").write_text(json.dumps({"targets": [{"id": "t", "engine": "lakehouse", "path": str(outside)}]}), encoding="utf-8")
    assert load_target(tmp_path, "t", POLICY)["engine"] == "lakehouse"


def test_path_guard_confines_writes_and_removals(tmp_path):
    dev = LakePathGuard(tmp_path, "loja", "dev", POLICY["layers"])
    assert dev.check(tmp_path / "loja" / "dev" / "gold" / "fact", "write")
    assert dev.check(tmp_path / "loja" / "meta" / "de_runs", "write")
    assert dev.check(tmp_path / "loja" / "dev" / "gold" / "fact", "remove", owned=True)
    for path, action, owned, guard in [
        (tmp_path / "loja" / "dev" / "rascunho" / "x", "write", True, dev),
        (tmp_path / "loja" / "dev" / ".." / ".." / "fora", "write", True, dev),
        (tmp_path / "loja" / "dev" / "gold" / "fact", "remove", False, dev),
        (tmp_path / "loja" / "prod" / "gold" / "fact", "remove", True, LakePathGuard(tmp_path, "loja", "prod", POLICY["layers"])),
    ]:
        with pytest.raises(GuardRejected):
            guard.check(path, action, owned)


def test_vacuum_policy_and_install_references_are_complete():
    lake = POLICY["lakehouse"]
    assert lake["vacuum"]["min_retention_days"] >= 30 and "approver" in lake["vacuum"]["rule"]
    assert set(POLICY["build_engines"]) <= set(POLICY["install"])
    requirements = (ROOT / "requirements-lake.txt").read_text(encoding="utf-8")
    assert all(f"{module}==" in requirements for module in POLICY["install"]["lakehouse"]["modules"])
    assert POLICY["install"]["sqlserver"]["system"] and "ODBC Driver 18" in POLICY["install"]["sqlserver"]["system"][0]


def test_doctor_reports_modules_and_credential_names_only():
    result = doctor(POLICY, {"id": "dw", "engine": "postgresql", "user_env": "X_USER_DE_TESTE", "password_env": "X_PASS_DE_TESTE"},
                    {"X_USER_DE_TESTE": "alguem"})
    assert result["target"]["credential_variables"] == {"X_USER_DE_TESTE": "set", "X_PASS_DE_TESTE": "missing"} and not result["ok"]
    assert "alguem" not in json.dumps(result)
    assert check_engine(POLICY, "sqlite")["ok"] and not check_engine(POLICY, "nao_existe")["ok"]
    assert check_engine(POLICY, "lakehouse")["pip"] == "pip install -r requirements-lake.txt"


def test_eval_skips_only_when_the_lake_is_not_in_use(tmp_path):
    assert skipped_result(tmp_path)["skipped"]
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "data_targets.json").write_text(json.dumps({"targets": [{"id": "l", "engine": "lakehouse", "path": "x"}]}), encoding="utf-8")
    assert not skipped_result(tmp_path)["skipped"] and "requirements-lake.txt" in skipped_result(tmp_path)["reason"]


def test_dates_become_naive_utc_whatever_the_source_type():
    from datetime import date

    column = {"name": "d", "type": "timestamp", "transforms": []}
    assert apply(column, date(2026, 6, 25)) == apply(column, "2026-06-25") == apply(column, datetime(2026, 6, 25, tzinfo=timezone.utc))
    assert apply(column, "2026-06-25").tzinfo is None


@needs_lake
def test_files_source_reads_csv_excel_sheets_and_json_without_writing(tmp_path):
    import pandas

    from scripts.synapse_lib.connectors.connector import ReadOnlyConnector, load_policy as access_policy

    folder = tmp_path / "src"
    folder.mkdir()
    pandas.DataFrame({"id": [1, 2], "cidade": ["Recife", "Manaus"]}).to_csv(folder / "Vendas 2026.csv", index=False)
    with pandas.ExcelWriter(folder / "cadastro.xlsx") as writer:
        pandas.DataFrame({"a": [1]}).to_excel(writer, sheet_name="Clientes", index=False)
        pandas.DataFrame({"b": [2, 3]}).to_excel(writer, sheet_name="Produtos", index=False)
    (folder / "eventos.json").write_text(json.dumps([{"k": 1}]), encoding="utf-8")
    before = {p.name: p.stat().st_mtime for p in folder.iterdir()}
    spec = {"id": "f", "engine": "files", "path": str(folder), "allowed_tables": ["vendas_2026", "cadastro_clientes", "cadastro_produtos", "eventos"]}
    connector = ReadOnlyConnector(spec, access_policy(ROOT), tmp_path)
    rows = {table: sum(len(batch) for _, batch in connector.iter_batches(table, 10, 100)) for table in spec["allowed_tables"]}
    connector.close()
    assert rows == {"vendas_2026": 2, "cadastro_clientes": 1, "cadastro_produtos": 2, "eventos": 1}
    assert {p.name: p.stat().st_mtime for p in folder.iterdir()} == before


def test_numeric_codes_reach_the_dimension_without_storage_padding():
    duckdb = pytest.importorskip("duckdb")
    from scripts.synapse_lib.data_engineering.dialects import DIALECTS, column_text

    model = {"tables": [{"name": "vendas", "columns": [{"name": "comprador", "type": "numeric"}, {"name": "canal", "type": "text"}]}]}
    sql = column_text(DIALECTS["lakehouse"](), model, "vendas", "comprador")
    rows = duckdb.connect().execute(
        f'SELECT {sql} FROM (VALUES (1), (10), (0), (-20), (1.5), (100.25)) t(x), LATERAL (SELECT CAST(x AS DECIMAL(38,10)) AS "comprador") q').fetchall()
    assert [r[0] for r in rows] == ["1", "10", "0", "-20", "1.5", "100.25"]
    for engine in ("sqlserver", "mysql"):
        assert "CAST" in column_text(DIALECTS[engine](), model, "vendas", "canal") and "TRIM" not in column_text(DIALECTS[engine](), model, "vendas", "canal")
        assert "TRIM" in column_text(DIALECTS[engine](), model, "vendas", "comprador", "s.")
