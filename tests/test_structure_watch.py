"""Chained invalidation: a newer profile of the source sends advice and data model back to review."""

import json
import sqlite3
import subprocess
import sys

import pytest

from scripts.synapse_lib.crews.coordinator import Coordinator
from scripts.synapse_lib.data_engineering.structure_watch import StructureChanged, advice_changes, require_usable, review_model, structure_of, type_family
from tests.test_agent_crews import PARAMS, POLICY, Recorder, _project


def report(columns, engine="postgresql", at="2027-01-01", extra=()):
    tables = [{"table": "vendas", "columns": [{"column": c, "type": t} for c, t in columns.items()]}]
    return {"engine": engine, "generated_at": at, "catalog": {"tables": tables + [{"table": t, "columns": []} for t in extra]}}


def save(folder, stamp, content):
    path = folder / "loja" / stamp / "quality_report.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(content), encoding="utf-8")


def model(**changes):
    return {"project": "p", "source": "loja", "target": "dw", "tables": [{"source_table": "vendas"}], "data_quality_report_generated_at": "2027-01-01", **changes}


def test_type_families():
    for family, names in {"numeric": ["INT", "bigint", "numeric(10,2)", "NUMBER(5)", "double precision", "money", "tinyint(1)"],
                          "text": ["varchar(20)", "nvarchar(max)", "character varying", "TEXT", "VARCHAR2(10)", "char(2)"],
                          "date": ["date", "timestamp without time zone", "datetime2", "smalldatetime"]}.items():
        assert {type_family(n) for n in names} == {family}
    assert type_family("jsonb") == "jsonb"


def test_what_breaks_what_asks_for_review_and_what_is_ignored(tmp_path):
    base = report({"id": "int", "valor": "numeric(10,2)"})
    save(tmp_path, "1", base)
    for stored in (model(source_structure=structure_of(base, ["vendas"])), model()):  # older models use the report that originated them
        assert review_model(tmp_path, stored) == {"breaking": [], "review": []}
    save(tmp_path, "2", report({"id": "bigint", "valor": "numeric(18,4)"}, at="b", extra=["nova"]))
    assert review_model(tmp_path, model()) == {"breaking": [], "review": []}
    save(tmp_path, "3", report({"id": "int", "valor": "varchar(20)", "canal": "text"}, at="c"))
    assert len(require_usable(tmp_path, model())) == 2
    with pytest.raises(StructureChanged, match="confirme de novo"):
        require_usable(tmp_path, model(), confirmation=True)
    save(tmp_path, "4", report({"id": "int"}, at="d"))
    with pytest.raises(StructureChanged, match="vendas.valor nao existe mais.*--force"):
        require_usable(tmp_path, model())
    assert review_model(tmp_path / "none", model()) == {"breaking": [], "review": []}


def test_types_of_files_are_ignored_and_a_new_table_asks_for_new_advice():
    assert structure_of(report({"a": "int"}, "files")) == structure_of(report({"a": "text"}, "files"))
    advice = {"source_structure": structure_of(report({"a": "int"}))}
    assert advice_changes(report({"a": "int"}), advice) == [] and advice_changes(report({"a": "int"}, extra=["x"]), advice) == ["tabela nova: x"]
    assert advice_changes(report({"a": "int"}), {}) == []  # advice from before this check


