"""Phase 8d: incremental loads (watermark, CDC by query, soft deletes, backfill, reset) and micro-batches."""

import copy
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.connectors.connector import ReadOnlyConnector, load_policy as access_policy  # noqa: E402
from scripts.synapse_lib.connectors.guard import QueryRejected  # noqa: E402
from scripts.synapse_lib.data_engineering import load_policy  # noqa: E402
from scripts.synapse_lib.data_engineering.incremental import (  # noqa: E402
    decode, encode, parse_load, propose_load, reset_watermark, since, validate_load,
)
from scripts.synapse_lib.data_engineering.incremental_evaluation import build_incremental_source, run_incremental_scenario  # noqa: E402
from scripts.synapse_lib.data_engineering.stream import check_stream  # noqa: E402

POLICY = load_policy(ROOT)
HINTS = ["cod", "codigo", "id"]


def _table(**load):
    columns = [
        {"source": "id", "name": "id", "type": "numeric", "sensitive": False, "prune": False, "null_rate": 0.0, "distinct": 10},
        {"source": "atualizado_em", "name": "atualizado_em", "type": "timestamp", "sensitive": False, "prune": False, "null_rate": 0.0},
        {"source": "cpf", "name": "cpf", "type": "text", "sensitive": True, "prune": False, "null_rate": 0.0, "distinct": 10},
    ]
    table = {"name": "vendas", "row_count": 10, "columns": columns}
    if load:
        table["load"] = load
    return table


def test_incremental_scenario_passes_every_check():
    outcome = run_incremental_scenario(ROOT)
    assert len(outcome) == 12 and all(outcome.values()), [name for name, ok in outcome.items() if not ok]


@pytest.mark.parametrize("value", [datetime(2026, 6, 30, 10, 5), date(2026, 6, 30), 42, Decimal("10.5"), "2026-06-30 10:00:00"])
def test_watermark_values_round_trip(value):
    assert decode(encode(value, pending=True)) == (value, True) and decode("") == (None, False)


def test_lookback_keeps_the_source_format():
    assert since("2026-06-30 10:00:00", 1) == "2026-06-29 10:00:00"
    assert since("2026-06-30T10:00:00", 0.5) == "2026-06-29T22:00:00"
    assert since("2026-06-30", 1) == "2026-06-29"
    assert since(datetime(2026, 6, 30), 1) == datetime(2026, 6, 29) and since(500, 1) == 500 and since("abc", 1) == "abc"


def test_proposal_and_chat_decision():
    table = _table()
    proposal = propose_load(table, POLICY, HINTS)
    assert proposal["mode"] == "watermark" and proposal["key"] == ["id"] and proposal["deletes"] == "key_scan"
    no_mark = _table()
    no_mark["columns"][1]["name"] = "criado"
    assert propose_load(no_mark, POLICY, HINTS)["mode"] == "cdc"
    huge = copy.deepcopy(no_mark)
    huge["row_count"] = huge["columns"][0]["distinct"] = 10**8
    assert propose_load(huge, POLICY, HINTS)["watermark"] == "id"  # inserts only: the user confirms the table is append-only
    model = {"tables": [dict(table, load_proposal=proposal)]}
    assert parse_load("vendas=proposal", model)[1]["watermark"] == "atualizado_em"
    assert parse_load("vendas=cdc,key=id", model) == ("vendas", {"mode": "cdc", "key": ["id"]})
    for bad in ("outra=cdc,key=id", "vendas=merge", "vendas=cdc,cor=azul"):
        with pytest.raises(ValueError):
            parse_load(bad, model)


def test_validation_refuses_sensitive_or_missing_keys():
    assert validate_load({"tables": [_table(mode="watermark", key=["id"], watermark="atualizado_em", lookback_days=1, deletes="key_scan")]}) == []
    problems = validate_load({"tables": [_table(mode="cdc", key=["cpf"]), _table(mode="watermark", key=[], watermark="cpf"),
                                         _table(mode="cdc", key=["id"], watermark="atualizado_em")]})
    joined = " | ".join(problems)
    assert "key cpf is sensitive" in joined and "needs a key" in joined and "non-sensitive date or number" in joined and "cdc reads the whole table" in joined


def test_connector_reads_by_watermark_and_key_columns_only(tmp_path):
    build_incremental_source(tmp_path / "loja.db")
    spec = {"id": "loja", "engine": "sqlite", "path": "loja.db", "allowed_tables": ["vendas"], "sensitive_columns": ["nome_cliente"]}
    connector = ReadOnlyConnector(spec, access_policy(ROOT), tmp_path)
    window = [row for _, rows in connector.iter_batches("vendas", 50, 1000, watermark="atualizado_em", since="2026-06-29 00:00:00") for row in rows]
    columns, keys = next(connector.iter_batches("vendas", 1000, 1000, columns=["id"]))
    with pytest.raises(QueryRejected):
        next(connector.iter_batches("vendas", 10, 10, watermark="atualizado_em; DROP TABLE vendas"))
    connector.close()
    assert 0 < len(window) < 600 and columns == ["id"] and len(keys) == 600


class _Env:
    def __init__(self, env):
        self.env = env


def test_watermark_reset_and_stream_rules():
    named = ["Maicon Adone"]
    for target, who, why in ((_Env("dev"), "", "x"), (_Env("dev"), "Ana", ""), (_Env("prod"), "Ana", "x")):
        with pytest.raises(PermissionError):
            reset_watermark(target, "vendas", who, named, why)
    model = {"tables": [_table(mode="cdc", key=["id"])], "status": "draft"}
    check_stream(POLICY, model, "dev", 300, None)
    for env, interval, mdl, who, error in (("prod", 300, model, "Maicon Adone", PermissionError), ("dev", 30, model, None, ValueError),
                                           ("dev", 300, {"tables": [_table()]}, None, ValueError), ("staging", 300, model, "Ana", PermissionError),
                                           ("staging", 300, dict(model, status="confirmed"), "", PermissionError)):
        with pytest.raises(error):
            check_stream(POLICY, mdl, env, interval, who)
    check_stream(POLICY, dict(model, status="confirmed"), "staging", 300, "Ana")
