"""KPIs and charts drafted from approved ML segments, anomalies and association rules.

When synapse_ml.py export writes <dataset>_segments, <dataset>_anomalies or <dataset>_rules to the
curated layer, the analytics drafts gain KPIs per segment and the anomaly rate.
They enter as drafts: adding them changes the KPI hash, so the business owner
approves again (synapse_analytics.py confirm).
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from scripts.synapse_lib.data_layers.store import DatasetStore

STEPS = {"ml_clustering": "segments", "ml_anomaly": "anomalies", "ml_association": "rules", "ml_forecasting": "forecast", "ml_forecast_check": "forecast_check"}


def ml_datasets(root: Path, layer: str = "curated") -> list[dict[str, Any]]:
    """Curated datasets written by an approved unsupervised model (lineage step ml_*)."""
    store = DatasetStore(root)
    base = store.base / layer
    found: list[dict[str, Any]] = []
    if not base.is_dir():
        return found
    for folder in sorted(p for p in base.iterdir() if p.is_dir()):
        try:
            manifest = store.manifest(layer, folder.name)
        except ValueError:
            continue
        steps = [t.get("step") for t in manifest.get("transformations", [])]
        kind = next((STEPS[s] for s in steps if s in STEPS), None)
        if kind:
            parent = (manifest.get("parents") or [{}])[0].get("dataset", "")
            numeric = [c for c in manifest.get("columns", []) if c not in ("segment", "segment_name", "anomaly_score", "is_anomaly")]
            found.append({"dataset": folder.name, "kind": kind, "parent": parent, "columns": numeric,
                          "model_id": next((t.get("model_id") for t in manifest["transformations"] if t.get("step") in STEPS), None)})
    return found


def expired_forecast(store: DatasetStore, dataset: str, today: date | None = None, layer: str = "curated") -> str | None:
    """Warning for a dashboard that still shows a forecast whose first period already closed; None while it is valid."""
    manifest = store.manifest(layer, dataset)
    step = next((t for t in manifest.get("transformations", []) if t.get("step") == "ml_forecasting"), None)
    if step is None:
        return None
    header, rows, _ = store.read(layer, dataset)
    known = max((str(r[header.index("periodo")]) for r in rows if r[header.index("realizado")] not in (None, "")), default="")
    parent = (manifest.get("parents") or [{}])[0].get("dataset", "")
    closed = known
    if parent and store.current_version(layer, parent):
        names, body, _ = store.read(layer, parent)
        column = names.index("periodo") if "periodo" in names else 0
        closed = max((str(r[column]) for r in body), default=known)
    if closed > known:
        return f"Previsao vencida: {closed} ja fechou e a nova previsao espera a aprovacao do dono."
    if step.get("valid_until") and (today or date.today()).isoformat() > step["valid_until"]:
        return f"Previsao vencida: sem vendas novas desde {known}."
    return None


def proposals(root: Path, features: dict[str, list[str]] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """KPI and chart drafts for every ML dataset; features maps dataset -> numeric columns to profile."""
    kpis: list[dict[str, Any]] = []
    charts: list[dict[str, Any]] = []
    for item in ml_datasets(root):
        name = item["dataset"]
        if item["kind"] == "segments":
            kpis.append({"id": f"{name}_segmentos", "title": "Segmentos de clientes", "also_called": ["segmentos"], "dataset": name,
                         "measure": {"agg": "count_distinct", "column": "segment"}, "format": "integer",
                         "filters": [{"column": "segment", "op": ">=", "value": 0}], "source": "ml_segments", "target": None})
            charts.append({"id": f"{name}_por_segmento", "type": "bar", "title": "Tamanho de cada segmento (revise a mensagem com o dono)",
                           "also_called": ["clientes por segmento"],
                           "dataset": name, "x": "segment_name", "y": {"agg": "count"}, "sort": "desc", "unit": "integer", "source": "ml_segments"})
            for column in (features or {}).get(name, [])[:2]:
                charts.append({"id": f"{name}_{column}_por_segmento", "type": "bar", "title": f"Media de {column.replace('_', ' ')} por segmento (revise a mensagem)",
                               "dataset": name, "x": "segment_name", "y": {"agg": "avg", "column": column}, "sort": "desc", "unit": "number",
                               "source": "ml_segments"})
        elif item["kind"] == "forecast":
            kpis.append({"id": f"{name}_previsto", "title": "Vendas previstas para os proximos periodos", "dataset": name,
                         "measure": {"agg": "sum", "column": "previsto"}, "format": "currency_brl", "source": "ml_forecast", "target": None})
            charts.append({"id": f"{name}_por_periodo", "type": "line", "title": "Vendas realizadas e previstas, com a faixa provavel (revise a mensagem com o dono)",
                           "dataset": name, "x": "periodo", "y": {"agg": "sum", "column": "realizado"}, "sort": "natural", "last_n": 12, "unit": "currency_brl",
                           "forecast": {"value": "previsto", "low": "minimo", "high": "maximo"}, "source": "ml_forecast"})
        elif item["kind"] == "forecast_check":
            kpis.append({"id": f"{name}_erro_medio", "title": "Erro medio da previsao nos periodos fechados", "also_called": ["erro da previsao"], "dataset": name,
                         "measure": {"agg": "avg", "column": "erro"}, "format": "percent", "source": "ml_forecast", "target": None})
            kpis.append({"id": f"{name}_na_faixa", "title": "Periodos fechados dentro da faixa prevista", "dataset": name,
                         "measure": {"agg": "avg", "column": "na_faixa"}, "format": "percent", "source": "ml_forecast", "target": None})
            charts.append({"id": f"{name}_por_periodo", "type": "line", "title": "Previsto e vendido em cada periodo fechado (revise a mensagem com o dono)",
                           "dataset": name, "x": "periodo", "y": {"agg": "sum", "column": "realizado"}, "sort": "natural", "last_n": 12, "unit": "currency_brl",
                           "check": {"value": "previsto", "low": "minimo", "high": "maximo"}, "source": "ml_forecast"})
        elif item["kind"] == "rules":
            kpis.append({"id": f"{name}_regras", "title": "Regras de associacao aprovadas", "dataset": name,
                         "measure": {"agg": "count"}, "format": "integer", "source": "ml_rules", "target": None})
            kpis.append({"id": f"{name}_maior_lift", "title": "Maior lift entre as regras", "dataset": name,
                         "measure": {"agg": "max", "column": "lift"}, "format": "number", "source": "ml_rules", "target": None})
            charts.append({"id": f"{name}_por_lift", "type": "bar", "title": "Itens que mais aparecem juntos, por lift (revise a mensagem com o dono)",
                           "dataset": name, "x": "rule", "y": {"agg": "max", "column": "lift"}, "sort": "desc", "unit": "number",
                           "filters": [{"column": "rule_rank", "op": "<=", "value": 10}], "source": "ml_rules"})
        else:
            kpis.append({"id": f"{name}_anomalias", "title": "Registros anomalos", "dataset": name,
                         "measure": {"agg": "count"}, "filters": [{"column": "is_anomaly", "op": "in", "value": [1]}],
                         "format": "integer", "source": "ml_anomalies", "target": None})
            kpis.append({"id": f"{name}_taxa_anomalias", "title": "Taxa de anomalias", "dataset": name,
                         "measure": {"agg": "avg", "column": "is_anomaly"}, "format": "percent", "source": "ml_anomalies", "target": None})
    return kpis, charts


def merge(root: Path, policy: dict[str, Any], features: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """Add the ML drafts to analytics/kpis.json and dashboard.json (creating them empty if needed); idempotent by id."""
    kpis, charts = proposals(root, features)
    if not kpis:
        return {"added_kpis": [], "added_charts": []}
    files = policy["project_files"]
    kpis_path, dash_path = root / files["kpis"], root / files["dashboard"]
    kpis_doc: dict[str, Any] = json.loads(kpis_path.read_text(encoding="utf-8-sig")) if kpis_path.exists() else \
        {"schema": "synapse-analytics-kpis.v1", "instructions": "KPIs leem so datasets/curated; confirme definicoes e metas com o dono do negocio.", "kpis": []}
    dash_doc: dict[str, Any] = json.loads(dash_path.read_text(encoding="utf-8-sig")) if dash_path.exists() else \
        {"schema": "synapse-analytics-dashboard.v1", "title": "Resultados dos modelos de ML", "subtitle": "Dados curados e modelo aprovado", "kpis": [], "charts": []}
    known_kpis = {k["id"] for k in kpis_doc["kpis"]}
    known_charts = {c["id"] for c in dash_doc.get("charts", [])}
    added_kpis = [k for k in kpis if k["id"] not in known_kpis]
    added_charts = [c for c in charts if c["id"] not in known_charts]
    if added_kpis or added_charts:
        kpis_doc["kpis"] += added_kpis
        dash_doc.setdefault("charts", []).extend(added_charts)
        dash_doc["kpis"] = list(dict.fromkeys([*dash_doc.get("kpis", []), *(k["id"] for k in added_kpis)]))
        for path, doc in ((kpis_path, kpis_doc), (dash_path, dash_doc)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"added_kpis": [k["id"] for k in added_kpis], "added_charts": [c["id"] for c in added_charts],
            "next": "confirme titulos, metas e mensagens com o dono do negocio; depois validate e confirm" if added_kpis or added_charts else ""}
