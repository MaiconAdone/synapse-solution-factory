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
LOCAL = {"data_sources.json", "data_targets.json", "studio_users.json", "data_models", "__pycache__", "crews", "studio"}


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
    assert len(files) == 7 and not any("model-approval" in path for path in files)  # human checkpoint is not a subagent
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
    with pytest.raises(ValueError, match="planned"):
        crew(POLICY, "analytics")


def test_crew_runs_the_journey_stops_for_the_human_and_then_builds_in_dev(tmp_path):
    work = _project(tmp_path)
    runner = Recorder(real=True)
    coordinator = Coordinator(tmp_path / "synapse", POLICY, runner=runner, use_llm=False)

    first = coordinator.run("data_engineering", work, PARAMS, by="Otto")
    steps = first["steps"]
    assert first["outcome"] == "awaiting_approval", first["results"]
    assert [steps[k] for k in ("de-profiler", "de-relationships", "de-platform-architect", "de-dimensional-modeler", "de-load-engineer")] == ["done"] * 5
    assert steps["de-model-approval"] == "awaiting_approval" and steps["de-builder"] == steps["de-reviewer"] == "blocked"
    assert first["usage"]["tool_runs"] == 3 and first["next"]["specialist"] == "de-model-approval"
    assert not any(word in " ".join(call) for call in runner.calls for word in ("confirm", "promote"))
    report = (tmp_path / "synapse" / first["report"]).read_text(encoding="utf-8")
    assert "synapse_de.py confirm --project loja" in report and "Modelador dimensional" in report and "fato fact_vendas" in report
    relations = next(r for r in first["results"] if r["specialist"] == "de-relationships")["analysis"]
    assert "relacionamentos declarados" in relations["summary"][0]

    # the person reviews and confirms the model (never the crew)
    confirm = subprocess.run([sys.executable, "scripts/synapse_de.py", "confirm", "--project", "loja", "--approver", "Maicon Adone"],
                             cwd=work, capture_output=True, text=True, check=False)
    assert confirm.returncode == 0, confirm.stdout + confirm.stderr

    second = coordinator.run("data_engineering", work, PARAMS, by="Otto")
    assert second["outcome"] == "complete", second["results"]
    assert second["usage"]["tool_runs"] == 1 and "build" in runner.calls[-1]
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


def test_crews_stay_in_the_synapse_and_are_reachable_from_studio_and_docs():
    studio = json.loads((ROOT / "config" / "studio_policy.json").read_text(encoding="utf-8"))
    action = studio["actions"]["crew_data_engineering"]
    assert action["permission"] == "run" and "{synapse_root}/scripts/synapse_crew.py" in action["argv"]
    stage = next(s for s in studio["journey"] if s["id"] == "data_engineering")
    assert stage["actions"][0] == "crew_data_engineering"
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
    assert [r["specialist"] for r in briefed] == ["de-profiler", "de-relationships"]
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
    assert len(written) == 7 and not stray.exists() and claude_agents.stale(tmp_path, POLICY) == []
    assert claude_agents.sync(tmp_path, POLICY) == []  # idempotent


@pytest.mark.parametrize("argv, code", [
    (["list"], 0), (["validate"], 0), (["agents"], 0), (["runs", "--last", "1"], 0),
    (["plan", "--crew", "data_engineering", "--source", "loja"], 0),
    (["plan", "--crew", "analytics"], 2),
    (["plan", "--crew", "data_engineering", "--source", "a b"], 2),
])
def test_cli(argv, code, monkeypatch, capsys):
    import scripts.synapse_crew as cli

    monkeypatch.setattr(sys, "argv", ["synapse_crew.py", *argv])
    assert cli.main() == code
    assert capsys.readouterr().out.strip().startswith(("{", "["))
