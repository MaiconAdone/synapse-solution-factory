"""The demonstration journey: the same commands a person would run, with the answers of config/demo_policy.json.

Nothing here replaces the crews: each step calls the CLI of the Synapse or of the project,
stops at the same approvals and records them with the demo label.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from scripts.synapse_lib.demo import data as demo_data
from scripts.synapse_lib.demo import guide
from scripts.synapse_lib.demo.database import DemoDatabase, DemoDatabaseError

ROOT = Path(__file__).resolve().parents[3]
MAX_ROUNDS = 6  # approvals of one crew in one journey
PLACEHOLDER = re.compile(r'"<[^>]*>"')


class DemoError(ValueError):
    pass


def credentials(policy: dict[str, Any], environ: dict[str, str]) -> dict[str, str]:
    """The variables named in the policy: from the process or, on Windows, from the user's environment. Values are never shown."""
    found = {name: environ.get(name, "") for name in (policy["database"]["user_env"], policy["database"]["password_env"])}
    if sys.platform == "win32" and not all(found.values()):  # a terminal opened before the variable was created does not see it
        import winreg  # noqa: PLC0415 - Windows only

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            for name in [n for n, value in found.items() if not value]:
                try:
                    found[name] = str(winreg.QueryValueEx(key, name)[0])
                except OSError:
                    continue
    missing = [name for name, value in found.items() if not value]
    if missing:
        raise DemoError(f"set the environment variables {' and '.join(missing)} (test database login)")
    return found


def objects(text: str) -> list[Any]:
    """Every JSON object of an output (the chat prints one per message)."""
    decoder, found, position = json.JSONDecoder(), [], text.find("{")
    while position != -1:
        try:
            value, end = decoder.raw_decode(text, position)
        except ValueError:
            position = text.find("{", position + 1)
            continue
        found.append(value)
        position = text.find("{", end)
    return found


def segment_names(means: dict[str, dict[str, float]], names: dict[str, str]) -> dict[str, str]:
    """Names by behavior: longest without buying, highest total, the others."""
    left = {segment: dict(values) for segment, values in means.items()}
    chosen: dict[str, str] = {}
    for column, key in (("dias_desde_ultima_compra", "inactive"), ("total_comprado", "top")):
        segment = max(left, key=lambda item: left[item].get(column, 0.0), default=None)
        if segment is not None and left[segment].get(column, 0.0) > 0:  # a group is only named for what stands out in it
            chosen[segment] = names[key]
            left.pop(segment)
    return {**chosen, **{segment: names["regular"] for segment in means if segment not in chosen}}


