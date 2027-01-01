import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.crews import claude_agents  # noqa: E402
from scripts.synapse_lib.crews.coordinator import Coordinator, CrewError  # noqa: E402
from scripts.synapse_lib.crews.policy import crew, load_policy, validate  # noqa: E402
from scripts.synapse_lib.data_engineering.evaluation import build_source  # noqa: E402

POLICY = load_policy(ROOT)
LOCAL = {"data_sources.json", "data_targets.json", "data_models", "__pycache__", "crews"}


def _project(tmp_path: Path) -> Path:
    """A project folder with its own scripts, configs, a SQLite source and a SQLite dev target."""
    work = tmp_path / "cliente_x"
    ignore = shutil.ignore_patterns(*LOCAL)
    shutil.copytree(ROOT / "scripts", work / "scripts", ignore=ignore)
    shutil.copytree(ROOT / "config", work / "config", ignore=ignore)
    build_source(work / "data" / "loja.db")
    source = {"id": "loja", "engine": "sqlite", "path": "data/loja.db", "allowed_tables": ["vendas"], "sensitive_columns": ["nome_cliente"],
              "historical_tables": ["vendas"]}  # synthetic data is old: freshness does not apply
    (work / "config" / "data_sources.json").write_text(json.dumps({"sources": [source]}), encoding="utf-8")
    (work / "config" / "data_targets.json").write_text(json.dumps({"targets": [{"id": "dw", "engine": "sqlite", "path": "dw/dw.db"}]}), encoding="utf-8")
    return work


class Recorder:
    def __init__(self, real: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.real = real

    def __call__(self, argv: list[str], cwd: Path, timeout: int) -> tuple[int, str]:
        self.calls.append(argv)
        if not self.real:
            return 0, "{}"
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False, encoding="utf-8", errors="replace")
        return done.returncode, done.stdout + done.stderr


PARAMS = {"source": "loja", "model": "loja", "target": "dw"}


def test_policy_is_valid_and_claude_code_subagents_are_in_sync():
    assert validate(POLICY, ROOT) == []
    assert claude_agents.stale(ROOT, POLICY) == [], "run: python scripts/synapse_crew.py agents --sync"
    assert POLICY["order"] == ["data_engineering", "analytics", "ml", "ai", "chatbot"]
    files = claude_agents.expected(POLICY)
    assert len(files) == 42 and not any("approval" in path for path in files)  # human checkpoints are not subagents
    modeler = files[".claude/agents/crews/data_engineering/de-dimensional-modeler.md"]
    assert "model: sonnet" in modeler and "synapse_de.py design" in modeler
    assert "synapse_de.py confirm" not in files[".claude/agents/crews/data_engineering/de-builder.md"]
    reviewer = files[".claude/agents/crews/data_engineering/de-reviewer.md"]
    assert "Exigem aprovacao humana" in reviewer and "promote" in reviewer


def test_policy_rejects_free_commands_unknown_tools_and_broken_order():
    broken = json.loads(json.dumps(POLICY))
    broken["tools"]["de_build"]["argv"] = ["cmd", "/c", "del", "*"]
    broken["crews"][0]["specialists"][0]["tools"].append("rm_rf")
    broken["crews"][0]["specialists"][0]["step"]["requires"] = ["de-reviewer"]
    problems = " | ".join(validate(broken, ROOT))
    assert "never a free command" in problems and "unknown tool rm_rf" in problems and "not an earlier specialist" in problems
    planned = json.loads(json.dumps(POLICY))
    next(item for item in planned["crews"] if item["id"] == "chatbot")["status"] = "planned"
    with pytest.raises(ValueError, match="planned"):
        crew(planned, "chatbot")


