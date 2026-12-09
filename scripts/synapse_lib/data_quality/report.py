"""Data quality outputs: catalog, JSON/Markdown report and a data contract draft.

Reports carry statistics and issues only - never row values. The contract draft
follows the shape of the data contract used by the factory and must be reviewed
by the data owner before it becomes a contract.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SEVERITY_ORDER = ["critical", "high", "medium", "low"]


def write_outputs(report: dict[str, Any], root: Path, reports_dir: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = root / reports_dir / report["source"] / stamp
    target.mkdir(parents=True, exist_ok=True)
    (target / "catalog.json").write_text(json.dumps(report["catalog"], indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    (target / "quality_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    (target / "quality_report.md").write_text(render_markdown(report), encoding="utf-8")
    (target / "data_contract_draft.yaml").write_text(render_contract(report), encoding="utf-8")
    return target


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        f"# Qualidade de dados - {report['source']} ({report['engine']})",
        "",
        f"- Gerado em: {report['generated_at']}",
        f"- Tabelas: {summary['tables']} | Nota media: {summary['average_score']}",
        f"- Problemas criticos: {summary['critical_issues']} | altos: {summary['high_issues']}",
        f"- Tabelas que pedem atencao: {', '.join(summary['tables_needing_attention']) or 'nenhuma'}",
        "",
        "| Tabela | Linhas | Nota | Faixa | Problemas |",
        "|--------|--------|------|-------|-----------|",
    ]
    for table in report["tables"]:
        lines.append(f"| {table['table']} | {table['row_count']} | {table['score']:.0f} | {table['band']} | {len(table['issues'])} |")
    for table in report["tables"]:
        if not table["issues"]:
            continue
        lines += ["", f"## {table['table']}", ""]
        if table["sample_truncated"]:
            lines.append(f"> Verificacoes de distribuicao usaram amostra de {table['sample_rows']} linhas.")
            lines.append("")
        lines += ["| Severidade | Dimensao | Coluna | Problema | Acao sugerida |", "|---|---|---|---|---|"]
        for issue in table["issues"]:
            lines.append(f"| {issue['severity']} | {issue['dimension']} | {issue['column'] or '-'} | {issue['detail']} | {issue['action']} |")
    lines += ["", "Relatorio sem valores de linha; colunas sensiveis aparecem mascaradas.", ""]
    return "\n".join(lines)


def render_contract(report: dict[str, Any]) -> str:
    lines = [
        "# Rascunho gerado pelo QA de dados: revisar com o dono dos dados antes de usar como contrato.",
        "version: 1",
        "dataset:",
        f"  name: {report['source']}",
        "  owner: <confirmar com o usuario>",
        "  refresh_policy: <confirmar com o usuario>",
        "tables:",
    ]
    for table in report["tables"]:
        lines.append(f"  - name: {table['table']}")
        lines.append(f"    observed_rows: {table['row_count']}")
        lines.append("    columns:")
        for name, stats in table["columns"].items():
            if name.startswith("__"):
                continue
            null_rate = stats.get("null_rate")
            lines.append(f"      - name: {name}")
            lines.append(f"        type: {stats.get('type') or stats.get('kind')}")
            lines.append(f"        nullable: {str(bool(null_rate)).lower()}")
            if stats.get("sensitive"):
                lines.append("        sensitive: true")
            if null_rate is not None:
                lines.append(f"        max_null_rate: {round(max(null_rate * 1.1, null_rate), 4)}")
    lines += [
        "validation:",
        "  required:",
        "    - schema",
        "    - null_rate",
        "    - duplicate_rate",
        "    - referential_integrity",
        "    - freshness",
    ]
    return "\n".join(lines) + "\n"
