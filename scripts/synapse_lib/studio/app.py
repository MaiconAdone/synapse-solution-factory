"""Synapse Studio routes (transport-free, so tests call ``handle`` directly)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts.synapse_lib import universes as registry
from scripts.synapse_lib.studio import journey as journeys
from scripts.synapse_lib.studio import page
from scripts.synapse_lib.studio.assistant import StudioAssistant
from scripts.synapse_lib.studio.auth import AuthError, Session, SessionManager, UserStore
from scripts.synapse_lib.studio.jobs import ActionError, JobRunner

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}
PROJECT_ROUTE = re.compile(r"^/api/projects/([A-Za-z0-9_-]{1,64})(?:/(actions)/([a-z_]{1,40})|/(ask))?$")
JOB_ROUTE = re.compile(r"^/api/jobs/([a-f0-9]{12})$")


@dataclass
class Response:
    status: int
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)


def load_policy(root: Path) -> dict[str, Any]:
    return json.loads((root / "config" / "studio_policy.json").read_text(encoding="utf-8-sig"))


class StudioApp:
    def __init__(
        self,
        root: Path,
        policy: dict[str, Any] | None = None,
        sessions: SessionManager | None = None,
        jobs: JobRunner | None = None,
        assistant: StudioAssistant | None = None,
        projects_root: Path | None = None,
        secure_cookie: bool = False,
    ) -> None:
        self.root = root
        self.policy = policy or load_policy(root)
        store = UserStore(root / self.policy["users"]["file"], self.policy)
        self.sessions = sessions or SessionManager(store, self.policy)
        self.jobs = jobs or JobRunner(root, self.policy)
        self.assistant = assistant or StudioAssistant(root, self.policy)
        self.projects_root = projects_root or journeys.projects_root(self.policy)
        self.secure_cookie = secure_cookie

    # --- helpers --------------------------------------------------------------------
    def _json(self, status: int, payload: Any, extra: dict[str, str] | None = None) -> Response:
        headers = {**SECURITY_HEADERS, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", **(extra or {})}
        return Response(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers)

    def _error(self, status: int, message: str) -> Response:
        return self._json(status, {"error": message})

    def _cookie(self, token: str, max_age: int) -> str:
        secure = "; Secure" if self.secure_cookie else ""
        return f"sid={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}{secure}"

    @staticmethod
    def _token(headers: dict[str, str]) -> str | None:
        for part in headers.get("cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "sid" and value:
                return value
        return None

    def _body(self, headers: dict[str, str], body: bytes) -> dict[str, Any]:
        if len(body) > int(self.policy["server"]["max_body_bytes"]):
            raise ActionError("request too large")
        if not headers.get("content-type", "").startswith("application/json"):
            raise ActionError("content-type must be application/json")
        data = json.loads(body.decode("utf-8") or "{}")
        if not isinstance(data, dict):
            raise ActionError("JSON object expected")
        return data

    def _project(self, name: str) -> Path:
        path = journeys.project_path(self.projects_root, name)
        if not (path / "config" / "project_universe.json").exists():
            raise LookupError(name)
        return path

    # --- dispatch ----------------------------------------------------------------------
    def handle(self, method: str, path: str, headers: dict[str, str], body: bytes = b"") -> Response:
        headers = {key.lower(): value for key, value in headers.items()}
        path = path.split("?", 1)[0]
        if method == "GET" and path == "/static/logo.png" and page.LOGO_PATH.is_file():
            return Response(200, page.LOGO_PATH.read_bytes(), {**SECURITY_HEADERS, "Content-Type": "image/png", "Cache-Control": "max-age=86400"})
        if method == "GET" and path in page.ASSETS:
            content_type, content = page.ASSETS[path]
            return Response(200, content.encode("utf-8"), {**SECURITY_HEADERS, "Content-Type": content_type, "Cache-Control": "no-store"})
        if not path.startswith("/api/"):
            return self._error(404, "not found")
        try:
            if method == "POST" and path == "/api/login":
                data = self._body(headers, body)
                session = self.sessions.login(str(data.get("username", "")), str(data.get("password", "")))
                self.jobs.audit(session, "login")
                ttl = int(float(self.policy["server"]["session_ttl_minutes"]) * 60)
                return self._json(200, self._me(session), {"Set-Cookie": self._cookie(session.token, ttl)})
            current = self.sessions.get(self._token(headers))
            if current is None:
                return self._error(401, "login required")
            if method == "POST" and headers.get("x-csrf-token") != current.csrf:
                return self._error(403, "invalid CSRF token")
            return self._route(method, path, headers, body, current)
        except AuthError as error:
            return self._error(401, str(error))
        except (ActionError, ValueError) as error:
            return self._error(400, str(error))
        except LookupError:
            return self._error(404, "not found")

    def _me(self, session: Session) -> dict[str, Any]:
        permissions = sorted(self.sessions.permissions.get(session.role, set()))
        return {"username": session.username, "display_name": session.display_name, "role": session.role, "permissions": permissions, "csrf": session.csrf}

    def _require(self, session: Session, permission: str) -> Response | None:
        if not self.sessions.can(session, permission):
            self.jobs.audit(session, "denied", permission=permission)
            return self._error(403, f"your role ({session.role}) cannot {permission}")
        return None

    def _route(self, method: str, path: str, headers: dict[str, str], body: bytes, session: Session) -> Response:
        if method == "POST" and path == "/api/logout":
            self.sessions.logout(session.token)
            self.jobs.audit(session, "logout")
            return self._json(200, {"ok": True}, {"Set-Cookie": self._cookie("", 0)})
        if method == "GET" and path == "/api/me":
            return self._json(200, self._me(session))
        if method == "GET" and path == "/api/catalog":
            return self._json(200, self._catalog())
        if method == "GET" and path == "/api/overview":
            return self._json(200, self._overview())
        if method == "GET" and path == "/api/jobs":
            recent = sorted(self.jobs.jobs.values(), key=lambda job: job.started_at, reverse=True)[:50]
            return self._json(200, {"jobs": [{key: value for key, value in job.as_dict().items() if key != "output"} for job in recent]})
        if method == "GET" and path == "/api/projects":
            return self._json(200, {"root": str(self.projects_root), "projects": journeys.list_projects(self.projects_root)})
        if method == "POST" and path == "/api/projects":
            return self._create(session, self._body(headers, body))
        if method == "POST" and path == "/api/ask":
            return self._ask(session, self._body(headers, body), "")
        if method == "GET" and path == "/api/audit":
            denied = self._require(session, "audit")
            return denied or self._json(200, {"events": self.jobs.audit_tail()})
        job_match = JOB_ROUTE.match(path)
        if method == "GET" and job_match:
            job = self.jobs.jobs.get(job_match.group(1))
            if job is None:
                raise LookupError(path)
            return self._json(200, job.as_dict())
        match = PROJECT_ROUTE.match(path)
        if not match:
            raise LookupError(path)
        project = self._project(match.group(1))
        if method == "GET" and not match.group(2) and not match.group(4):
            return self._json(200, journeys.journey(project, self.policy))
        if method == "POST" and match.group(4):
            return self._ask(session, self._body(headers, body), journeys.summary_text(journeys.journey(project, self.policy)))
        if method == "POST" and match.group(2):
            return self._action(session, project, match.group(3), self._body(headers, body))
        raise LookupError(path)

    def _overview(self) -> dict[str, Any]:
        """Every project with its journey summary, for the home page and the module pages."""
        projects = []
        for item in journeys.list_projects(self.projects_root):
            state = journeys.journey(self._project(item["name"]), self.policy)
            projects.append(
                {
                    "name": item["name"],
                    "label": state["label"],
                    "modules": state["modules"],
                    "progress": state["progress"],
                    "next_stage": state["next_stage"],
                    "stages": {stage["id"]: stage["status"] for stage in state["stages"]},
                }
            )
        stages = [{"id": stage["id"], "label": stage["label"], "module": stage.get("module")} for stage in self.policy["journey"]]
        running = sum(job.status == "running" for job in self.jobs.jobs.values())
        return {"projects": projects, "stages": stages, "running_jobs": running}

    def _catalog(self) -> dict[str, Any]:
        presets = [{"id": item["id"], "label": item["label"], "modules": item.get("modules", [])} for item in registry.universes(self.root)]
        modules = [{key: item[key] for key in ("id", "label", "order", "description")} for item in registry.modules(self.root)]
        return {"modules": modules, "presets": presets, "risk_levels": self.policy["briefing"]["risk_levels"]}

    def _create(self, session: Session, data: dict[str, Any]) -> Response:
        denied = self._require(session, "create_project")
        if denied:
            return denied
        briefing = {key: str(value).strip() for key, value in data.items() if isinstance(value, str)}
        if isinstance(data.get("modules"), list):
            briefing["modules"] = ",".join(str(item) for item in data["modules"])
        argv = self.jobs.create_argv(briefing, self.projects_root)
        if (self.projects_root / briefing["name"]).exists():
            raise ActionError(f"project {briefing['name']} already exists")
        job = self.jobs.start(session, "create_project", briefing["name"], argv, self.root)
        return self._json(202, job.as_dict())

    def _action(self, session: Session, project: Path, action: str, data: dict[str, Any]) -> Response:
        spec = self.policy["actions"].get(action)
        if spec is None:
            raise LookupError(action)
        denied = self._require(session, spec["permission"])
        if denied:
            return denied
        raw = data.get("params")
        params: dict[str, Any] = raw if isinstance(raw, dict) else {}
        argv = self.jobs.action_argv(action, project, {str(k): str(v) for k, v in params.items()}, session)
        job = self.jobs.start(session, action, project.name, argv, project)
        return self._json(202, job.as_dict())

    def _ask(self, session: Session, data: dict[str, Any], summary: str) -> Response:
        denied = self._require(session, "ask")
        if denied:
            return denied
        answer = self.assistant.ask(str(data.get("question", "")), summary)
        self.jobs.audit(session, "ask", status=answer["status"], model=answer.get("model"), estimated_cost_usd=answer.get("estimated_cost_usd"))
        return self._json(200, answer)
