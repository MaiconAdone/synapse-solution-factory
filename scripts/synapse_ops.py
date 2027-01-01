"""Continuous data operation (config/operations_policy.json).

    python scripts/synapse_ops.py init                       # config/operations.json a partir do template
    python scripts/synapse_ops.py run [--source <id> ...]    # QA de dados + comparacao + alertas (somente leitura na fonte)
                                                            # e, com previsao aprovada, previsto x realizado quando o periodo fecha
    python scripts/synapse_ops.py status                     # ultima execucao
    python scripts/synapse_ops.py alerts [--last 20]         # alertas recentes
    python scripts/synapse_ops.py schedule [--frequency DAILY --time 06:00]   # mostra o comando; voce cria a tarefa
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.improvement_loop import ImprovementLoop  # noqa: E402
from scripts.synapse_lib.operations import DataOpsMonitor, follow_up, load_policy, schedule_commands  # noqa: E402


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def project_config(policy: dict[str, Any]) -> dict[str, Any]:
    path = ROOT / policy["project_file"]
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


def configured_sources(config: dict[str, Any]) -> list[str]:
    if config.get("sources"):
        return list(config["sources"])
    path = ROOT / "config" / "data_sources.json"
    if not path.exists():
        return []
    return [source["id"] for source in json.loads(path.read_text(encoding="utf-8-sig")).get("sources", [])]


def profile_source(source: str) -> dict[str, Any]:
    from scripts.synapse_lib.connectors import open_connector  # noqa: PLC0415
    from scripts.synapse_lib.data_quality import DataQualityProfiler, write_outputs  # noqa: PLC0415
    from scripts.synapse_lib.data_quality import load_policy as load_quality_policy  # noqa: PLC0415

    quality_policy = load_quality_policy(ROOT)
    connector = open_connector(ROOT, source, actor="operations")
    try:
        report = DataQualityProfiler(connector, ROOT, policy=quality_policy).profile_source()
    finally:
        connector.close()
    write_outputs(report, ROOT, quality_policy["outputs"]["reports_dir"])  # also feeds synapse_data.py recommend
    return report


def check_drift(pair: dict[str, Any]) -> dict[str, Any]:
    from scripts.synapse_lib.drift import DriftMonitor  # noqa: PLC0415

    reference = pair["reference"]
    if reference.startswith("dataset:"):
        from scripts.synapse_lib.data_layers import DatasetStore  # noqa: PLC0415

        reference = DatasetStore(ROOT).data_path("curated", reference.split(":", 1)[1]).relative_to(ROOT).as_posix()
    report: dict[str, Any] = DriftMonitor(ROOT, capture=ImprovementLoop(ROOT).capture).check(reference, pair["current"], pair.get("features"), None, None)
    return report


def refresh_series(dataset: str) -> str | None:
    """Publish the approved warehouse again and name the series per period it wrote; None when this series is not from the warehouse."""
    from scripts.synapse_lib.data_engineering import load_policy as load_de_policy, load_model, load_target  # noqa: PLC0415
    from scripts.synapse_lib.data_engineering.lake import open_target  # noqa: PLC0415
    from scripts.synapse_lib.data_engineering.serving import serve  # noqa: PLC0415

    if not (ROOT / "config" / "data_engineering_policy.json").exists():
        return None
    policy = load_de_policy(ROOT)
    for path in sorted((ROOT / policy["outputs"]["served"]).glob("*.json")):
        receipt = json.loads(path.read_text(encoding="utf-8"))
        if not dataset.startswith(f"{receipt['dataset'][:52]}_por_"):
            continue
        if (ROOT / policy["outputs"].get("halt", "artifacts/data_engineering/HALT")).exists():
            raise ValueError("data engineering is halted (synapse_de.py resume)")
        model = load_model(ROOT, policy, receipt["project"])
        target = open_target(load_target(ROOT, model["target"], policy), ROOT, model["project"], receipt["env"], policy, dict(os.environ))
        try:
            return serve(ROOT, policy, model, target, receipt["dataset"])["periods"].get("dataset")
        finally:
            target.close()
    return None


def render_dashboard() -> None:
    """Only a dashboard the business owner already approved is drawn again."""
    from scripts.synapse_lib.analytics import AnalyticsProject  # noqa: PLC0415

    project = AnalyticsProject(ROOT)
    if not project.approved():
        raise ValueError("the dashboard waits for the business owner's approval")
    project.render()


def forecast_step(trigger: str, policy: dict[str, Any]) -> dict[str, Any] | None:
    if trigger not in policy.get("forecast_followup", {}).get("triggers", []) or not (ROOT / "ml" / "model_spec.json").exists():
        return None
    try:
        return follow_up(ROOT, refresh_series, render_dashboard if (ROOT / "analytics" / "dashboard.json").exists() else None)
    except Exception as error:  # noqa: BLE001 - the data QA goes on
        return {"status": "failed", "new_alerts": [{"kind": "forecast_followup_failed", "period": "", "detail": str(error) if isinstance(error, ValueError) else type(error).__name__}]}


def run(sources: list[str] | None, trigger: str) -> dict[str, Any]:
    policy = load_policy(ROOT)
    config = project_config(policy)
    selected = sources or configured_sources(config)
    pairs = [pair for pair in config.get("drift_pairs", []) if pair.get("enabled", True) and "<" not in pair.get("reference", "<")]
    monitor = DataOpsMonitor(ROOT, profile_source, policy, capture=ImprovementLoop(ROOT).capture, drift=check_drift)
    return monitor.run(selected, pairs, trigger=trigger, forecast=forecast_step(trigger, policy))


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse continuous data operation.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    runner = sub.add_parser("run")
    runner.add_argument("--source", action="append")
    runner.add_argument("--trigger", default="manual", choices=("manual", "on_load", "ci", "scheduled"))
    sub.add_parser("status")
    alerts = sub.add_parser("alerts")
    alerts.add_argument("--last", type=int, default=20)
    schedule = sub.add_parser("schedule")
    schedule.add_argument("--frequency")
    schedule.add_argument("--time")
    args = parser.parse_args()
    policy = load_policy(ROOT)
    if args.command == "init":
        target = ROOT / policy["project_file"]
        if target.exists():
            _print({"created": False, "path": policy["project_file"], "note": "already exists"})
            return 0
        shutil.copyfile(ROOT / policy["project_template"], target)
        _print({"created": True, "path": policy["project_file"], "next": "liste as fontes e os pares de drift; confirme a frequencia no chat"})
        return 0
    if args.command == "run":
        status = run(args.source, args.trigger)
        _print(status)
        return 0 if status["passed"] else 1
    if args.command == "status":
        path = ROOT / policy["outputs"]["status"]
        _print(json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"status": "no runs yet"})
        return 0
    if args.command == "alerts":
        path = ROOT / policy["outputs"]["alerts"]
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        _print([json.loads(line) for line in lines[-args.last:] if line.strip()])
        return 0
    config = project_config(policy).get("schedule", {})
    try:
        _print(schedule_commands(ROOT, ROOT.name, policy, args.frequency or config.get("frequency"), args.time or config.get("time")))
    except ValueError as error:
        _print({"ok": False, "error": str(error)})
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
