"""Analytics crew: evidence of each step and the specialists' analyses.

Reads only artifacts of the project folder (workdir): curated dataset manifests,
analytics/kpis.json and dashboard.json, the validation record, the approval and
the outputs. Analyses carry aggregated numbers and names - never rows.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from scripts.synapse_lib.analytics.drafts import is_example


def _json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _moment(text: Any) -> float:
    try:
        return datetime.fromisoformat(str(text)).timestamp()
    except ValueError:
        return 0.0


class Workspace:
    """Paths and artifacts of one project folder, using that folder's own policies."""

    def __init__(self, workdir: Path, params: dict[str, str]) -> None:
        self.workdir = workdir
        self.params = params
        policy = _json(workdir / "config" / "analytics_policy.json") or {}
        layers = _json(workdir / "config" / "data_layers_policy.json") or {}
        files = policy.get("project_files", {})
        outputs = policy.get("outputs", {})
        self.policy = policy
        self.kpis_path = workdir / files.get("kpis", "analytics/kpis.json")
        self.dashboard_path = workdir / files.get("dashboard", "analytics/dashboard.json")
        self.validation_path = workdir / outputs.get("validation", "artifacts/analytics/validation.json")
        self.html_path = workdir / outputs.get("dashboard_html", "artifacts/analytics/dashboard.html")
        self.kit_dir = workdir / outputs.get("powerbi_kit", "artifacts/analytics/powerbi")
        self.approval_path = workdir / policy.get("approval", {}).get("file", "analytics/approval.json")
        self.curated_dir = workdir / layers.get("root", "datasets") / "curated"

    # --- artifacts -------------------------------------------------------------------------
    def curated(self) -> list[dict[str, Any]]:
        found = []
        if self.curated_dir.is_dir():
            for folder in sorted(p for p in self.curated_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
                pointer = _json(folder / "current.json") or {}
                manifest = _json(folder / str(pointer.get("version")) / "manifest.json") if pointer.get("version") else None
                if manifest:
                    found.append({"dataset": folder.name, "version": pointer["version"], "rows": manifest.get("rows"),
                                  "columns": manifest.get("columns") or manifest.get("header"), "created_at": manifest.get("created_at")})
        return found

    def specs(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        return _json(self.kpis_path), _json(self.dashboard_path)

    def spec_hash(self) -> str | None:
        """Same hash as AnalyticsProject.spec_hash: approvals and validations are tied to it."""
        kpis, dashboard = self.specs()
        if kpis is None or dashboard is None:
            return None
        docs = [{k: v for k, v in doc.items() if k != "instructions"} for doc in (kpis, dashboard)]
        return hashlib.sha256(json.dumps(docs, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]

    def validation(self) -> dict[str, Any] | None:
        record = _json(self.validation_path)
        if not record or record.get("spec_hash") != self.spec_hash():
            return None
        loaded = self.data_loaded_at()
        return record if loaded is None or _moment(record.get("validated_at")) >= loaded else None

    def data_loaded_at(self) -> float | None:
        """When the newest dataset used by the KPIs and charts was written: older numbers, pages and kits are stale."""
        kpis, dashboard = self.specs()
        used = {item.get("dataset") for item in [*(kpis or {}).get("kpis", []), *(dashboard or {}).get("charts", [])]}
        pointers = (self.curated_dir / str(name) / "current.json" for name in used if name)
        return max((path.stat().st_mtime for path in pointers if path.exists()), default=None)

    def approval(self) -> dict[str, Any] | None:
        record = _json(self.approval_path)
        return record if record and record.get("spec_hash") == self.spec_hash() else None

    def _current(self, path: Path) -> bool:
        """Written after the approval and after the last load of the data."""
        if not path.exists() or self.approval() is None:
            return False
        return path.stat().st_mtime >= max(self.approval_path.stat().st_mtime, self.data_loaded_at() or 0.0)

    def halted(self) -> bool:
        return False

    # --- evidence ----------------------------------------------------------------------------
    def evidence(self, kind: str) -> bool:
        if kind == "curated_datasets":
            return bool(self.curated())
        if kind == "kpi_files":
            kpis, dashboard = self.specs()  # the generic example still needs init, which drafts from the real columns
            return kpis is not None and dashboard is not None and not (self.policy and is_example(self.workdir, self.policy, kpis, dashboard))
        if kind == "analytics_validated":
            return bool((self.validation() or {}).get("passed"))
        if kind == "kpis_confirmed":
            return self.approval() is not None
        if kind == "dashboard_html":
            return self._current(self.html_path)
        if kind == "powerbi_kit":
            return self._current(self.kit_dir / "expected_kpis.json")
        if kind == "delivered":
            return self.evidence("dashboard_html") and self.evidence("powerbi_kit")
        raise ValueError(f"unknown evidence {kind}")


# --- analyses: one per specialist --------------------------------------------------------------
def analyse(kind: str, ws: Workspace) -> dict[str, Any]:
    return ANALYSES[kind](ws)


def _datasets(ws: Workspace) -> dict[str, Any]:
    found = ws.curated()
    if not found:
        return {"summary": ["Nenhum dataset curado em datasets/curated: os indicadores so leem a camada curada."], "facts": {},
                "decisions": ["Escolher fonte e tabela e gerar a camada curada: synapse_de.py serve (a partir do DW) ou synapse_data.py extract -> clean -> curate."]}
    lines = [f"{len(found)} dataset(s) curado(s)."]
    lines += [f"{d['dataset']}: versao {d['version']}, {d['rows']} linhas, criado em {d['created_at']}" for d in found[:10]]
    return {"summary": lines, "facts": {"datasets": found}, "decisions": []}


def _kpis(ws: Workspace) -> dict[str, Any]:
    kpis, dashboard = ws.specs()
    if kpis is None:
        return {"summary": ["Sem analytics/kpis.json ainda."], "facts": {}, "decisions": []}
    available = {d["dataset"] for d in ws.curated()}
    items = kpis.get("kpis", [])
    used = {k.get("dataset") for k in items} | {c.get("dataset") for c in (dashboard or {}).get("charts", [])}
    missing = sorted(str(name) for name in used - available if name)
    lines = [f"{len(items)} KPIs definidos; {sum(1 for k in items if k.get('target') is not None)} com meta."]
    lines += [f"{k.get('id')}: {k.get('title')} = {k.get('measure', {}).get('agg')}({k.get('measure', {}).get('column', '*')}) "
              f"em {k.get('dataset')}, meta {k.get('target')}" for k in items[:12]]
    if missing:
        lines.append(f"datasets citados que nao existem na camada curada: {', '.join(missing)}")
    decisions = [f"Ajustar KPIs e graficos para datasets curados existentes ({', '.join(sorted(available)) or 'nenhum'})."] if missing else []
    drafted = [k for k in items if k.get("source") == "data_draft"]
    if drafted:
        lines.append(f"{len(drafted)} KPIs vieram do rascunho automatico, pelas colunas reais dos datasets.")
        decisions.append("Confirmar as definicoes do rascunho: " + "; ".join(f"{k.get('id')} ({k.get('why')})" for k in drafted[:8]))
    unused = sorted(available - used)
    if unused:
        lines.append(f"datasets curados sem KPI: {', '.join(unused)}")
    decisions += [f"Definir a meta de {k.get('id')} com o dono do negocio." for k in items if k.get("target") is None][:8]
    return {"summary": lines, "facts": {"kpis": items, "missing_datasets": missing}, "decisions": decisions}


def _metrics(ws: Workspace) -> dict[str, Any]:
    record = ws.validation() or {}
    if not record:
        stale = ws.validation_path.exists()
        return {"summary": ["Validacao desatualizada: os KPIs mudaram depois dela." if stale else "Sem validacao ainda."], "facts": {},
                "decisions": []}
    if record.get("problems"):
        found = record["problems"]
        return {"summary": [f"Validacao nao rodou: {len(found)} problema(s) nas definicoes.", *found[:8]], "facts": {"passed": False, "problems": found},
                "decisions": ["Ajustar analytics/kpis.json e dashboard.json aos datasets e colunas que existem."]}
    lines = [f"Validacao {'passou' if record.get('passed') else 'falhou'}: {len(record.get('kpis', []))} KPIs, "
             f"{len(record.get('unreconciled', []))} sem reconciliacao, {len(record.get('design_issues', []))} problemas de design."]
    lines += [f"{k['id']}: {k['value']} ({k.get('format')}){' - NAO reconciliado' if not k.get('reconciled') else ''}" for k in record.get("kpis", [])[:12]]
    stale = [name for name, fresh in (record.get("freshness") or {}).items() if not fresh]
    if stale:
        lines.append(f"datasets desatualizados: {', '.join(stale)}")
    decisions = [f"Corrigir a definicao de {kpi} (nao bate com o SQL)." for kpi in record.get("unreconciled", [])]
    decisions += [f"Atualizar a camada curada de {name}." for name in stale]
    return {"summary": lines, "facts": {"passed": record.get("passed"), "unreconciled": record.get("unreconciled"), "stale": stale},
            "decisions": decisions}


def _design(ws: Workspace) -> dict[str, Any]:
    record = ws.validation() or {}
    charts, issues = record.get("charts", []), record.get("design_issues", [])
    if not charts:
        return {"summary": ["Sem graficos validados ainda."], "facts": {}, "decisions": []}
    lines = [f"{len(charts)} graficos; {len(issues)} problemas nas regras de visualizacao (Wilke/Knaflic)."]
    lines += [f"{c.get('id')} ({c.get('type')}): \"{c.get('title')}\"" for c in charts[:10]]
    lines += [f"problema: {i.get('chart', i.get('id', '?'))} - {i.get('detail', i.get('code'))}" for i in issues[:8] if isinstance(i, dict)]
    decisions = [f"Ajustar o grafico {i.get('chart', i.get('id', '?'))}: {i.get('detail', i.get('code'))}" for i in issues[:8] if isinstance(i, dict)]
    return {"summary": lines, "facts": {"charts": charts, "design_issues": issues}, "decisions": decisions}


def _approval(ws: Workspace) -> dict[str, Any]:
    record = ws.approval()
    if record:
        return {"summary": [f"KPIs e painel aprovados por {record.get('confirmed_by')} em {record.get('confirmed_at')}."],
                "facts": {"approved": True}, "decisions": []}
    stale = ws.approval_path.exists()
    return {"summary": ["Aprovacao anterior caiu: os KPIs ou o painel mudaram." if stale else "KPIs e painel aguardam o dono do negocio."],
            "facts": {"approved": False}, "decisions": ["Revisar valores, metas e titulos com o dono do negocio e aprovar."]}


def _outputs(ws: Workspace) -> dict[str, Any]:
    html, kit = ws.evidence("dashboard_html"), ws.evidence("powerbi_kit")
    lines = [f"Painel HTML: {'gerado' if html else 'pendente'} ({ws.html_path.relative_to(ws.workdir).as_posix()})",
             f"Kit Power BI: {'gerado' if kit else 'pendente'} ({ws.kit_dir.relative_to(ws.workdir).as_posix()})"]
    files = sorted(p.name for p in ws.kit_dir.iterdir()) if ws.kit_dir.is_dir() else []
    if files:
        lines.append(f"arquivos do kit: {', '.join(files[:10])}")
    return {"summary": lines, "facts": {"dashboard_html": html, "powerbi_kit": kit, "kit_files": files}, "decisions": []}


def _review(ws: Workspace) -> dict[str, Any]:
    record, approval = ws.validation() or {}, ws.approval()
    delivered = ws.evidence("delivered")
    stale = [name for name, fresh in (record.get("freshness") or {}).items() if not fresh]
    lines = [f"Validacao {'ok' if record.get('passed') else 'pendente'}; aprovacao {'ok' if approval else 'pendente'}; "
             f"entregas {'ok' if delivered else 'pendentes'}."]
    decisions = ["Fazer o UAT do painel com o dono do negocio e registrar o aceite (synapse_qa.py)."] if delivered else []
    if stale:
        decisions.append(f"Agendar a atualizacao da camada curada ({', '.join(stale)}).")
    return {"summary": lines, "facts": {"ready_for_uat": delivered}, "decisions": decisions}


ANALYSES = {
    "datasets": _datasets,
    "kpis": _kpis,
    "metrics": _metrics,
    "design": _design,
    "approval": _approval,
    "outputs": _outputs,
    "review": _review,
}
EVIDENCE = {"curated_datasets", "kpi_files", "analytics_validated", "kpis_confirmed", "dashboard_html", "powerbi_kit", "delivered"}
