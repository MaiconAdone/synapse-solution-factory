"""Team accounts, sessions and permissions for Synapse Studio (standard library only).

Passwords are typed by the person in the CLI and stored as salted PBKDF2-SHA256
hashes in a file kept out of Git; sessions are random tokens held in memory.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")


class AuthError(ValueError):
    pass


@dataclass
class Session:
    token: str
    csrf: str
    username: str
    display_name: str
    role: str
    expires_at: float


def hash_password(password: str, iterations: int, salt: bytes | None = None) -> dict[str, Any]:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return {"salt": salt.hex(), "hash": digest.hex(), "iterations": iterations}


def verify_password(password: str, record: dict[str, Any]) -> bool:
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(record["salt"]), int(record["iterations"]))
    return hmac.compare_digest(digest.hex(), record["hash"])


class UserStore:
    """config/studio_users.json: accounts with role and salted hash."""

    def __init__(self, path: Path, policy: dict[str, Any]) -> None:
        self.path = path
        self.policy = policy
        self.roles = set(policy["roles"])
        self._lock = threading.Lock()

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"schema": "synapse-studio-users.v1", "users": []}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def list(self) -> list[dict[str, Any]]:
        return [
            {key: user[key] for key in ("username", "display_name", "role", "disabled", "created_at")}
            for user in self._read()["users"]
        ]

    def get(self, username: str) -> dict[str, Any] | None:
        return next((user for user in self._read()["users"] if user["username"] == username), None)

    def add(self, username: str, display_name: str, role: str, password: str) -> dict[str, Any]:
        username = username.strip().lower()
        if not USERNAME.match(username):
            raise AuthError("username: 2-32 chars, letters, digits, dot, dash or underscore")
        if role not in self.roles:
            raise AuthError(f"role must be one of {sorted(self.roles)}")
        if not display_name.strip():
            raise AuthError("display name is required (it signs approvals)")
        if len(password) < int(self.policy["users"]["password_min_length"]):
            raise AuthError(f"password needs at least {self.policy['users']['password_min_length']} characters")
        with self._lock:
            data = self._read()
            if any(user["username"] == username for user in data["users"]):
                raise AuthError(f"user {username} already exists")
            user = {
                "username": username,
                "display_name": display_name.strip(),
                "role": role,
                "disabled": False,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                **hash_password(password, int(self.policy["users"]["iterations"])),
            }
            data["users"].append(user)
            self._write(data)
        return {key: user[key] for key in ("username", "display_name", "role")}

    def set_disabled(self, username: str, disabled: bool) -> None:
        with self._lock:
            data = self._read()
            user = next((item for item in data["users"] if item["username"] == username), None)
            if user is None:
                raise AuthError(f"unknown user {username}")
            user["disabled"] = disabled
            self._write(data)


class SessionManager:
    """Login with lockout after repeated failures; sessions expire."""

    def __init__(self, store: UserStore, policy: dict[str, Any], clock: Callable[[], float] = time.time) -> None:
        self.store = store
        self.server = policy["server"]
        self.permissions = {role: set(items) for role, items in policy["roles"].items()}
        self.clock = clock
        self._sessions: dict[str, Session] = {}
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _locked(self, username: str) -> bool:
        window = float(self.server["lockout_minutes"]) * 60
        recent = [moment for moment in self._failures.get(username, []) if self.clock() - moment < window]
        self._failures[username] = recent
        return len(recent) >= int(self.server["max_login_attempts"])

    def login(self, username: str, password: str) -> Session:
        username = (username or "").strip().lower()
        with self._lock:
            if self._locked(username):
                raise AuthError("too many attempts; try again later")
            user = self.store.get(username)
            if not user or user.get("disabled") or not verify_password(password or "", user):
                self._failures.setdefault(username, []).append(self.clock())
                raise AuthError("invalid user or password")
            self._failures.pop(username, None)
            session = Session(
                token=secrets.token_urlsafe(32),
                csrf=secrets.token_urlsafe(24),
                username=username,
                display_name=user["display_name"],
                role=user["role"],
                expires_at=self.clock() + float(self.server["session_ttl_minutes"]) * 60,
            )
            self._sessions[session.token] = session
            return session

    def get(self, token: str | None) -> Session | None:
        if not token:
            return None
        with self._lock:
            session = self._sessions.get(token)
            if session is None:
                return None
            if session.expires_at <= self.clock():
                self._sessions.pop(token, None)
                return None
            user = self.store.get(session.username)
            if not user or user.get("disabled"):
                self._sessions.pop(token, None)
                return None
            return session

    def logout(self, token: str | None) -> None:
        with self._lock:
            self._sessions.pop(token or "", None)

    def can(self, session: Session, permission: str) -> bool:
        return permission in self.permissions.get(session.role, set())
