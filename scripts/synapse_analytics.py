"""Analysis and visualization command line (config/analytics_policy.json).

    python scripts/synapse_analytics.py init        # rascunho de kpis.json e dashboard.json com as colunas reais da camada curada
    python scripts/synapse_analytics.py kpis        # KPIs da camada curada, reconciliados com SQL
    python scripts/synapse_analytics.py validate    # KPIs + regras de design + atualidade (grava artifacts/analytics/validation.json)
    python scripts/synapse_analytics.py confirm --approver "<dono do negocio>"   # aprova KPIs e painel (versao atual)
    python scripts/synapse_analytics.py dashboard   # artifacts/analytics/dashboard.html (HTML local, sem internet)
    python scripts/synapse_analytics.py powerbi     # artifacts/analytics/powerbi/ (dados, modelo, DAX, valores esperados)
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.analytics import AnalyticsError, AnalyticsProject, format_value, load_policy  # noqa: E402
from scripts.synapse_lib.data_layers import DataLayerError  # noqa: E402


def _print(payload) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse analysis and visualization.")
    parser.add_argument("command", choices=("init", "kpis", "validate", "confirm", "dashboard", "powerbi"))
    parser.add_argument("--approver", default="", help="confirm: business owner who approves KPIs and dashboard")
    args = parser.parse_args()
    policy = load_policy(ROOT)
    try:
        if args.command == "init":
            from scripts.synapse_lib.analytics.drafts import write_draft  # noqa: PLC0415

            draft = write_draft(ROOT, policy)
            created = []
            for key in ("kpis", "dashboard"):
                target = ROOT / policy["project_files"][key]
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(ROOT / policy["project_files"][f"{key}_template"], target)
                    created.append(policy["project_files"][key])
            from scripts.synapse_lib.analytics.ml_segments import merge  # noqa: PLC0415

            _print({"draft": draft, "created": created, "from_ml_segments": merge(ROOT, policy),
                    "next": "confirme com o dono do negocio: soma ou media de cada KPI, titulos dos graficos e metas; depois validate"})
            return 0
        project = AnalyticsProject(ROOT, policy)
        if args.command == "kpis":
            result = project.run()
            _print([{**k, "formatted": format_value(k["value"], k["format"])} for k in result["all_kpis"]])
            return 0 if all(k["reconciled"] for k in result["all_kpis"]) else 1
        if args.command == "validate":
            problems = project.problems()
            if problems:
                evidence = project.write_problems(problems)
                _print({"passed": False, "problems": problems, "evidence": evidence.relative_to(ROOT).as_posix()})
                return 1
            result = project.run()
            evidence = project.write_validation(result)
            _print({"passed": result["passed"], "unreconciled": [k["id"] for k in result["all_kpis"] if not k["reconciled"]],
                    "design_issues": result["design_issues"], "freshness": result["freshness"],
                    "evidence": evidence.relative_to(ROOT).as_posix(), "approved": project.approved()})
            return 0 if result["passed"] else 1
        if args.command == "confirm":
            record = project.confirm(args.approver)
            _print({"confirmed": record, "next": "gere o painel (dashboard) e o kit Power BI (powerbi)"})
            return 0
        if args.command == "dashboard":
            path = project.render()
            _print({"dashboard": str(path.relative_to(ROOT)), "open": "abra o arquivo no navegador (funciona sem internet)",
                    "approved": project.approved()})
            return 0
        files = project.export_powerbi()
        _print({"powerbi_kit": policy["outputs"]["powerbi_kit"], "files": files})
        return 0
    except (AnalyticsError, DataLayerError) as error:
        _print({"ok": False, "error": str(error)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
