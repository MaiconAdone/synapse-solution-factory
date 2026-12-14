"""Run Studio actions as background jobs with fixed argv (never a shell) and an audit log."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib import universes as registry
from scripts.synapse_lib.studio.auth import Session

SECRET = re.compile(r"(?i)\b(password|senha|passwd|token|secret|api[_-]?key)\b(\s*[:=]\s*)\S+")
Runner = Callable[[list[str], Path, int], tuple[int, str]]


class ActionError(ValueError):
    pass


def redact(text: str) -> str:
    return SECRET.sub(lambda match: f"{match.group(1)}{match.group(2)}***", text)


def run_process(argv: list[str], cwd: Path, timeout: int) -> tuple[int, str]:
    completed = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False, encoding="utf-8", errors="replace")
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


@dataclass
class Job:
    id: str
    action: str
    project: str
    user: str
    status: str = "running"
    returncode: int | None = None
    output: str = ""
    started_at: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%S"))
    finished_at: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


class JobRunner:
    def __init__(self, synapse_root: Path, policy: dict[str, Any], runner: Runner = run_process, synchronous: bool = False) -> None:
        self.root = synapse_root
        self.policy = policy
        self.runner = runner
        self.synchronous = synchronous
        self.jobs: dict[str, Job] = {}
        self._busy: set[str] = set()
        self._lock = threading.Lock()
        self.audit_path = synapse_root / policy["audit_log"]

    # --- audit -----------------------------------------------------------------
    def audit(self, session: Session | None, event: str, **details: Any) -> None:
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        record = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "user": session.username if session else None,
                  "role": session.role if session else None, "event": event, **details}
        with self._lock, self.audit_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def audit_tail(self, limit: int = 100) -> list[dict[str, Any]]:
        if not self.audit_path.exists():
            return []
        lines = self.audit_path.read_text(encoding="utf-8").splitlines()[-limit:]
        return [json.loads(line) for line in lines if line.strip()]

    # --- building commands --------------------------------------------------------
    def action_argv(self, action_id: str, project: Path, params: dict[str, str], session: Session) -> list[str]:
        spec = self.policy["actions"].get(action_id)
        if spec is None:
            raise ActionError(f"unknown action {action_id}")
        python = project / ".venv" / "Scripts" / "python.exe"
        values = {"python": str(python if python.exists() else Path(sys.executable)), "project": project.name, "approver": session.display_name,
                  "synapse_root": str(self.root)}  # crews live in the Synapse and run inside the project folder
        for name, pattern in self.policy["parameters"].items():
            if name in params and name != "project":
                if not re.match(pattern, str(params[name])):
                    raise ActionError(f"invalid {name}")
                values[name] = str(params[name])
        if spec.get("prod"):
            approvers = json.loads((project / "config" / "cicd_policy.json").read_text(encoding="utf-8-sig"))["approvers"]["prod"]
            if session.display_name not in approvers:
                raise ActionError("prod needs a named approver from config/cicd_policy.json")
        argv = []
        for part in spec["argv"]:
            missing = [name for name in re.findall(r"\{(\w+)\}", part) if name not in values]
            if missing:
                raise ActionError(f"missing parameter: {', '.join(missing)}")
            argv.append(part.format(**values))
        return argv

    def create_argv(self, briefing: dict[str, str], destination: Path) -> list[str]:
        rules = self.policy["briefing"]
        missing = [name for name in rules["required_fields"] if not str(briefing.get(name, "")).strip()]
        if missing:
            raise ActionError("briefing incompleto: " + ", ".join(missing))
        if not re.match(self.policy["parameters"]["project"], briefing["name"]):
            raise ActionError("invalid project name")
        if briefing["risk"] not in rules["risk_levels"]:
            raise ActionError("risk must be one of " + ", ".join(rules["risk_levels"]))
        argv = [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self.root / "scripts" / "create_ai_project.ps1"),
            "-NomeProjeto", briefing["name"], "-DestinoBase", str(destination),
            "-ProjectGoal", briefing["goal"], "-BusinessProblem", briefing["problem"], "-SuccessMetric", briefing["metric"],
            "-AvailableSources", briefing["sources"], "-RiskLevel", briefing["risk"],
        ]
        if briefing.get("modules"):
            argv += ["-Modulos", ",".join(registry.parse_modules(briefing["modules"], self.root))]
        else:
            universe = registry.resolve(briefing.get("universe", ""), self.root)
            if universe is None:
                raise ActionError("choose modules or a preset universe")
            argv += ["-TipoProjeto", universe]
        return argv

    # --- running ---------------------------------------------------------------------
    def start(self, session: Session, action: str, project: str, argv: list[str], cwd: Path) -> Job:
        with self._lock:
            if project in self._busy:
                raise ActionError(f"another action is running for {project}")
            self._busy.add(project)
            job = Job(id=uuid.uuid4().hex[:12], action=action, project=project, user=session.username)
            self.jobs[job.id] = job
        self.audit(session, "action_started", action=action, project=project, job=job.id)
        if self.synchronous:
            self._run(session, job, argv, cwd)
        else:
            threading.Thread(target=self._run, args=(session, job, argv, cwd), daemon=True).start()
        return job

    def _run(self, session: Session, job: Job, argv: list[str], cwd: Path) -> None:
        tail = int(self.policy["server"]["job_output_tail_chars"])
        try:
            code, output = self.runner(argv, cwd, int(self.policy["server"]["job_timeout_seconds"]))
            job.returncode = code
            job.output = redact(output)[-tail:]
            job.status = "succeeded" if code == 0 else "failed"
        except Exception as error:  # noqa: BLE001 - the job reports any failure to the user
            job.status = "failed"
            job.output = redact(str(error))[-tail:]
        finally:
            job.finished_at = time.strftime("%Y-%m-%dT%H:%M:%S")
            with self._lock:
                self._busy.discard(job.project)
            self.audit(session, "action_finished", action=job.action, project=job.project, job=job.id, status=job.status, returncode=job.returncode)