class Demo:
    def __init__(self, base: Path | None = None, root: Path = ROOT, say: Callable[[str], None] = print, today: date | None = None) -> None:
        self.root, self.say, self.today = root, say, today or date.today()
        self.policy: dict[str, Any] = json.loads((root / "config" / "demo_policy.json").read_text(encoding="utf-8"))
        self.project = (base or Path.home() / "Documents" / "Projetos") / self.policy["project"]["name"]
        self.env: dict[str, str] = {}

    # --- processes -------------------------------------------------------------------------------
    def _run(self, args: list[str], cwd: Path, ok: tuple[int, ...] = (0,)) -> str:
        done = subprocess.run(args, cwd=cwd, env=self.env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        if done.returncode not in ok:
            raise DemoError(f"{' '.join(args[1:4])} failed ({done.returncode}): {(done.stdout + done.stderr).strip()[-900:]}")
        return done.stdout

    def _tool(self, *args: str, ok: tuple[int, ...] = (0,)) -> str:
        return self._run([sys.executable, *args], self.project, ok)

    def _approve(self, command: str) -> None:
        """Run the approval the crew printed, with the demo label where a person's name would go."""
        label = self.policy["approver"]
        words = PLACEHOLDER.sub("@@", command).split()
        if words[0] != "python" or "--approver" not in words or "prod" in words:
            raise DemoError(f"this is not an approval the demo may give: {command}")
        self._tool(*[label if word == "@@" else word for word in words[1:]])

    def crew(self, name: str, *params: str, before_approval: Callable[[], None] | None = None) -> dict[str, Any]:
        for _ in range(MAX_ROUNDS):
            result = objects(self._run([sys.executable, "scripts/synapse_crew.py", "run", "--crew", name, "--workdir", str(self.project),
                                        "--no-llm", *params], self.root, (0, 1)))[0]
            following = result.get("next") or {}
            if result["outcome"] == "complete":
                return result
            if following.get("status") != "awaiting_approval" or not following.get("command"):
                raise DemoError(f"crew {name} stopped at {following.get('specialist')} ({following.get('status')}); report: {result.get('report')}")
            if before_approval:
                before_approval()
            self._approve(following["command"])
        raise DemoError(f"crew {name} did not finish after {MAX_ROUNDS} approvals")

    # --- database ----------------------------------------------------------------------------------
    def _database(self) -> DemoDatabase:
        from scripts.synapse_lib.data_engineering.target import _connect, load_policy  # noqa: PLC0415 - needs the driver

        rules = load_policy(self.root)
        model = self.policy["data_model"]
        owned = {rules["schema_name"].format(project=model, env=env, layer=layer) for env in rules["environments"] for layer in rules["layers"]}
        owned.add(rules["meta_schema"].format(project=model))
        return DemoDatabase(_connect({"id": "demo", **self.policy["database"]}, self.root, self.env), self.policy, owned)

    def drop(self) -> list[str]:
        self._environment()
        try:
            database = self._database()
            try:
                return database.drop()
            finally:
                database.connection.close()
        except DemoDatabaseError as error:
            raise DemoError(str(error)) from error

    def _environment(self) -> None:
        self.env = {**os.environ, **credentials(self.policy, dict(os.environ)), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}

    # --- steps -------------------------------------------------------------------------------------
    def create(self) -> dict[str, Any]:
        self._environment()
        self._project()
        self.drop()
        rows = demo_data.generate(self.today, self.policy["data"])
        truth = demo_data.totals(rows)
        database = self._database()
        try:
            loaded = database.create(rows)
        finally:
            database.connection.close()
        self.say(f"Banco: {sum(loaded.values())} linhas inventadas em {self.policy['source_schema']}")
        self._connections()
        model = self.policy["data_model"]
        self.crew("data_engineering", "--source", "erp", "--model", model, "--target", "dw")
        self.say("Engenharia de Dados: banco perfilado, modelo construido e testado")
        self._models()
        self._analytics(truth)
        self._chatbot()
        return self.finish(truth)

    def _project(self) -> None:
        if self.project.exists():
            if not (self.project / self.policy["project"]["marker"]).exists():
                raise DemoError(f"{self.project} exists and was not created by the demo; move it or use --base")
            kept = self.project.with_name(f"{self.project.name}_anterior_{datetime.now():%Y%m%d_%H%M%S}")
            self.project.rename(kept)
            self.say(f"Projeto anterior guardado em {kept}")
        brief = self.policy["briefing"]
        self._run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self.root / "scripts" / "create_ai_project.ps1"),
                   "-NomeProjeto", self.project.name, "-DestinoBase", str(self.project.parent), "-Modulos", brief["modules"],
                   "-ProjectGoal", brief["goal"], "-BusinessProblem", brief["problem"], "-SuccessMetric", brief["metric"],
                   "-AvailableSources", brief["sources"], "-RiskLevel", brief["risk"], "-LocalMemoryOnly", "-SkipActivation"], self.root)
        self._write(self.policy["project"]["marker"], {"created_by": "synapse_demo.py", "data": "invented", "created_at": self.today.isoformat()})
        self.say(f"Projeto criado em {self.project}")

    def _write(self, relative: str, payload: Any) -> None:
        (self.project / relative).write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")

    def _read(self, relative: str) -> Any:
        return json.loads((self.project / relative).read_text(encoding="utf-8-sig"))

    def _connections(self) -> None:
        allowed = [f"{self.policy['source_schema']}.{table}" for table in demo_data.TABLES]
        self._write("config/data_sources.json", {"schema": "synapse-data-sources.v1", "sources": [{"id": "erp", **self.policy["database"], "allowed_tables": allowed}]})
        self._write("config/data_targets.json", {"schema": "synapse-data-targets.v1", "targets": [{"id": "dw", **self.policy["database"]}]})

    def _curated(self, suffix: str) -> str:
        found = [p.name for p in (self.project / "datasets" / "curated").iterdir() if p.is_dir() and p.name.startswith("dw_") and p.name.endswith(suffix)]
        if len(found) != 1:
            raise DemoError(f"expected one curated dataset ending in {suffix}, found {found}")
        return found[0]

    def _spec(self, **answers: Any) -> None:
        self._write("ml/model_spec.json", {**self._read("ml/model_spec.json"), "owner": self.policy["approver"], **answers})

    def _models(self) -> None:
        """Groups of customers first, then the forecast: the project keeps one current model and the daily routine follows the forecast."""
        answers = self.policy["owner_answers"]
        groups = answers["segments"]
        self._tool("scripts/synapse_ml.py", "init", "--dataset", self._curated("_por_cliente"), "--task", "clustering")
        self._spec(decision=groups["decision"], success_metric=groups["success_metric"])
        self.crew("ml", before_approval=lambda: self._spec(segment_names=segment_names(self._segment_means(), groups["names"])))
        self.say("ML: clientes agrupados por comportamento")
        self._tool("scripts/synapse_ml.py", "init", "--dataset", self._curated("_por_mes"), "--task", "forecasting", "--force")
        self._spec(**answers["forecast"])
        self.crew("ml")
        self.say("ML: previsao de vendas testada no passado e publicada")

    def _segment_means(self) -> dict[str, dict[str, float]]:
        profiles = self._read("artifacts/ml/evaluation.json")["profiles"]
        return {segment: {item["feature"]: float(item["std_mean_diff"]) for item in items} for segment, items in profiles.items()}

    def _analytics(self, truth: dict[str, Any]) -> None:
        self._tool("scripts/synapse_analytics.py", "init")
        board = self._read("analytics/dashboard.json")
        board["title"] = self.policy["project"]["company"]
        for chart in board["charts"]:
            chart["title"] = guide.chart_title(chart, truth, self.today)
            if chart["y"].get("column") == "total_comprado":
                chart["unit"] = "currency_brl"
        self._write("analytics/dashboard.json", board)
        self.crew("analytics")
        self.say("Analise: KPIs conferidos com SQL, painel e kit Power BI gerados")

    def _chatbot(self) -> None:
        answers, label = self.policy["owner_answers"], self.policy["approver"]
        for folder in ("knowledge", "rag"):
            shutil.copytree(self.root / "templates" / "demo" / folder, self.project / folder, dirs_exist_ok=True)
        self._tool("scripts/synapse_rag.py", "init")
        self._tool("scripts/synapse_rag.py", "define", "--owner", label, "--audience", answers["knowledge"]["audience"])
        bot = answers["chatbot"]
        self._tool("scripts/synapse_chatbot.py", "init")
        self._tool("scripts/synapse_chatbot.py", "define", "--owner", label, "--scope", bot["scope"], "--audience", bot["audience"],
                   "--out-of-scope", bot["out_of_scope"], "--numbers", bot["numbers"], "--clarify-below", bot["clarify_below"])
        self.crew("chatbot")
        self.say("Chatbot: respostas com fonte e numeros aprovados do painel")

    # --- proof and script ---------------------------------------------------------------------------
    def _talk(self, principal: str, questions: list[str]) -> list[dict[str, str]]:
        args = ["scripts/synapse_chatbot.py", "chat", *[part for q in questions for part in ("--message", q)]]
        replies = objects(self._tool(*args, *(["--principal", principal] if principal != "equipe" else [])))
        if len(replies) != len(questions):
            raise DemoError(f"the chatbot answered {len(replies)} of {len(questions)} questions")
        return [{"who": principal, "question": q, "route": str(r["route"]), "answer": str(r["text"])} for q, r in zip(questions, replies, strict=True)]

    def finish(self, truth: dict[str, Any]) -> dict[str, Any]:
        """Ask the demo questions, compare the numbers with the source and write the 15-minute script."""
        names = guide.months(self.today)
        talks = [turn for who, questions in self.policy["questions"].items() for turn in self._talk(who, [q.format(**names) for q in questions])]
        checks = guide.checks(self._read("artifacts/analytics/validation.json"), truth, talks, self.today)
        folder = self.project / "docs" / "demo"
        folder.mkdir(parents=True, exist_ok=True)
        script = folder / "roteiro.md"
        script.write_text(guide.script(self.policy, truth, talks, self._read("ml/model_spec.json"), self.today), encoding="utf-8", newline="\n")
        return {"ok": all(checks.values()), "project": str(self.project), "dashboard": str(self.project / "artifacts" / "analytics" / "dashboard.html"),
                "script": str(script), "checks": checks}
