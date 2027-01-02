"""Known-vulnerability check of the libraries: what blocks, what warns, accepted risks and no network."""

import json
from datetime import date
from pathlib import Path

import pytest

from scripts.synapse_lib.cicd import CicdPipeline, CommandResult, render_report
from scripts.synapse_lib.dependency_audit import DependencyAuditError, audit

ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads((ROOT / "config/cicd_policy.json").read_text(encoding="utf-8-sig"))
TODAY = date(2027, 1, 1)
FIXABLE = {"id": "PYSEC-1", "aliases": ["CVE-2026-1"], "fix_versions": ["2.0"]}
UNFIXED = {"id": "GHSA-x", "aliases": [], "fix_versions": []}


class Auditor:
    def __init__(self, vulns=(), stdout=None, stderr="", code=0):
        self.report = json.dumps({"dependencies": [{"name": "Lib", "version": "1.0", "vulns": list(vulns)}, {"name": "ok", "version": "1", "vulns": []}]})
        self.stdout, self.stderr, self.code, self.commands = stdout, stderr, code, []

    def run(self, command, cwd):
        self.commands.append(command)
        return CommandResult(self.code, self.report if self.stdout is None else self.stdout, self.stderr)


def check(tmp_path, executor, exceptions=()):
    (tmp_path / "requirements.txt").write_text("lib==1.0\n", encoding="utf-8")
    return audit(tmp_path, {**POLICY["dependency_audit"], "exceptions": list(exceptions)}, ["Maicon Adone"], executor, "python", TODAY)


def accepted(**changes):
    return {"id": "CVE-2026-1", "package": "lib", "reason": "function not used", "approver": "Maicon Adone", "expires": "2027-02-01", **changes}


def test_fixable_vulnerability_blocks_and_same_flaw_counts_once(tmp_path):
    other_name = {"id": "CVE-2026-1", "aliases": ["PYSEC-1"], "fix_versions": ["2.1"]}
    executor = Auditor([FIXABLE, other_name])
    result = check(tmp_path, executor)
    assert result["status"] == "failed" and len(result["blocking"]) == 1
    finding = result["blocking"][0]
    assert finding["ids"][0] == "CVE-2026-1" and finding["fix_versions"] == ["2.0", "2.1"]
    assert finding["found_in"] == ["environment", "requirements"] and result["libraries_checked"] == 2
    assert executor.commands[1][-2:] == ["-r", "requirements.txt"]  # missing optional files are left out


def test_vulnerability_without_fix_only_warns(tmp_path):
    result = check(tmp_path, Auditor([UNFIXED]))
    assert result["status"] == "passed" and len(result["warnings"]) == 1 and not result["blocking"]


def test_accepted_risk_needs_every_field_a_known_approver_and_expires(tmp_path):
    assert check(tmp_path, Auditor([FIXABLE]), [accepted()])["status"] == "passed"
    assert check(tmp_path, Auditor([FIXABLE]), [accepted(expires="2026-12-31")])["status"] == "failed"
    assert check(tmp_path, Auditor([FIXABLE]), [accepted(package="other")])["status"] == "failed"
    for wrong in ({"reason": ""}, {"approver": "Alguem"}, {"expires": "logo"}):
        with pytest.raises(DependencyAuditError):
            check(tmp_path, Auditor([FIXABLE]), [accepted(**wrong)])


def test_no_network_is_not_checked_and_a_broken_tool_fails(tmp_path):
    offline = check(tmp_path, Auditor(stdout="", stderr="requests.exceptions.ConnectionError: Max retries exceeded", code=1))
    assert offline["status"] == "skipped" and "NOT checked" in offline["reason"]
    missing = check(tmp_path, Auditor(stdout="", stderr="python: No module named pip_audit", code=1))
    assert missing["status"] == "failed" and missing["hint"] == "pip install -r requirements.txt"
    loose = check(tmp_path, Auditor(stdout="", stderr="requirement lib is not pinned to an exact version: lib>=1", code=1))
    assert loose["status"] == "failed" and "exact versions" in loose["hint"]


def test_ci_stops_on_a_vulnerable_library_and_the_report_says_which(tmp_path):
    (tmp_path / "requirements.txt").write_text("lib==1.0\n", encoding="utf-8")
    run = CicdPipeline(tmp_path, policy=POLICY, executor=Auditor([FIXABLE]), python="python").run_ci(build=False)
    status = {step["id"]: step["status"] for step in run["steps"]}
    assert not run["passed"] and status["dependencies"] == "failed" and status["tests"] == "skipped"
    assert "Lib 1.0 CVE-2026-1 -> corrigida em 2.0" in render_report(run)


@pytest.mark.parametrize("executor,allowed", [(Auditor(), True), (Auditor([FIXABLE]), False), (Auditor(stdout="", stderr="timed out", code=1), False)])
def test_prod_needs_a_real_check_at_release_time(tmp_path, monkeypatch, executor, allowed):
    policy = {**POLICY, "promotion": {**POLICY["promotion"], "prod": {"from": "build", "requires": ["ci_passed", "named_approver", "dependencies_checked"]}}}
    bundle = tmp_path / "artifacts/builds/v1"
    bundle.mkdir(parents=True)
    (bundle / "build_manifest.json").write_text(json.dumps({"version": "v1", "ci_passed": True, "files": {}, "gates": {}}), encoding="utf-8")
    pipeline = CicdPipeline(tmp_path, policy=policy, executor=executor, python="python")
    monkeypatch.setattr(pipeline, "smoke", lambda env, version: {"passed": True})
    record = pipeline.promote("v1", "prod", "Maicon Adone")
    assert (record["status"] == "promoted") is allowed and record["checks"]["dependencies_checked"] is allowed
