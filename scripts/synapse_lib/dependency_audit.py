"""Known-vulnerability check of the Python libraries (config/cicd_policy.json, ``dependency_audit``).

Runs pip-audit twice: on the installed environment (transitive libraries included) and on the pinned
requirements files (optional groups that may not be installed here). Only library names and versions
leave the computer. A vulnerability that already has a fixed version blocks; one without a fix is a
warning; an accepted risk needs a reason, a named approver and an expiry date. Without network the
check reports ``skipped`` and never pretends that the libraries are safe.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

NETWORK_MARKERS = ("connectionerror", "connection error", "could not connect", "failed to connect", "max retries", "timed out", "timeout", "getaddrinfo", "name resolution", "proxyerror", "sslerror")


class DependencyAuditError(ValueError):
    pass


def _parse(stdout: str) -> list[dict[str, Any]] | None:
    start = stdout.find("{")
    if start < 0:
        return None
    try:
        payload = json.JSONDecoder().raw_decode(stdout[start:])[0]
    except json.JSONDecodeError:
        return None
    return payload.get("dependencies")


def _ids(vulnerability: dict[str, Any]) -> list[str]:
    """CVE first: the same flaw arrives under several ids."""
    return sorted({vulnerability["id"], *vulnerability.get("aliases", [])}, key=lambda item: (not item.startswith("CVE-"), item))


def _accepted(finding: dict[str, Any], exceptions: list[dict[str, Any]], today: date) -> dict[str, Any] | None:
    for item in exceptions:
        if item["package"].lower() == finding["package"].lower() and item["id"] in finding["ids"] and date.fromisoformat(item["expires"]) >= today:
            return item
    return None


def _check_exceptions(exceptions: list[dict[str, Any]], approvers: list[str]) -> None:
    for item in exceptions:
        missing = [key for key in ("id", "package", "reason", "approver", "expires") if not str(item.get(key, "")).strip()]
        if missing:
            raise DependencyAuditError(f"dependency exception without {', '.join(missing)}")
        if item["approver"] not in approvers:
            raise DependencyAuditError(f"dependency exception {item['id']}: {item['approver']} is not an approver")
        try:
            date.fromisoformat(item["expires"])
        except ValueError as error:
            raise DependencyAuditError(f"dependency exception {item['id']}: expires must be YYYY-MM-DD") from error


def audit(root: Path, policy: dict[str, Any], approvers: list[str], executor: Any, python: str, today: date | None = None) -> dict[str, Any]:
    """Returns status (passed | failed | skipped), the blocking findings, the warnings and the accepted risks."""
    exceptions = policy.get("exceptions", [])
    _check_exceptions(exceptions, approvers)
    files = [name for name in policy["requirements"] if (root / name).exists()]
    base = [python, "-m", "pip_audit", "--format", "json", "--desc", "off", "--progress-spinner", "off", "--timeout", str(policy.get("timeout_seconds", 15))]
    commands = {"environment": [*base, "--local", "--skip-editable"]}
    if files:
        commands["requirements"] = [*base, "--no-deps", "--disable-pip", *(part for name in files for part in ("-r", name))]
    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    checked = 0
    for source, command in commands.items():
        result = executor.run(command, root)
        dependencies = _parse(result.stdout)
        if dependencies is None:
            output = (result.stdout + result.stderr)[-1500:]
            if any(marker in output.lower() for marker in NETWORK_MARKERS):
                return {"status": "skipped", "reason": "no connection to the vulnerability database: libraries NOT checked"}
            hint = None
            if "No module named pip_audit" in output:
                hint = "pip install -r requirements.txt"
            elif "not pinned to an exact version" in output:
                hint = "use exact versions (name==1.2.3) in the requirements files"
            return {"status": "failed", "error": "pip-audit did not return a report", "hint": hint, "output_tail": output}
        checked = max(checked, len(dependencies)) if source == "environment" else checked
        for dependency in dependencies:
            for vulnerability in dependency.get("vulns", []):
                ids = _ids(vulnerability)
                key = (dependency["name"].lower(), dependency["version"], ids[0])
                item = found.setdefault(key, {"package": dependency["name"], "version": dependency["version"], "ids": ids, "fix_versions": [], "found_in": []})
                item["ids"] = _ids({"id": ids[0], "aliases": [*item["ids"], *ids]})
                item["fix_versions"] = sorted({*item["fix_versions"], *vulnerability.get("fix_versions", [])})
                if source not in item["found_in"]:
                    item["found_in"].append(source)
    blocking, warnings, accepted = [], [], []
    for finding in found.values():
        exception = _accepted(finding, exceptions, today or date.today())
        if exception:
            accepted.append({**finding, "approver": exception["approver"], "expires": exception["expires"]})
        elif finding["fix_versions"]:
            blocking.append(finding)
        else:
            warnings.append(finding)
    return {"status": "failed" if blocking else "passed", "libraries_checked": checked, "requirements": files, "blocking": blocking, "warnings": warnings, "accepted": accepted}
