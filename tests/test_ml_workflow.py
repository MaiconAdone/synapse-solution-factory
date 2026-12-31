"""Predictive ML workflow (config/ml_policy.json, scripts/synapse_ml.py)."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from scripts.synapse_lib.data_layers.store import DatasetStore
from scripts.synapse_lib.ml_workflow import MlError, MlProject

ROOT = Path(__file__).resolve().parents[1]
HEADER = ["cliente_id", "regiao", "sexo", "meses_contrato", "tickets", "valor_mensal", "churn"]


def churn_rows(size: int = 400, seed: int = 3, leak: bool = False) -> tuple[list[str], list[list]]:
    rng = random.Random(seed)
    rows = []
    for i in range(size):
        meses, tickets, valor = rng.randint(1, 60), rng.randint(0, 10), round(rng.uniform(50, 500), 2)
        churn = -0.05 * meses + 0.4 * tickets - 0.002 * valor + rng.gauss(0, 0.8) > 0
        row = [i, rng.choice(["norte", "sul", "leste"]), rng.choice(["F", "M"]), meses, tickets, valor, "sim" if churn else "nao"]
        rows.append(row + ([1 if churn else 0] if leak else []))
    return HEADER + (["cancelou_flag"] if leak else []), rows


def project(tmp_path: Path, header: list[str] | None = None, rows: list[list] | None = None, dataset: str = "clientes") -> Path:
    work = tmp_path / "proj"
    shutil.copytree(ROOT / "config", work / "config", ignore=shutil.ignore_patterns("data_sources.json", "data_targets.json", "data_models"))
    if header is None:
        header, rows = churn_rows()
    DatasetStore(work).write_rows("curated", dataset, header, rows or [])
    return work


def test_classification_flow_trains_against_a_baseline_and_needs_the_owner(tmp_path):
    work = project(tmp_path)
    ml = MlProject(work)
    draft = ml.init("clientes", "churn")
    assert draft["problem_type"] == "classification" and draft["features"] == ["meses_contrato", "tickets", "valor_mensal"]
    assert set(draft["excluded"]) == {"cliente_id", "sexo"} and draft["segment_column"] == "regiao"  # id and sensitive stay out
    with pytest.raises(MlError, match="already exists"):
        ml.init("clientes", "churn")

    with pytest.raises(MlError, match="run train first"):
        ml.confirm("Dona Joana")
    record = ml.train()
    assert record["passed"], record["reasons"]
    assert record["chosen"]["metrics"]["f1"] > record["baseline"]["metrics"]["f1"]
    assert record["split"]["train"] + record["split"]["test"] == 400
    checks = record["ml_qa"]["checks"]
    assert checks["split_leakage_rate"] == 0 and checks["reproducible"] is True and "demographic_parity_gap" in checks
    assert "nao" not in json.dumps(record["ml_qa"])  # no rows or labels in the evidence

    with pytest.raises(MlError, match="approver"):
        ml.confirm(" ")
    with pytest.raises(MlError, match="approval"):
        ml.card()
    approval = ml.confirm("Dona Joana")
    registry = json.loads((work / "artifacts" / "models" / "registry.json").read_text(encoding="utf-8"))
    entry = next(m for m in registry["models"] if m["id"] == approval["model_id"])
    assert entry["approved_by"] == "Dona Joana" and entry["metrics_scope"] == "holdout"
    card = ml.card().read_text(encoding="utf-8")
    assert "baseline (majority_class)" in card and approval["model_id"] in card
    reference = ml.monitor()
    lines = (work / reference["reference"]).read_text(encoding="utf-8").splitlines()
    assert len(lines) == record["split"]["train"] and set(json.loads(lines[0])) == {"meses_contrato", "tickets", "valor_mensal"}

    # editing the spec returns the model to draft
    spec = json.loads(ml.spec_path.read_text(encoding="utf-8"))
    spec["owner"] = "Dona Joana"
    ml.spec_path.write_text(json.dumps(spec), encoding="utf-8")
    assert ml.evaluation() is None and ml.approval() is None


def test_planted_target_leakage_fails_the_gate(tmp_path):
    header, rows = churn_rows(leak=True)
    ml = MlProject(project(tmp_path, header, rows))
    ml.init("clientes", "churn")
    record = ml.train()
    assert not record["passed"] and "cancelou_flag" in record["ml_qa"]["checks"]["target_leakage_features"]
    with pytest.raises(MlError, match="must pass"):
        ml.confirm("Dona Joana")


def test_regression_without_signal_does_not_beat_the_baseline(tmp_path):
    rng = random.Random(5)
    rows = [[i, rng.uniform(0, 1), rng.uniform(0, 1), rng.gauss(100, 10)] for i in range(300)]
    ml = MlProject(project(tmp_path, ["pedido_id", "a", "b", "valor"], rows, dataset="pedidos"))
    assert ml.init("pedidos", "valor")["problem_type"] == "regression"
    record = ml.train()
    assert not record["passed"] and "over the baseline" in record["reasons"][0]


def test_monthly_series_is_tested_on_several_moments(tmp_path):
    rows = [[f"{2020 + i // 12}-{(i % 12) + 1:02d}", 100 + i * 2 + (i % 4)] for i in range(72)]
    ml = MlProject(project(tmp_path, ["mes", "receita"], rows, dataset="receita_mensal"))
    assert ml.init("receita_mensal", "receita")["frequency"] == "month"
    assert ml.train()["split"]["method"] == "rolling_origin"


def test_daily_series_without_features_becomes_forecasting(tmp_path):
    rows = [[(date(2026, 1, 1) + timedelta(days=i)).isoformat(), 100 + i * 2 + (i % 4)] for i in range(72)]
    ml = MlProject(project(tmp_path, ["dia", "receita"], rows, dataset="receita_diaria"))
    draft = ml.init("receita_diaria", "receita")
    assert draft["problem_type"] == "forecasting"
    record = ml.train()
    assert record["split"]["method"] == "time" and record["primary_metric"] == "mae"
    assert {c["algorithm"] for c in record["candidates"]} == {"moving_average_forecast", "seasonal_naive_forecast"}


def test_init_rejects_unknown_column_and_multiclass_text_target(tmp_path):
    rows = [[i, ["a", "b", "c"][i % 3], i * 1.5] for i in range(60)]
    ml = MlProject(project(tmp_path, ["id", "classe", "x"], rows, dataset="t"))
    with pytest.raises(MlError, match="not in t"):
        ml.init("t", "nope")
    with pytest.raises(MlError, match="exactly two"):
        ml.init("t", "classe")


@pytest.mark.parametrize(("args", "code"), [(["init"], 2), (["status"], 0), (["train"], 2), (["confirm"], 2)])
def test_cli(tmp_path, args, code):
    work = project(tmp_path)
    shutil.copytree(ROOT / "scripts", work / "scripts", ignore=shutil.ignore_patterns("__pycache__", "crews"))
    result = subprocess.run([sys.executable, "scripts/synapse_ml.py", *args], cwd=work, capture_output=True, text=True, check=False)
    assert result.returncode == code, result.stdout + result.stderr