def test_crew_runs_the_journey_stops_for_the_human_and_then_builds_in_dev(tmp_path):
    work = _project(tmp_path)
    runner = Recorder(real=True)
    coordinator = Coordinator(tmp_path / "synapse", POLICY, runner=runner, use_llm=False)

    first = coordinator.run("data_engineering", work, PARAMS, by="Otto")
    steps = first["steps"]
    assert first["outcome"] == "awaiting_approval", first["results"]
    assert [steps[k] for k in ("de-profiler", "de-key-grain", "de-relationships", "de-platform-architect", "de-dimensional-modeler", "de-load-engineer")] == ["done"] * 6
    assert steps["de-model-approval"] == "awaiting_approval" and steps["de-builder"] == steps["de-reviewer"] == "blocked"
    assert first["usage"]["tool_runs"] == 3 and first["next"]["specialist"] == "de-model-approval"
    assert not any(word in " ".join(call) for call in runner.calls for word in ("confirm", "promote"))
    report = (tmp_path / "synapse" / first["report"]).read_text(encoding="utf-8")
    assert "synapse_de.py confirm --project loja" in report and "Modelador dimensional" in report and "fato fact_vendas" in report
    relations = next(r for r in first["results"] if r["specialist"] == "de-relationships")["analysis"]
    assert "relacionamentos declarados" in relations["summary"][0]
    grain = next(r for r in first["results"] if r["specialist"] == "de-key-grain")["analysis"]
    assert "granularidade identificada" in grain["summary"][0]

    # the person reviews and confirms the model (never the crew)
    confirm = subprocess.run([sys.executable, "scripts/synapse_de.py", "confirm", "--project", "loja", "--approver", "Maicon Adone"],
                             cwd=work, capture_output=True, text=True, check=False)
    assert confirm.returncode == 0, confirm.stdout + confirm.stderr

    second = coordinator.run("data_engineering", work, PARAMS, by="Otto")
    assert second["outcome"] == "complete", second["results"]
    assert second["usage"]["tool_runs"] == 2 and "build" in runner.calls[-2] and "serve" in runner.calls[-1]
    served = next(r for r in second["results"] if r["specialist"] == "de-publisher")["analysis"]
    assert "igual ao DW" in served["summary"][0] and served["facts"]["dataset"] == "dw_vendas"
    assert (work / "datasets" / "curated" / "dw_vendas" / "current.json").exists()
    review = next(r for r in second["results"] if r["specialist"] == "de-reviewer")["analysis"]
    assert review["facts"]["ready_for_staging"] is True and "promocao para staging" in review["decisions"][0]
    runs = (tmp_path / "synapse" / "artifacts" / "crews" / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(runs) == 2 and json.loads(runs[-1])["by"] == "Otto"
    trace = (tmp_path / "synapse" / second["report"]).with_name("trace.jsonl").read_text(encoding="utf-8")
    assert '"event": "delegate"' in trace and '"agent": "de-coordinator"' in trace


def test_dry_run_budget_halt_and_inputs_are_enforced(tmp_path):
    work = _project(tmp_path)
    runner = Recorder()
    synapse = tmp_path / "synapse"

    dry = Coordinator(synapse, POLICY, runner=runner, use_llm=False).run("data_engineering", work, PARAMS, dry_run=True)
    assert runner.calls == [] and dry["outcome"] == "partial" and dry["steps"]["de-profiler"] == "ready"

    tight = json.loads(json.dumps(POLICY))
    tight["budget"]["max_tool_runs"] = 0
    starved = Coordinator(synapse, tight, runner=runner, use_llm=False).run("data_engineering", work, PARAMS)
    assert runner.calls == [] and starved["steps"]["de-profiler"] == "skipped_budget"

    (work / "artifacts" / "data_engineering").mkdir(parents=True)
    (work / "artifacts" / "data_engineering" / "HALT").write_text("stop", encoding="utf-8")
    halted = Coordinator(synapse, POLICY, runner=runner, use_llm=False).run("data_engineering", work, PARAMS)
    assert runner.calls == [] and halted["outcome"] == "halted"

    plan = Coordinator(synapse, POLICY, use_llm=False).plan("data_engineering", work, {"source": "loja"})
    assert {s["specialist"]: s["status"] for s in plan["steps"]}["de-profiler"] == "ready"
    with pytest.raises(CrewError, match="invalid source"):
        Coordinator(synapse, POLICY).plan("data_engineering", work, {"source": "x; del *"})
    with pytest.raises(CrewError, match="does not exist"):
        Coordinator(synapse, POLICY).plan("data_engineering", tmp_path / "nope", PARAMS)


def test_crews_stay_in_the_synapse_and_are_documented():
    factory = (ROOT / "scripts" / "create_ai_project.ps1").read_text(encoding="utf-8-sig")
    assert '"crews"' in factory and '"synapse_crew.py"' in factory and '"crews_policy.json"' in factory
    for doc in ("CLAUDE.md", "AGENTS.md"):
        text = (ROOT / doc).read_text(encoding="utf-8-sig")
        assert "um coordenador por tarefa" in text.lower() and "config/crews_policy.json" in text, doc


class FakeAdapter:
    provider = "anthropic"

    def __init__(self):
        self.prompts = []

    def complete(self, prompt, model, max_tokens, effort):
        from scripts.synapse_lib.llm_gateway import LlmResponse

        self.prompts.append(prompt)
        return LlmResponse(text="- 1 tabela com nota boa\n- Decida o destino.", model=model, usage={"input_tokens": 80, "output_tokens": 12})


def test_specialists_write_llm_briefings_within_the_budget(tmp_path):
    work = _project(tmp_path)
    adapter = FakeAdapter()
    policy = json.loads(json.dumps(POLICY))
    policy["budget"]["max_llm_calls"] = 2
    result = Coordinator(tmp_path / "synapse", policy, runner=Recorder(real=True), adapters={"anthropic": adapter}).run(
        "data_engineering", work, PARAMS, by="Otto")
    assert result["usage"]["llm_calls"] == 2 and len(adapter.prompts) == 2
    briefed = [r for r in result["results"] if r["briefing"]]
    assert [r["specialist"] for r in briefed] == ["de-profiler", "de-key-grain"]
    report = (tmp_path / "synapse" / result["report"]).read_text(encoding="utf-8")
    assert "Resumo do especialista (IA)" in report and "Decida o destino." in report
    sent = json.dumps(adapter.prompts, ensure_ascii=False)
    assert "Perfilador" in sent and "nome_cliente" not in sent  # statistics and names only, no sensitive columns


def test_subagent_sync_writes_and_prunes_generated_files(tmp_path):
    (tmp_path / "config").mkdir()
    for name in ("roles.json", "universes.json"):
        shutil.copy(ROOT / "config" / name, tmp_path / "config" / name)
    stray = tmp_path / ".claude" / "agents" / "crews" / "data_engineering" / "old-agent.md"
    stray.parent.mkdir(parents=True)
    stray.write_text("old", encoding="utf-8")
    assert ".claude/agents/crews/data_engineering/old-agent.md" in claude_agents.stale(tmp_path, POLICY)
    written = claude_agents.sync(tmp_path, POLICY)
    assert len(written) == 42 and not stray.exists() and claude_agents.stale(tmp_path, POLICY) == []
    assert claude_agents.sync(tmp_path, POLICY) == []  # idempotent


@pytest.mark.parametrize("argv, code", [
    (["list"], 0), (["validate"], 0), (["agents"], 0), (["runs", "--last", "1"], 0),
    (["plan", "--crew", "data_engineering", "--source", "loja"], 0),
    (["plan", "--crew", "chatbot"], 0),
    (["plan", "--crew", "unknown"], 2),
    (["plan", "--crew", "ai"], 0),
    (["plan", "--crew", "ml", "--dataset", "clientes", "--label", "churn"], 0),
    (["plan", "--crew", "ml", "--label", "bad label!"], 2),
    (["plan", "--crew", "analytics"], 0),
    (["plan", "--crew", "data_engineering", "--source", "a b"], 2),
])
def test_cli(argv, code, monkeypatch, capsys):
    import scripts.synapse_crew as cli

    monkeypatch.setattr(sys, "argv", ["synapse_crew.py", *argv])
    assert cli.main() == code
    assert capsys.readouterr().out.strip().startswith(("{", "["))



def _analytics_project(tmp_path: Path, with_data: bool = True) -> Path:
    from scripts.synapse_lib.analytics.evaluation import _rows
    from scripts.synapse_lib.data_layers.store import DatasetStore

    work = tmp_path / "cliente_bi"
    ignore = shutil.ignore_patterns(*LOCAL)
    for folder in ("scripts", "config"):
        shutil.copytree(ROOT / folder, work / folder, ignore=ignore)
    shutil.copytree(ROOT / "templates" / "analytics", work / "templates" / "analytics")
    if with_data:
        DatasetStore(work).write_rows("curated", "vendas", ["id", "cliente_id", "regiao", "canal", "valor", "mes"], _rows())
    return work


def test_analytics_crew_validates_waits_for_the_owner_and_delivers(tmp_path):
    work = _analytics_project(tmp_path)
    runner = Recorder(real=True)
    coordinator = Coordinator(tmp_path / "synapse", POLICY, runner=runner, use_llm=False)

    first = coordinator.run("analytics", work, {}, by="Ana")
    steps = first["steps"]
    assert first["outcome"] == "awaiting_approval", first["results"]
    assert [steps[k] for k in ("an-data-curator", "an-kpi-analyst", "an-metrics-engineer", "an-viz-designer")] == ["done"] * 4
    assert steps["an-kpi-approval"] == "awaiting_approval"
    assert steps["an-dashboard-builder"] == steps["an-powerbi-specialist"] == steps["an-reviewer"] == "blocked"
    assert [c[1] for c in runner.calls] == ["scripts/synapse_analytics.py"] * 2 and [c[2] for c in runner.calls] == ["init", "validate"]
    metrics = next(r for r in first["results"] if r["specialist"] == "an-metrics-engineer")["analysis"]
    assert "Validacao passou" in metrics["summary"][0] and "vendas_valor_total" in " ".join(metrics["summary"])
    report = (tmp_path / "synapse" / first["report"]).read_text(encoding="utf-8")
    assert "synapse_analytics.py confirm --approver" in report

    confirm = subprocess.run([sys.executable, "scripts/synapse_analytics.py", "confirm", "--approver", "Dona Joana"],
                             cwd=work, capture_output=True, text=True, check=False)
    assert confirm.returncode == 0, confirm.stdout + confirm.stderr

    second = coordinator.run("analytics", work, {}, by="Ana")
    assert second["outcome"] == "complete", second["results"]
    assert [c[2] for c in runner.calls[2:]] == ["dashboard", "powerbi"]
    assert (work / "artifacts" / "analytics" / "dashboard.html").exists()
    review = next(r for r in second["results"] if r["specialist"] == "an-reviewer")["analysis"]
    assert review["facts"]["ready_for_uat"] is True and "UAT" in review["decisions"][0]

    # a new load of the same dataset makes the validation, the page and the kit stale; the approval of the definitions stays
    from scripts.synapse_lib.analytics.evaluation import _rows
    from scripts.synapse_lib.data_layers.store import DatasetStore

    version = DatasetStore(work).write_rows("curated", "vendas", ["id", "cliente_id", "regiao", "canal", "valor", "mes"], _rows()[:-1])["version"]
    before = len(runner.calls)
    reloaded = coordinator.run("analytics", work, {}, by="Ana")
    assert reloaded["outcome"] == "complete" and [c[2] for c in runner.calls[before:]] == ["validate", "dashboard", "powerbi"]
    assert version in (work / "artifacts" / "analytics" / "dashboard.html").read_text(encoding="utf-8")

    # editing a KPI after the approval returns it to draft: validate again and ask the owner again
    kpis_path = work / "analytics" / "kpis.json"
    kpis = json.loads(kpis_path.read_text(encoding="utf-8"))
    kpis["kpis"][0]["title"] = "Receita bruta total"
    kpis_path.write_text(json.dumps(kpis), encoding="utf-8")
    third = coordinator.run("analytics", work, {}, by="Ana")
    assert runner.calls[-1][2] == "validate" and third["steps"]["an-kpi-approval"] == "awaiting_approval"
    approval = next(r for r in third["results"] if r["specialist"] == "an-kpi-approval")["analysis"]
    assert "caiu" in approval["summary"][0]


def test_analytics_crew_without_curated_data_explains_how_to_get_it(tmp_path):
    work = _analytics_project(tmp_path, with_data=False)
    result = Coordinator(tmp_path / "synapse", POLICY, runner=Recorder(real=True), use_llm=False).run("analytics", work, {})
    assert result["outcome"] == "failed" and result["steps"]["an-kpi-analyst"] == "blocked"
    curator = next(r for r in result["results"] if r["specialist"] == "an-data-curator")["analysis"]
    assert "extract -> clean -> curate" in curator["decisions"][0]


def test_analytics_confirm_requires_a_passing_validation_and_an_approver(tmp_path):
    from scripts.synapse_lib.analytics import AnalyticsError, AnalyticsProject

    work = _analytics_project(tmp_path)
    subprocess.run([sys.executable, "scripts/synapse_analytics.py", "init"], cwd=work, check=True, capture_output=True)
    project = AnalyticsProject(work)
    with pytest.raises(AnalyticsError, match="approver"):
        project.confirm("  ")
    dashboard_path = work / "analytics" / "dashboard.json"
    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
    dashboard["charts"][0]["title"] = "Receita"  # breaks the takeaway-title rule
    dashboard_path.write_text(json.dumps(dashboard), encoding="utf-8")
    with pytest.raises(AnalyticsError, match="validation must pass"):
        AnalyticsProject(work).confirm("Dona Joana")
    assert not (work / "analytics" / "approval.json").exists()



def _ml_project(tmp_path: Path) -> Path:
    from scripts.synapse_lib.data_layers.store import DatasetStore
    from tests.test_ml_workflow import churn_rows

    work = tmp_path / "cliente_ml"
    ignore = shutil.ignore_patterns(*LOCAL)
    for folder in ("scripts", "config"):
        shutil.copytree(ROOT / folder, work / folder, ignore=ignore)
    header, rows = churn_rows()
    DatasetStore(work).write_rows("curated", "clientes", header, rows)
    return work


def test_ml_crew_frames_trains_waits_for_the_owner_and_delivers(tmp_path):
    work = _ml_project(tmp_path)
    runner = Recorder(real=True)
    coordinator = Coordinator(tmp_path / "synapse", POLICY, runner=runner, use_llm=False)

    missing = coordinator.run("ml", work, {})
    assert missing["steps"]["ml-problem-framer"] == "needs_input"
    curator = next(r for r in missing["results"] if r["specialist"] == "ml-data-curator")["analysis"]
    assert any("--dataset e --label" in d for d in curator["decisions"])

    first = coordinator.run("ml", work, {"dataset": "clientes", "label": "churn"}, by="Ana")
    steps = first["steps"]
    assert first["outcome"] == "awaiting_approval", first["results"]
    assert [steps[k] for k in ("ml-problem-framer", "ml-feature-auditor", "ml-trainer", "ml-validator")] == ["done"] * 4
    assert steps["ml-model-approval"] == "awaiting_approval" and steps["ml-reviewer"] == "blocked"
    assert [c[2] for c in runner.calls if c[1] == "scripts/synapse_ml.py"] == ["init", "train"]
    training = next(r for r in first["results"] if r["specialist"] == "ml-trainer")["analysis"]
    assert "baseline majority_class" in " ".join(training["summary"])
    framing = next(r for r in first["results"] if r["specialist"] == "ml-problem-framer")["analysis"]
    assert "decision, success_metric, owner" in framing["decisions"][0]
    report = (tmp_path / "synapse" / first["report"]).read_text(encoding="utf-8")
    assert "synapse_ml.py confirm --approver" in report

    confirm = subprocess.run([sys.executable, "scripts/synapse_ml.py", "confirm", "--approver", "Dona Joana"],
                             cwd=work, capture_output=True, text=True, check=False)
    assert confirm.returncode == 0, confirm.stdout + confirm.stderr

    second = coordinator.run("ml", work, {}, by="Ana")
    assert second["outcome"] == "complete", second["results"]
    assert [c[2] for c in runner.calls if c[1] == "scripts/synapse_ml.py"][-2:] == ["card", "monitor"]
    review = next(r for r in second["results"] if r["specialist"] == "ml-reviewer")["analysis"]
    assert review["facts"]["ready_for_shadow"] is True and "shadow" in review["decisions"][0]



def _ai_project(tmp_path: Path) -> Path:
    from tests.test_agent_readiness import agents_project
    from tests.test_knowledge_base import RESTRICTED, TOPICS

    work = agents_project(tmp_path)
    for name, body in TOPICS.items():
        folder = work / "knowledge" / ("rh" if name in RESTRICTED else "geral")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.md").write_text(f"# Politica de {name}\n\n## Regra de {name}\n\n{body}\n\n## Contato sobre {name}\n\nFale com o RH.\n",
                                           encoding="utf-8")
    return work


