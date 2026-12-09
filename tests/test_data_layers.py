"""Versioned data layers raw -> clean -> curated: store, cleaning, curation, lineage, CLI and wiring."""

import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.synapse_lib.cicd import CicdPipeline
from scripts.synapse_lib.connectors import ReadOnlyConnector, load_policy as load_access_policy
from scripts.synapse_lib.data_layers import DataLayerError, DatasetStore, clean, clean_rows, curate, extract, snake_case
from scripts.synapse_lib.eval_service import EvalService
from scripts.synapse_lib.harness_service import HarnessAuditor

ROOT = Path(__file__).resolve().parents[1]


def project(tmp_path):
    root = tmp_path / "proj"
    (root / "config").mkdir(parents=True)
    (root / "data").mkdir()
    for name in ("data_layers_policy.json", "data_treatment_policy.json"):
        shutil.copy(ROOT / "config" / name, root / "config" / name)
    connection = sqlite3.connect(root / "data/erp.db")
    connection.execute('CREATE TABLE vendas ("Valor" TEXT, "Data" TEXT, canal TEXT, cpf TEXT)')
    connection.executemany("INSERT INTO vendas VALUES (?, ?, ?, ?)", [(f"{10 + i}", f"2026-05-{(i % 28) + 1:02d}", ["sul", "Sul"][i % 2], "123.456.789-09") for i in range(40)])
    connection.commit()
    connection.close()
    source = {"id": "erp", "engine": "sqlite", "path": "data/erp.db", "allowed_tables": ["vendas"]}
    return root, ReadOnlyConnector(source, load_access_policy(ROOT), root)


def test_store_is_content_addressed_and_verifiable(tmp_path):
    store = DatasetStore(tmp_path, json.loads((ROOT / "config/data_layers_policy.json").read_text(encoding="utf-8")))
    first = store.write_rows("raw", "vendas", ["a"], [[1], [2]])
    again = store.write_rows("raw", "vendas", ["a"], [[1], [2]])
    other = store.write_rows("raw", "vendas", ["a"], [[1], [3]])
    assert first["version"] == again["version"] != other["version"] and store.current_version("raw", "vendas") == other["version"]
    assert store.verify("raw", "vendas", first["version"])
    store.data_path("raw", "vendas", first["version"]).write_text("a\n9\n", encoding="utf-8")
    assert not store.verify("raw", "vendas", first["version"])  # tampering is detected
    with pytest.raises(DataLayerError):
        store.write_rows("raw", "Nome Invalido", ["a"], [])
    with pytest.raises(DataLayerError):
        store.manifest("clean", "vendas")


def test_extract_clean_curate_and_lineage(tmp_path):
    root, connector = project(tmp_path)
    store = DatasetStore(root)
    raw = extract(connector, store, "vendas", table="vendas")
    connector.close()
    assert raw["source"] == {"source_id": "erp", "engine": "sqlite", "table": "vendas", "masked_columns": ["cpf"], "truncated": False, "max_rows": 200000}
    cleaned = clean(store, "vendas")
    header, rows, _ = store.read("clean", "vendas")
    assert header == ["valor", "data", "canal", "cpf"] and {row[2] for row in rows} == {"sul"} and rows[0][3] == "<masked>"
    curated = curate(store, "vendas")
    assert curated["parents"][0]["version"] == cleaned["version"] and "treatment_report.md" in curated["attachments"]
    assert (store.data_path("curated", "vendas").parent / "treatment_report.md").exists()
    chain = store.lineage("vendas")
    assert [item["layer"] for item in chain] == ["curated", "clean", "raw"] and all(item["verified"] for item in chain)
    assert chain[-1]["source"]["table"] == "vendas"
    with pytest.raises(DataLayerError):
        extract(connector, store, "x", table="vendas", query_name="q")


def test_clean_never_imputes_or_touches_masked_columns():
    header, rows, actions = clean_rows(["Nota", "cpf"], [["10", "<masked>"], [None, "<masked>"], ["30", "<masked>"]])
    assert rows == [[10, "<masked>"], [None, "<masked>"], [30, "<masked>"]]  # the null stays null
    assert {action["step"] for action in actions} == {"standardize_column_names", "cast_numeric_text"}
    assert snake_case("Data de Emissão") == "data_de_emissao" and snake_case("ValorTotal") == "valor_total"


def test_eval_gate_and_cli(tmp_path):
    result = EvalService(root=ROOT).run_data_layers_eval()
    assert result["passed"], result["results"]
    root, connector = project(tmp_path)
    connector.close()
    (root / "config/data_sources.json").write_text(json.dumps({"sources": [connector.source]}), encoding="utf-8")

    def cli(*args):
        code = (
            f"import sys; sys.argv = ['synapse_data.py', *{list(args)!r}];"
            f"import scripts.synapse_data as cli; cli.ROOT = __import__('pathlib').Path(r'{root}');"
            "raise SystemExit(cli.main())"
        )
        completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
        return completed.returncode, completed.stdout

    assert cli("extract", "--source", "erp", "--table", "vendas", "--dataset", "vendas")[0] == 0
    assert cli("clean", "--dataset", "vendas")[0] == 0
    code, out = cli("verify", "--dataset", "vendas", "--layer", "clean")
    assert code == 0 and json.loads(out)["verified"] is True
    code, out = cli("datasets")
    assert {(item["layer"], item["dataset"]) for item in json.loads(out)} == {("raw", "vendas"), ("clean", "vendas")}
    assert cli("curate", "--dataset", "nao_existe")[0] == 2


def test_wiring_harness_cicd_drift_and_adr():
    for universe in ("ml", "ia", "chatbolt", "hybrid"):
        audit = HarnessAuditor(root=ROOT).audit(universe)
        assert "data_layers" in {c["id"] for c in audit["components"]} and audit["harness_ready"]
    pipeline = CicdPipeline(ROOT)
    assert "datasets/curated" in pipeline.policy["build"]["include"]
    assert all(modes[:2] == ["data_quality", "data_layers"] for modes in pipeline.policy["evals_by_universe"].values())
    from scripts.synapse_lib.business_solution_analyzer import BusinessSolutionAnalyzer

    analysis = BusinessSolutionAnalyzer(root=ROOT).analyze(project_goal="x", business_problem="y", requested_universe="ML")
    assert any("curate --dataset" in command for command in analysis["data_access"]["layer_commands"])


def test_drift_accepts_a_curated_dataset_reference(tmp_path):
    root, connector = project(tmp_path)
    store = DatasetStore(root)
    extract(connector, store, "vendas", table="vendas")
    connector.close()
    clean(store, "vendas")
    curate(store, "vendas")
    current = store.data_path("curated", "vendas")
    (root / "data/producao.csv").write_text(current.read_text(encoding="utf-8"), encoding="utf-8")
    for name in ("cicd_policy.json", "agent_improvement_loop.json"):
        shutil.copy(ROOT / "config" / name, root / "config" / name)
    code = (
        "import sys; sys.argv = ['synapse_ci.py', 'drift', '--reference', 'dataset:vendas', '--current', 'data/producao.csv'];"
        f"import scripts.synapse_ci as cli; cli.ROOT = __import__('pathlib').Path(r'{root}');"
        "raise SystemExit(cli.main())"
    )
    completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    report = json.loads(completed.stdout)
    assert report["status"] == "stable" and report["reference"].startswith("datasets/curated/vendas/")
