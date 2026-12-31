"""The first KPIs come from the real curated columns, not from the generic example."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.analytics import AnalyticsError, AnalyticsProject, load_policy  # noqa: E402
from scripts.synapse_lib.analytics.drafts import is_example, propose, write_draft  # noqa: E402
from scripts.synapse_lib.crews import analytics as crew  # noqa: E402
from scripts.synapse_lib.data_layers.store import DatasetStore  # noqa: E402

POLICY = load_policy(ROOT)
SALES = [[i, f"{2024 + i // 12 % 3}-{i % 12 + 1:02d}-10", i % 40, ["norte", "sul", "leste"][i % 3], i % 5 + 1, 10.0 * (i % 7 + 1), 4.5 + i % 3, "False"]
         for i in range(1, 241)]
SALES_HEADER = ["venda_id", "data_venda", "cliente_id", "regiao", "quantidade", "valor", "preco_unitario", "valor_is_outlier_iqr"]
CUSTOMERS = [[i, ["mercado", "farmacia"][i % 2], "sim" if i % 5 == 0 else "nao", i % 4, "<masked>"] for i in range(1, 41)]


def _project(tmp_path: Path, example: bool = True) -> Path:
    shutil.copytree(ROOT / "templates" / "analytics", tmp_path / "templates" / "analytics")
    (tmp_path / "config").mkdir()
    for name in ("analytics_policy.json", "data_layers_policy.json", "universes.json"):
        shutil.copyfile(ROOT / "config" / name, tmp_path / "config" / name)
    if example:  # what the factory leaves in a new project
        (tmp_path / "analytics").mkdir()
        for name in ("kpis", "dashboard"):
            shutil.copyfile(ROOT / "templates" / "analytics" / f"{name}.example.json", tmp_path / "analytics" / f"{name}.json")
    return tmp_path


def _with_data(work: Path) -> Path:
    store = DatasetStore(work)
    store.write_rows("curated", "vendas", SALES_HEADER, SALES)
    store.write_rows("curated", "clientes", ["cliente_id", "ramo", "cancelou", "reclamacoes", "contato"], CUSTOMERS)
    return work


def _docs(work: Path) -> tuple[dict, dict]:
    return tuple(json.loads((work / "analytics" / f"{n}.json").read_text(encoding="utf-8")) for n in ("kpis", "dashboard"))


def test_init_replaces_the_untouched_example_by_kpis_that_pass_validation(tmp_path):
    work = _with_data(_project(tmp_path))
    result = write_draft(work, POLICY)
    assert result["datasets"] == ["vendas", "clientes"] and len(result["written"]) == 2
    kpis, dashboard = _docs(work)
    by_id = {k["id"]: k for k in kpis["kpis"]}
    assert by_id["vendas_valor_total"]["measure"] == {"agg": "sum", "column": "valor"} and by_id["vendas_valor_total"]["format"] == "currency_brl"
    assert by_id["clientes_reclamacoes_media"]["measure"]["agg"] == "avg"  # no hint that it adds up: average, and says so
    assert all(k["target"] is None and k["why"] for k in kpis["kpis"])
    assert not any("is_outlier" in json.dumps(k) or "contato" in json.dumps(k) for k in [*kpis["kpis"], *dashboard["charts"]])
    assert dashboard["kpis"][:2] == ["vendas_valor_total", "clientes_cancelou_sim"] and len(dashboard["kpis"]) <= 6

    run = AnalyticsProject(work, POLICY).run()
    values = {k["id"]: k["value"] for k in run["all_kpis"]}
    assert run["passed"], run["design_issues"]
    assert values["vendas_valor_total"] == sum(r[5] for r in SALES) and values["clientes_cancelou_sim"] == 8
    line = next(c for c in run["charts"] if c["spec"]["type"] == "line")
    assert [label for label, _ in line["series"]] == [f"2026-{m:02d}" for m in range(1, 13)]  # 36 months in the data, the last 12 on screen
    assert line["series"][-1][1] == sum(r[5] for r in SALES if r[1][:7] == line["series"][-1][0])


def test_edited_files_and_ml_drafts_survive_init(tmp_path):
    work = _with_data(_project(tmp_path))
    path = work / "analytics" / "kpis.json"
    kpis, _ = _docs(work)
    segment = {"id": "seg", "title": "Segmentos", "dataset": "clientes", "measure": {"agg": "count"}, "source": "ml_segments"}
    kpis["kpis"].append(segment)  # an ML export added its KPI to the example before the first init
    path.write_text(json.dumps(kpis), encoding="utf-8")
    assert write_draft(work, POLICY)["written"] and _docs(work)[0]["kpis"][-1] == segment

    kpis, _ = _docs(work)
    kpis["kpis"][0]["title"] = "Faturamento bruto"
    path.write_text(json.dumps(kpis), encoding="utf-8")
    before = path.read_bytes()
    assert write_draft(work, POLICY)["written"] == [] and path.read_bytes() == before


def test_only_the_missing_file_is_written(tmp_path):
    work = _with_data(_project(tmp_path, example=False))
    write_draft(work, POLICY)
    (work / "analytics" / "dashboard.json").unlink()
    kpis = (work / "analytics" / "kpis.json").read_bytes()
    assert write_draft(work, POLICY)["written"] == ["analytics/dashboard.json"]
    assert (work / "analytics" / "kpis.json").read_bytes() == kpis and AnalyticsProject(work, POLICY).run()["passed"]


def test_same_records_and_empty_datasets_are_left_out_with_a_reason(tmp_path):
    work = _with_data(_project(tmp_path))
    store = DatasetStore(work)
    store.write_rows("curated", "vendas_detalhe", [*SALES_HEADER, "ramo"], [[*r, ["mercado", "farmacia"][r[0] % 2]] for r in SALES])
    store.write_rows("curated", "vazio", ["id", "valor"], [])
    store.write_rows("curated", "visitas", ["id", "visitou", "ano", "canal"], [[i, i % 2, 2025 + i % 2, f"canal {i % 20}"] for i in range(60)])
    result = propose(work, POLICY)
    assert result["datasets"][0] == "vendas_detalhe" and "vendas_detalhe" in result["skipped"]["vendas"] and result["skipped"]["vazio"] == "sem linhas"
    rate = next(k for k in result["kpis"] if k["id"] == "visitas_visitou_taxa")
    assert rate["format"] == "percent" and not any("ano" in k["id"].split("_") for k in result["kpis"])
    assert next(c for c in result["charts"] if c["x"] == "canal")["top_n"] == 10


def test_without_curated_data_the_example_stays_and_says_what_to_do(tmp_path):
    work = _project(tmp_path)
    result = write_draft(work, POLICY)
    assert result["written"] == [] and "camada curada" in result["note"]
    assert is_example(work, POLICY, *_docs(work))


def test_validation_and_crew_report_say_what_is_missing(tmp_path):
    work = _with_data(_project(tmp_path))
    workspace = crew.Workspace(work, {})
    assert not workspace.evidence("kpi_files")  # the crew runs init instead of validating the example
    project = AnalyticsProject(work, POLICY)
    problems = project.problems()
    assert "rode python scripts/synapse_analytics.py init" in problems[0] and any("canal nao existe em vendas" in p for p in problems)
    with pytest.raises(AnalyticsError, match="canal"):
        project.run()
    project.write_problems(problems)
    told = crew.analyse("metrics", workspace)
    assert "Validacao nao rodou" in told["summary"][0] and any("canal" in line for line in told["summary"]) and told["decisions"]

    write_draft(work, POLICY)
    assert workspace.evidence("kpi_files")
    drafted = crew.analyse("kpis", workspace)
    assert any("soma, pelo nome da coluna valor" in d for d in drafted["decisions"])

    kpis, _ = _docs(work)
    kpis["kpis"][0]["dataset"] = "pedidos"
    (work / "analytics" / "kpis.json").write_text(json.dumps(kpis), encoding="utf-8")
    assert "o dataset pedidos nao existe" in AnalyticsProject(work, POLICY).problems()[0]


def test_cli_validate_explains_and_init_fixes_it(tmp_path):
    work = _with_data(_project(tmp_path))
    ignore = shutil.ignore_patterns("__pycache__")
    shutil.copytree(ROOT / "scripts", work / "scripts", ignore=ignore)

    def cli(command: str) -> tuple[int, dict]:
        done = subprocess.run([sys.executable, "scripts/synapse_analytics.py", command], cwd=work, capture_output=True, text=True, check=False)
        assert done.stdout, done.stderr
        return done.returncode, json.loads(done.stdout)

    code, told = cli("validate")
    assert code == 1 and told["problems"] and json.loads((work / told["evidence"]).read_text(encoding="utf-8"))["passed"] is False
    code, told = cli("init")
    assert code == 0 and told["draft"]["confirm"]["vendas_valor_total"].startswith("soma")
    assert cli("validate")[0] == 0
