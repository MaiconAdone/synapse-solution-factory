"""Morning one-pager: what ran, what failed, what needs the user. Printed schedule, never created."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.data_engineering.structure_watch import review_model


def _jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def morning_report(root: Path, policy: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=1)).isoformat()
    outputs = policy["outputs"]
    runs = [r for r in _jsonl(root / outputs["runs"]) if r.get("finished", "") >= since]
    validations = [v for v in _jsonl(root / outputs["dir"] / "validations.jsonl") if v.get("validated_at", "") >= since]
    rejections = [r for r in _jsonl(root / outputs["rejections"]) if r.get("at", "") >= since]
    halt_path = root / outputs["halt"]
    halt = json.loads(halt_path.read_text(encoding="utf-8")) if halt_path.exists() else None
    ops_path = root / "artifacts" / "operations" / "status.json"
    ops = json.loads(ops_path.read_text(encoding="utf-8")) if ops_path.exists() else None
    models_dir = root / policy["project_files"]["models_dir"]
    drafts_note: list[str] = []
    drafts = sorted(p.stem for p in models_dir.glob("*.json") if json.loads(p.read_text(encoding="utf-8")).get("status") != "confirmed") if models_dir.exists() else []
    for path in sorted(models_dir.glob("*.json")) if models_dir.exists() else []:
        changes = review_model(root / "artifacts" / "data_quality", json.loads(path.read_text(encoding="utf-8")))
        found = [*changes["breaking"], *changes["review"]]
        if found:
            drafts_note.append(f"a fonte do modelo {path.stem} mudou: {'; '.join(found[:5])}")
    passed_dev = sorted({v["run_id"] for v in validations if v.get("env") == "dev" and v.get("passed")})
    decisions = [f"confirm model {name} (grain, dimensions, pruning)" for name in drafts] + drafts_note
    if passed_dev:
        decisions.append(f"{len(passed_dev)} dev run(s) passed the 12 gates: promote to staging?")
    if halt:
        decisions.append(f"halt active since {halt['at']} by {halt['by']}: resume needs a named approver")
    alerts = [a for a in (ops or {}).get("alerts", []) if a.get("severity") in {"critical", "high"}]
    lines = [
        f"# Relatorio matinal - {now.date().isoformat()}", "",
        f"- Parada global: {'ATIVA (' + halt['reason'] + ')' if halt else 'desligada'}",
        f"- Execucoes nas ultimas 24 h: {len(runs)} ({sum(1 for r in runs if r.get('status') == 'built')} construidas, "
        f"{sum(1 for r in runs if r.get('status') != 'built')} paradas ou com falha)",
        f"- Validacoes: {sum(1 for v in validations if v.get('passed'))} aprovadas nos 12 portoes, {sum(1 for v in validations if not v.get('passed'))} reprovadas",
        f"- Rejeicoes registradas: {len(rejections)}",
        f"- Alertas graves da operacao continua: {len(alerts)}", "",
        "## Precisa de voce", "", *([f"- {item}" for item in decisions] or ["- nada pendente"]), "",
        "## Rejeicoes", "", *([f"- {r['env']} {r['run_id']}: {r['gate']} - {r['detail']}" for r in rejections[-10:]] or ["- nenhuma"]), "",
    ]
    out_dir = root / policy["morning_report"]["dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{now.date().isoformat()}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return {"path": path.relative_to(root).as_posix(), "decisions": decisions, "runs": len(runs), "rejections": len(rejections), "halt": bool(halt), "alerts": len(alerts)}


def schedule_command(root: Path, policy: dict[str, Any], python: str | None = None) -> dict[str, str]:
    settings = policy["morning_report"]
    interpreter = python or sys.executable
    task = f"{settings['task_prefix']} - {root.name}"
    hour, minute = settings["time"].split(":")
    action = f'\\"{interpreter}\\" \\"{root / "scripts" / "synapse_de.py"}\\" morning'
    return {
        "task_name": task,
        "windows": f'schtasks /Create /TN "{task}" /TR "{action}" /SC DAILY /ST {settings["time"]} /F',
        "cron": f'{int(minute)} {int(hour)} * * * cd "{root.as_posix()}" && "{interpreter}" scripts/synapse_de.py morning',
        "note": "Run the command yourself to create the task; Synapse never creates scheduled tasks on its own.",
    }