def test_the_crew_follows_a_change_in_the_source_until_the_new_design(tmp_path):
    work = _project(tmp_path)

    def cli(script, *args):
        done = subprocess.run([sys.executable, f"scripts/{script}.py", *args], cwd=work, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        return done.returncode, done.stdout + done.stderr

    def crew():
        return Coordinator(tmp_path / "synapse", POLICY, runner=Recorder(real=True), use_llm=False).run("data_engineering", work, PARAMS, by="t")

    def change(sql):
        with sqlite3.connect(work / "data" / "loja.db") as connection:
            connection.execute(sql)
        connection.close()
        cli("synapse_data", "quality", "--source", "loja")

    confirm = ("synapse_de", "confirm", "--project", "loja", "--approver", "Maicon Adone")
    crew()
    assert cli(*confirm)[0] == 0
    assert crew()["outcome"] == "complete"

    change("ALTER TABLE vendas ADD COLUMN canal TEXT")
    waiting = crew()
    assert waiting["outcome"] == "awaiting_approval" and waiting["steps"]["de-platform-architect"] == "done", waiting["steps"]
    assert waiting["steps"]["de-builder"] == waiting["steps"]["de-publisher"] == "blocked"
    approval = next(r for r in waiting["results"] if r["specialist"] == "de-model-approval")["analysis"]
    assert "coluna nova: vendas.canal" in approval["summary"]
    code, output = cli("synapse_de", "promote", "--project", "loja", "--to", "staging", "--approver", "Maicon Adone")
    assert code == 2 and "confirme de novo" in output
    assert "vendas.canal" in cli(*confirm)[1]
    assert crew()["outcome"] == "complete"

    change("ALTER TABLE vendas RENAME COLUMN canal TO origem")
    stopped = crew()
    assert stopped["steps"]["de-dimensional-modeler"] == "needs_input" and stopped["steps"]["de-builder"] == "blocked", stopped["steps"]
    assert "--force" in stopped["next"]["command"]
    for command in (confirm, ("synapse_de", "build", "--project", "loja"), ("synapse_de", "serve", "--project", "loja")):
        code, output = cli(*command)
        assert code == 2 and "vendas.canal nao existe mais" in output, output
    assert "a fonte do modelo loja mudou" in cli("synapse_de", "morning")[1]
    code, output = cli("synapse_de", "design", "--project", "loja", "--source", "loja", "--target", "dw", "--force")
    previous = work / json.loads(output)["previous_version"]
    assert code == 0 and json.loads(previous.read_text(encoding="utf-8"))["status"] == "confirmed"
    assert cli(*confirm)[0] == 0
    final = crew()
    assert final["outcome"] == "complete", [(r["specialist"], r["analysis"]) for r in final["results"] if r["status"] == "failed"]


def test_the_guard_only_adds_columns_to_its_own_tables():
    from scripts.synapse_lib.data_engineering.dialects import DIALECTS
    from scripts.synapse_lib.data_engineering.guard import DdlGuard, GuardRejected
    from tests.test_agent_crews import ROOT

    policy = json.loads((ROOT / "config/data_engineering_policy.json").read_text(encoding="utf-8-sig"))
    for name, build in DIALECTS.items():
        dialect = build()
        table, other = dialect.qualify("p_prod_bronze", "vendas"), dialect.qualify("p_prod_bronze", "alheia")
        guard = DdlGuard(policy, dialect, {"p_prod_bronze"}, "prod", {"p_prod_bronze.vendas"})
        for kind in dialect.types.values():
            assert guard.check(f'ALTER TABLE {table} ADD "canal" {kind}'), name
        for sql in (f'ALTER TABLE {table} DROP COLUMN "canal"', f'ALTER TABLE {table} ADD "a" TEXT, DROP COLUMN "b"', f'ALTER TABLE {table} RENAME TO "x"',
                    f'ALTER TABLE {table} ADD "a" TEXT DEFAULT 1', f'ALTER TABLE {other} ADD "a" TEXT'):
            with pytest.raises(GuardRejected):
                guard.check(sql)


def test_lakehouse_bronze_gains_a_column_and_keeps_its_rows(tmp_path):
    pytest.importorskip("deltalake")
    pytest.importorskip("duckdb")
    from scripts.synapse_lib.data_engineering.lake import LakeTarget
    from tests.test_agent_crews import ROOT

    policy = json.loads((ROOT / "config/data_engineering_policy.json").read_text(encoding="utf-8-sig"))
    target = LakeTarget({"id": "lake", "engine": "lakehouse", "path": str(tmp_path / "lake")}, ROOT, "loja", "dev", policy, {})
    target.ensure_schemas()
    target.create_table("bronze", "vendas", [("id", "text")], replace=False)
    target.insert_rows("bronze", "vendas", ["id"], [["1"]])
    target.add_columns("bronze", "vendas", [("canal", "text")])
    target.insert_rows("bronze", "vendas", ["id", "canal"], [["2", "loja"]])
    assert sorted(target.query(f'SELECT "id", "canal" FROM {target.q("bronze", "vendas")}')) == [("1", None), ("2", "loja")]
    target.close()