def test_ai_crew_follows_the_book_parameters_and_stops_for_both_owners(tmp_path):
    work = _ai_project(tmp_path)
    runner = Recorder(real=True)
    coordinator = Coordinator(tmp_path / "synapse", POLICY, runner=runner, use_llm=False)

    first = coordinator.run("ai", work, {}, by="Ana")
    steps = first["steps"]
    assert first["outcome"] == "awaiting_approval", first["results"]
    assert [steps[k] for k in ("ai-knowledge-curator", "ai-rag-architect", "ai-indexer", "ai-question-writer", "ai-retrieval-evaluator")] == ["done"] * 5
    assert steps["ai-knowledge-approval"] == steps["ai-tools-approval"] == "awaiting_approval"
    assert steps["ai-agent-architect"] == steps["ai-harness-auditor"] == "done" and steps["ai-reviewer"] == "blocked"
    assert [c[2] for c in runner.calls if c[1] == "scripts/synapse_rag.py"] == ["init", "index", "questions", "evaluate"]
    architecture = next(r for r in first["results"] if r["specialist"] == "ai-rag-architect")["analysis"]
    text = " ".join(architecture["summary"])
    assert "800 tokens, sobreposicao 120" in text and "top 6" in text and "recall@6 >= 0.85" in text and "fidelidade >= 0.9" in text
    assert any("peak_queries_per_second" in d for d in architecture["decisions"])
    readiness = next(r for r in first["results"] if r["specialist"] == "ai-harness-auditor")["analysis"]
    assert any("--runner" in d for d in readiness["decisions"])
    report = (tmp_path / "synapse" / first["report"]).read_text(encoding="utf-8")
    assert "synapse_rag.py confirm --approver" in report and "synapse_agents.py confirm --approver" in report

    for script in ("synapse_rag.py", "synapse_agents.py"):
        done = subprocess.run([sys.executable, f"scripts/{script}", "confirm", "--approver", "Dona Joana"], cwd=work,
                              capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stdout + done.stderr

    second = coordinator.run("ai", work, {}, by="Ana")
    assert second["outcome"] == "complete", second["results"]
    review = next(r for r in second["results"] if r["specialist"] == "ai-reviewer")["analysis"]
    assert review["facts"]["ready_for_answers_eval"] is True and "0.9" in review["decisions"][0]

    # a changed document makes the index stale: the crew reindexes and asks the knowledge owner again
    (work / "knowledge" / "geral" / "ponto.md").write_text("# Ponto\n\nO ponto agora e biometrico.\n", encoding="utf-8")
    third = coordinator.run("ai", work, {}, by="Ana")
    assert third["steps"]["ai-indexer"] == "done" and third["steps"]["ai-knowledge-approval"] == "awaiting_approval"
    assert third["steps"]["ai-tools-approval"] == "done"


def test_ai_crew_without_documents_explains_what_to_do(tmp_path):
    from tests.test_agent_readiness import agents_project

    result = Coordinator(tmp_path / "synapse", POLICY, runner=Recorder(real=True), use_llm=False).run("ai", agents_project(tmp_path), {})
    assert result["steps"]["ai-knowledge-curator"] == "failed" and result["steps"]["ai-indexer"] == "blocked"
    curator = next(r for r in result["results"] if r["specialist"] == "ai-knowledge-curator")["analysis"]
    assert "knowledge/" in curator["decisions"][0]


def test_chatbot_crew_builds_on_the_knowledge_base_and_stops_for_both_owners(tmp_path):
    work = _ai_project(tmp_path)
    runner = Recorder(real=True)
    coordinator = Coordinator(tmp_path / "synapse", POLICY, runner=runner, use_llm=False)

    first = coordinator.run("chatbot", work, {}, by="Ana")
    steps = first["steps"]
    assert first["outcome"] == "awaiting_approval", first["results"]
    assert steps["cb-retrieval-evaluator"] == "done"
    assert steps["cb-conversation-designer"] == "needs_input" and steps["cb-conversation-writer"] == "blocked"  # asks before it evaluates
    assert steps["cb-knowledge-approval"] == "awaiting_approval" and steps["cb-dialog-evaluator"] == "blocked"
    assert [c[2] for c in runner.calls if c[1] == "scripts/synapse_chatbot.py"] == ["init"]
    design = next(r for r in first["results"] if r["specialist"] == "cb-conversation-designer")["analysis"]
    assert "30 min" in " ".join(design["summary"]) and design["decisions"][0] == "Quem e o dono do atendimento?"

    def confirm(script: str) -> None:
        done = subprocess.run([sys.executable, f"scripts/{script}", "confirm", "--approver", "Dona Joana"], cwd=work,
                              capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stdout + done.stderr

    confirm("synapse_rag.py")
    waiting = coordinator.run("chatbot", work, {}, by="Ana")
    assert waiting["outcome"] == "partial" and waiting["next"]["specialist"] == "cb-conversation-designer"
    assert waiting["next"]["command"].startswith("python scripts/synapse_chatbot.py define --owner") and "--numbers" not in waiting["next"]["command"]
    define = subprocess.run([sys.executable, "scripts/synapse_chatbot.py", "define", "--owner", "Dona Joana", "--scope", "politicas", "--audience", "clientes"],
                            cwd=work, capture_output=True, text=True, check=False)
    assert define.returncode == 0 and json.loads(define.stdout)["missing"] == [], define.stdout + define.stderr
    second = coordinator.run("chatbot", work, {}, by="Ana")
    assert second["steps"]["cb-dialog-evaluator"] == "done" and second["steps"]["cb-chatbot-approval"] == "awaiting_approval"
    dialog = next(r for r in second["results"] if r["specialist"] == "cb-dialog-evaluator")["analysis"]
    assert dialog["facts"]["passed"] is True and "synapse_chatbot.py confirm --approver" in (tmp_path / "synapse" / second["report"]).read_text(encoding="utf-8")

    confirm("synapse_chatbot.py")
    third = coordinator.run("chatbot", work, {}, by="Ana")
    assert third["outcome"] == "complete", third["results"]
    review = next(r for r in third["results"] if r["specialist"] == "cb-reviewer")["analysis"]
    assert review["facts"]["approved"] is True and "UAT" in review["decisions"][0]

    # editing the chatbot spec voids the approval: evaluate again and ask the service owner
    spec_path = work / "chatbot" / "chatbot_spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["out_of_scope_topics"] = ["previsao do tempo"]
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    fourth = coordinator.run("chatbot", work, {}, by="Ana")
    assert fourth["steps"]["cb-dialog-evaluator"] == "done" and fourth["steps"]["cb-chatbot-approval"] == "awaiting_approval"
    assert fourth["steps"]["cb-knowledge-approval"] == "done"
