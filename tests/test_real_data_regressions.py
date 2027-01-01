"""Defects found on 2027-01-01 with real company databases (no value of them here: every row below is invented)."""

from __future__ import annotations

import json

import pytest

from scripts.synapse_lib.connectors import ReadOnlyConnector
from scripts.synapse_lib.crews import data_engineering as crew
from scripts.synapse_lib.data_engineering import propose_model
from scripts.synapse_lib.data_engineering.transforms import TransformFailed, apply
from scripts.synapse_lib.data_quality.profiler import DataQualityProfiler, is_no_date
from tests.test_rehearsal_regressions import ACCESS, HINTS, NOW, POLICY, ROOT, _csv, build


def orders(tmp_path, schools: list[str], dates: list[str] | None = None):
    folder = tmp_path / "fonte"
    folder.mkdir(exist_ok=True)
    _csv(folder / "pedidos.csv", ["pedido_id", "escola", "nro-anexo", "data_pedido", "valor"],
         [[i, school, 1000 + i, (dates or [])[i] if dates else f"2026-11-{i % 28 + 1:02d}", round(5 + i * 1.5, 2)] for i, school in enumerate(schools)])
    source = {"id": "planilhas", "engine": "files", "path": str(folder), "allowed_tables": ["pedidos"]}
    connector = ReadOnlyConnector(source, ACCESS, tmp_path)
    report = DataQualityProfiler(connector, ROOT, now=NOW).profile_source()
    connector.close()
    model = propose_model("loja", source, "dw", report, POLICY, HINTS)
    model["status"] = "confirmed"
    return source, model


def test_zeroed_date_is_empty_and_an_impossible_date_is_still_rejected():
    column = {"name": "data", "type": "timestamp", "transforms": []}
    assert all(is_no_date(v) for v in ("0000-00-00", "00/00/0000", "00/00/0000 00:00", "0000-00-00 00:00:00"))
    assert not any(is_no_date(v) for v in ("2026-00-00", "01/01/0000", "0", None))
    assert apply(column, "0000-00-00") is None
    with pytest.raises(TransformFailed):
        apply(column, "31/02/2026")


def test_rows_with_a_zeroed_date_are_kept(tmp_path):
    dates = ["0000-00-00" if i % 3 == 0 else f"2026-11-{i % 28 + 1:02d}" for i in range(300)]
    source, model = orders(tmp_path, ["100"] * 150 + ["200"] * 150, dates)
    assert next(c for c in model["tables"][0]["columns"] if c["name"] == "data_pedido")["type"] == "timestamp"
    target, result = build(tmp_path, source, model)
    target.close()
    assert result["run"]["tables"]["pedidos"]["quarantine"] == 0 and result["run"]["tables"]["pedidos"]["silver"] == 300


def test_code_with_letters_in_a_few_rows_stays_text_and_is_not_a_measure(tmp_path):
    schools = [f"{100000 + i}-SP" if i % 25 == 0 else str(100000 + i) for i in range(1000)]  # 4% are not numbers
    source, model = orders(tmp_path, schools)
    assert next(c for c in model["tables"][0]["columns"] if c["name"] == "escola")["type"] == "text"
    assert model["star"]["fact"]["measures"] == ["valor"]  # nro-anexo is a code
    target, result = build(tmp_path, source, model)
    target.close()
    assert result["run"]["tables"]["pedidos"]["quarantine"] == 0


def test_a_stopped_load_says_which_rule_and_column(tmp_path):
    source, model = orders(tmp_path, [str(i) for i in range(400)])
    next(c for c in model["tables"][0]["columns"] if c["name"] == "data_pedido")["type"] = "numeric"
    target, result = build(tmp_path, source, model)
    target.close()
    assert "cast_numeric on data_pedido" in result["run"]["stopped_reason"]


