"""QA workspace of a project (qa/): plan approval, defects, UAT, traceability,
release checks for prod, coverage ratchet and the QA report.

Evidence comes from the existing layers: local CI/CD runs (artifacts/cicd),
data quality reports (artifacts/data_quality), the improvement loop and drift
retraining requests. Records are append-only JSONL. Standard library only.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.qa.plan import build_plan, normalize_risk, render_plan, uat_required


class QaError(ValueError):
    pass


def load_policy(root: Path) -> dict[str, Any]:
    path = root / "config" / "qa_policy.json"
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / "config" / "qa_policy.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _append(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


class QaWorkspace:
    def __init__(self, root: Path, policy: dict[str, Any] | None = None) -> None:
        self.root = root.resolve()
        self.policy = policy or load_policy(self.root)
        self.dir = self.root / "qa"
        self.defects_path = self.root / self.policy["defects"]["path"]
        self.uat_path = self.root / self.policy["uat"]["path"]

    # --- plan -----------------------------------------------------------------------------
    def analysis(self) -> dict[str, Any]:
        path = self.root / "config" / "business_solution_analysis.json"
        if not path.exists():
            raise QaError("config/business_solution_analysis.json not found; run the business solution analyzer first")
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def plan(self) -> dict[str, Any] | None:
        path = self.dir / "qa_plan.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def generate_plan(self, force: bool = False) -> dict[str, Any]:
        current = self.plan()
        if current and current["status"] == "confirmed" and not force:
            raise QaError("the QA plan is confirmed; use --force to draft a new one from the ADR")
        plan = build_plan(self.analysis(), self.root, self.policy)
        self._save_plan(plan)
        return plan

    def approve_plan(self, approver: str) -> dict[str, Any]:
        if not approver.strip():
            raise QaError("a named approver is required")
        plan = self.plan()
        if plan is None:
            raise QaError("no QA plan yet; run: python scripts/synapse_qa.py plan")
        plan.update({"status": "confirmed", "approved_by": approver, "approved_at": _now()})
        for criterion in plan["acceptance_criteria"]:
            if criterion["status"] == "draft":
                criterion["status"] = "confirmed"
        self._save_plan(plan)
        return plan

    def _save_plan(self, plan: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "qa_plan.json").write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
        (self.dir / "qa_plan.md").write_text(render_plan(plan), encoding="utf-8")

    # --- defects --------------------------------------------------------------------------
    def defects(self) -> dict[str, dict[str, Any]]:
        state: dict[str, dict[str, Any]] = {}
        for event in _read_jsonl(self.defects_path):
            state.setdefault(event["id"], {}).update({key: value for key, value in event.items() if value is not None})
        return state

    def add_defect(self, title: str, severity: str, origin: str, description: str = "", source_key: str | None = None, links: list[str] | None = None) -> dict[str, Any]:
        rules = self.policy["defects"]
        if severity not in rules["severities"]:
            raise QaError(f"severity must be one of {rules['severities']}")
        if origin not in rules["origins"]:
            raise QaError(f"origin must be one of {rules['origins']}")
        existing = self.defects()
        if source_key and any(item.get("source_key") == source_key and item["status"] != "closed" for item in existing.values()):
            return next(item for item in existing.values() if item.get("source_key") == source_key)
        record = {
            "id": f"DEF-{len(existing) + 1:04d}", "event": "created", "at": _now(), "title": title, "severity": severity,
            "origin": origin, "description": description, "status": "open", "source_key": source_key, "links": links or [],
        }
        _append(self.defects_path, record)
        return record

    def move_defect(self, defect_id: str, status: str, actor: str, regression_case: str | None = None, reason: str | None = None) -> dict[str, Any]:
        defects = self.defects()
        if defect_id not in defects:
            raise QaError(f"unknown defect {defect_id}")
        current = defects[defect_id]["status"]
        allowed = self.policy["defects"]["lifecycle"].get(current, [])
        if status not in allowed:
            raise QaError(f"{defect_id}: {current} -> {status} not allowed (allowed: {allowed})")
        if not actor.strip():
            raise QaError("a named actor is required")
        if status == "verified" and not (regression_case or defects[defect_id].get("regression_case")):
            raise QaError("verified requires a regression_case (test or eval case that now passes)")
        if status == "wont_fix" and not reason:
            raise QaError("wont_fix requires a reason")
        record = {"id": defect_id, "event": "status", "at": _now(), "status": status, "actor": actor, "regression_case": regression_case, "reason": reason}
        _append(self.defects_path, record)
        return self.defects()[defect_id]

    def open_defects(self, severity: str | None = None) -> list[dict[str, Any]]:
        closed = {"closed", "verified", "wont_fix"}
        return [d for d in self.defects().values() if d["status"] not in closed and (severity is None or d["severity"] == severity)]

    def sync(self) -> list[dict[str, Any]]:
        """Open defects for new critical/high data quality issues, improvement-loop reviews and drift requests."""
        created = []
        reports = sorted((self.root / "artifacts" / "data_quality").glob("*/*/quality_report.json"))
        latest: dict[str, Path] = {}
        for path in reports:
            latest[path.parents[1].name] = path
        for source, path in latest.items():
            report = json.loads(path.read_text(encoding="utf-8"))
            for table in report["tables"]:
                for issue in table["issues"]:
                    if issue["severity"] in {"critical", "high"}:
                        key = f"dq:{source}:{table['table']}:{issue['code']}:{issue['column']}"
                        title = f"[{source}] {table['table']}.{issue['column'] or '*'}: {issue['code']}"
                        created.append(self.add_defect(title, issue["severity"], "data_quality", issue["detail"], key))
        for review in _read_jsonl(self.root / "evals" / "teacher_review_cases.jsonl"):
            if review.get("status") == "quarantined_pending_review":
                created.append(self.add_defect(f"Falha capturada: {review.get('outcome')} ({review.get('agent_id')})", "medium", "guardrail", ", ".join(review.get("findings", [])), f"loop:{review['id']}"))
        for request in _read_jsonl(self.root / "artifacts" / "cicd" / "retraining_requests.jsonl"):
            if request.get("status") == "pending_human_approval":
                created.append(self.add_defect(f"Drift em {', '.join(request.get('drifted_features', []))}", "high", "drift", f"max PSI {request.get('max_psi')}", f"drift:{request['request_id']}"))
        return created

    # --- UAT ------------------------------------------------------------------------------
    def record_uat(self, version: str, approver: str, decision: str, notes: str = "") -> dict[str, Any]:
        if decision not in {"accepted", "rejected"}:
            raise QaError("decision must be accepted or rejected")
        if not approver.strip() or not version.strip():
            raise QaError("version and a named approver are required")
        record = {"version": version, "approver": approver, "decision": decision, "notes": notes, "at": _now()}
        _append(self.uat_path, record)
        if decision == "rejected":
            self.add_defect(f"UAT rejeitado na versao {version}", "high", "uat", notes, f"uat:{version}:{record['at']}")
        return record

    def uat_status(self, version: str) -> str | None:
        records = [item for item in _read_jsonl(self.uat_path) if item["version"] == version]
        return records[-1]["decision"] if records else None

    def risk(self) -> str:
        try:
            context = self.analysis().get("dialog_context", {})
        except QaError:
            return "unknown"
        return normalize_risk(context.get("risk_level"), self.policy)

    def release_checks(self, version: str) -> dict[str, bool]:
        needs_uat = uat_required(self.risk(), self.policy)
        checks = {"no_open_critical_defects": not self.open_defects("critical")}
        if needs_uat:
            checks["uat_accepted"] = self.uat_status(version) == "accepted"
        return checks

    # --- traceability -----------------------------------------------------------------------
    def _latest_ci(self) -> dict[str, Any] | None:
        runs = [run for run in _read_jsonl(self.root / "artifacts" / "cicd" / "runs.jsonl") if run.get("kind") == "ci"]
        return runs[-1] if runs else None

    def _resolve(self, reference: str, ci: dict[str, Any] | None, version: str | None) -> str:
        kind, _, target = reference.partition(":")
        if kind == "eval":
            if not ci:
                return "not_run"
            step = next((s for s in ci["steps"] if s["id"] == "evals"), None)
            if not step or step["status"] == "skipped":
                return "not_run"
            if target in step["detail"].get("failed", []):
                return "failing"
            return "passing" if target in step["detail"].get("modes", []) else "not_run"
        if kind == "test":
            path = self.root / target.split("::")[0]
            if not path.exists():
                return "missing"
            if "::" in target and f"def {target.split('::')[1]}" not in path.read_text(encoding="utf-8-sig"):
                return "missing"
            tests = next((s for s in (ci or {}).get("steps", []) if s["id"] == "tests"), None)
            return "not_run" if not tests or tests["status"] == "skipped" else "passing" if tests["status"] == "passed" else "failing"
        if kind == "data_quality":
            reports = sorted((self.root / "artifacts" / "data_quality" / target).glob("*/quality_report.json"))
            if not reports:
                return "not_run"
            return "passing" if json.loads(reports[-1].read_text(encoding="utf-8"))["summary"]["critical_issues"] == 0 else "failing"
        if reference == "uat":
            status = self.uat_status(version) if version else None
            return "passing" if status == "accepted" else "failing" if status == "rejected" else "not_run"
        if kind == "manual":
            return "manual"
        return "unknown"

    def trace(self, version: str | None = None) -> dict[str, Any]:
        plan = self.plan()
        if plan is None:
            raise QaError("no QA plan yet; run: python scripts/synapse_qa.py plan")
        ci = self._latest_ci()
        rows = []
        for criterion in plan["acceptance_criteria"]:
            if criterion["status"] == "retired":
                continue
            evidence = {reference: self._resolve(reference, ci, version) for reference in criterion["verified_by"]}
            states = set(evidence.values())
            status = (
                "uncovered" if not evidence else
                "failing" if states & {"failing", "missing"} else
                "passing" if states <= {"passing", "manual"} and "passing" in states else
                "manual" if states == {"manual"} else "not_run"
            )
            rows.append({"id": criterion["id"], "title": criterion["title"], "status": status, "evidence": evidence})
        covered = [row for row in rows if row["status"] == "passing"]
        return {"ci_run": (ci or {}).get("run_id"), "version": version, "criteria": rows, "coverage": len(covered) / len(rows) if rows else 0.0}

    # --- coverage ratchet -------------------------------------------------------------------
    def coverage_gate(self, percent: float) -> dict[str, Any]:
        rules = self.policy["code_quality"]["coverage"]
        baseline_path = self.root / rules["baseline_path"]
        best = json.loads(baseline_path.read_text(encoding="utf-8"))["best"] if baseline_path.exists() else None
        floor = max(float(rules["minimum"]), (best - float(rules["ratchet_tolerance_points"])) if best is not None else 0.0)
        passed = percent >= floor
        if passed and (best is None or percent > best):
            baseline_path.parent.mkdir(parents=True, exist_ok=True)
            baseline_path.write_text(json.dumps({"best": round(percent, 2), "at": _now()}, indent=2), encoding="utf-8")
        return {"percent": round(percent, 2), "floor": round(floor, 2), "best_before": best, "passed": passed}

    # --- report -----------------------------------------------------------------------------
    def report(self, version: str | None = None) -> dict[str, Any]:
        trace = self.trace(version)
        weights = self.policy["score"]["weights"]
        penalties = self.policy["score"]["defect_penalty"]
        ci = self._latest_ci()
        evals = next((s for s in (ci or {}).get("steps", []) if s["id"] == "evals"), None)
        gates = 1.0 if ci and ci.get("passed") else 0.5 if evals and evals["status"] == "passed" else 0.0
        open_defects = self.open_defects()
        defect_score = max(0.0, 100 - sum(penalties[d["severity"]] for d in open_defects)) / 100
        needs_uat = uat_required(self.risk(), self.policy)
        uat = 1.0 if not needs_uat or (version and self.uat_status(version) == "accepted") else 0.0
        score = round(100 * (weights["criteria_coverage"] * trace["coverage"] + weights["qc_gates"] * gates + weights["defects"] * defect_score + weights["uat"] * uat), 1)
        report = {
            "score": score, "version": version, "criteria_coverage": round(trace["coverage"], 3), "qc_gates": gates,
            "open_defects": {severity: sum(1 for d in open_defects if d["severity"] == severity) for severity in penalties},
            "uat_required": needs_uat, "uat_status": self.uat_status(version) if version else None, "traceability": trace,
        }
        reports = self.root / "artifacts" / "qa"
        reports.mkdir(parents=True, exist_ok=True)
        (reports / "traceability.md").write_text(render_traceability(trace), encoding="utf-8")
        (reports / "qa_report.md").write_text(render_report(report), encoding="utf-8")
        return report


def render_traceability(trace: dict[str, Any]) -> str:
    lines = ["# Rastreabilidade", "", f"CI: {trace['ci_run'] or 'nenhum'} | Versao: {trace['version'] or '-'} | Cobertura: {trace['coverage']:.0%}", "",
             "| Criterio | Titulo | Status | Evidencias |", "|---|---|---|---|"]
    for row in trace["criteria"]:
        evidence = "; ".join(f"{ref} = {state}" for ref, state in row["evidence"].items())
        lines.append(f"| {row['id']} | {row['title']} | {row['status']} | {evidence} |")
    return "\n".join(lines) + "\n"


def render_report(report: dict[str, Any]) -> str:
    defects = ", ".join(f"{severity}: {count}" for severity, count in report["open_defects"].items())
    return "\n".join([
        "# Relatorio de QA",
        "",
        f"- Nota QA: {report['score']}",
        f"- Cobertura dos criterios de aceite: {report['criteria_coverage']:.0%}",
        f"- Gates de QC no ultimo CI: {report['qc_gates']}",
        f"- Defeitos abertos: {defects}",
        f"- UAT: {'obrigatorio' if report['uat_required'] else 'opcional'} ({report['uat_status'] or 'sem registro'})",
        "",
        "Detalhes em artifacts/qa/traceability.md.",
        "",
    ])