def test_the_crew_reports_one_cause_for_a_stopped_load():
    gates = [{"gate": g, "passed": False, "detail": "run not built: quarantine rate 5% above 2% in x (9 rows: parse_date on d)"} for g in ("a", "b", "c")]
    workspace = type("W", (), {"last_validation": lambda self: {"run_id": "r", "passed": False, "gates": gates}})()
    found = crew._build(workspace)
    assert found["summary"][1].endswith("(9 rows: parse_date on d)") and len(found["summary"]) == 2 and len(found["decisions"]) == 1


def test_a_lost_connection_does_not_hide_the_query_error(tmp_path):
    class Lost:
        def cursor(self):
            return self

        def execute(self, *args):
            raise TimeoutError("read timed out")

        def close(self):
            return None

        def rollback(self):
            raise ConnectionError("gone")

    source = {"id": "s", "engine": "sqlite", "path": "x.db", "allowed_tables": ["t"]}
    connector = ReadOnlyConnector(source, ACCESS, tmp_path, connect=lambda *args: Lost())
    connector.engine = type(connector.engine)(**{**connector.engine.__dict__, "session_setup": [], "per_query_setup": []})
    with pytest.raises(TimeoutError):
        connector.run_query("SELECT a FROM t")
    assert connector._connection is None


def test_mysql_waits_for_a_slow_target_while_streaming():
    from scripts.synapse_lib.connectors.engines import ENGINES

    assert any("net_write_timeout" in statement for statement in ENGINES["mysql"].session_setup)


def test_replay_reads_a_source_number_with_three_decimals_as_the_same_number():
    from scripts.synapse_lib.data_engineering.gates import typed_again

    number = {"name": "taxa", "type": "numeric", "transforms": []}
    text = {"name": "taxa", "type": "numeric", "transforms": [{"name": "cast_numeric"}]}
    assert apply(number, typed_again(number, "1.234")) == apply(number, 1.234)
    assert apply(text, typed_again(text, "1.234")) == 1234  # written as text in the source: Brazilian thousands


def test_short_phone_names_are_masked_and_look_alikes_are_not(tmp_path):
    connector = ReadOnlyConnector({"id": "s", "engine": "sqlite", "path": "x.db", "allowed_tables": ["t"]}, ACCESS, tmp_path)
    names = ["TEL_01", "cel_02", "FONE", "tel", "hotel_id", "cancel_em", "tela", "excel_total"]
    assert connector._mask(names, ["1"] * 8) == ["<masked>"] * 4 + ["1"] * 4


def test_few_rows_holding_the_total_are_reported_to_the_owner():
    from scripts.synapse_lib.data_engineering.serving import concentrated

    rule = POLICY["serving_checks"]["concentration"]
    assert concentrated([100.0 + i % 9 for i in range(5000)], rule) is None
    assert concentrated([100.0] * 5000 + [1e9, 1e9], rule) == {"rows": 2, "share": 0.9998}
    assert concentrated([1e9, 1.0], rule) is None  # too few rows to judge


def test_code_column_with_a_single_exception_stays_text():
    from scripts.synapse_lib.data_engineering.design import _table_model

    def kind(name: str, metric: float) -> str:
        table = {"table": "t", "columns": {name: {"kind": "text"}}, "issues": [{"column": name, "code": "numeric_stored_as_text", "metric": metric}]}
        return _table_model(table, 0.02, POLICY["advisor_thresholds"]["code_name_hints"])["columns"][0]["type"]

    assert kind("filial_origem", 0.997) == "text" and kind("filial_origem", 1.0) == "numeric"
    assert kind("valor", 0.997) == "numeric" and kind("valor", 0.97) == "text"


def test_the_crew_waits_longer_than_the_longest_allowed_load():
    budget = json.loads((ROOT / "config/crews_policy.json").read_text(encoding="utf-8-sig"))["budget"]
    assert budget["tool_timeout_seconds"] >= POLICY["limits"]["max_duration_seconds"] + 1200
    assert budget["max_minutes"] * 60 > budget["tool_timeout_seconds"]
