"""KPI and dashboard drafts written from the curated datasets the project really has.

A new project carries the generic example of templates/analytics. `init` replaces it,
while nobody has edited it, by KPIs and charts over the real columns: totals and
averages, record counts, distinct entities, yes/no shares, monthly lines and bars by
category. Names decide between sum and average (config/analytics_policy.json#draft),
so every item carries the reason and stays a draft until the business owner confirms it.
Targets are never invented.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from scripts.synapse_lib.analytics.kpis import CuratedTable
from scripts.synapse_lib.data_layers.store import DatasetStore

SOURCE = "data_draft"
MASK = "<masked>"
PERIOD = re.compile(r"\d{4}-(0[1-9]|1[0-2])(-\d{2}([T ].*)?)?")


def _read(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else None


def _own(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in items if not str(item.get("source", "")).startswith("ml_")]


def is_example(root: Path, policy: dict[str, Any], kpis: dict[str, Any] | None, dashboard: dict[str, Any] | None) -> bool:
    """True while the project files are still the generic example (items added by ML exports do not count)."""
    files = policy["project_files"]
    template_kpis, template_dash = _read(root / files["kpis_template"]), _read(root / files["dashboard_template"])
    if None in (kpis, dashboard, template_kpis, template_dash):
        return False
    assert kpis and dashboard and template_kpis and template_dash
    return _own(kpis.get("kpis", [])) == template_kpis["kpis"] and _own(dashboard.get("charts", [])) == template_dash["charts"]


def curated_manifests(root: Path) -> dict[str, dict[str, Any]]:
    store = DatasetStore(root)
    base = store.base / "curated"
    found: dict[str, dict[str, Any]] = {}
    for folder in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")) if base.is_dir() else []:
        try:
            found[folder.name] = store.manifest("curated", folder.name)
        except ValueError:
            continue
    return found


def data_problems(root: Path, policy: dict[str, Any], kpis: dict[str, Any], dashboard: dict[str, Any]) -> list[str]:
    """What the KPIs and charts ask for and the curated layer does not have, in words the owner understands."""
    manifests = curated_manifests(root)
    problems: list[str] = []
    missing: dict[str, list[str]] = {}
    for spec in [*kpis.get("kpis", []), *({**c, "measure": c.get("y", {})} for c in dashboard.get("charts", []))]:
        name, dataset = str(spec.get("id", "?")), str(spec.get("dataset", ""))
        if dataset not in manifests:
            missing.setdefault(dataset, []).append(name)
            continue
        columns = manifests[dataset].get("columns", [])
        summary = (manifests[dataset].get("source") or {}).get("summary")
        if summary:
            weights, measure = summary["weights"], spec["measure"]
            agg, wanted = measure.get("agg"), summary["count"] if measure.get("agg") == "count" else weights.get(measure.get("column"))
            if agg == "avg" and wanted is None:
                problems.append(f"{name}: {dataset} e um resumo por mes; media so existe para {', '.join(weights)}")
            elif agg in {"count", "avg"} and measure.get("weight") != wanted:
                problems.append(f"{name}: {dataset} e um resumo por mes; use \"weight\": \"{wanted}\" na medida, ou o numero sai errado")
            elif agg in {"min", "max", "count_distinct"} and measure.get("column") in weights:
                problems.append(f"{name}: {dataset} e um resumo por mes; {agg} de {measure['column']} nao existe nele")
        used = [spec.get("x"), spec["measure"].get("weight"), spec["measure"].get("column"), *(f.get("column") for f in spec.get("filters", []))]
        problems += [f"{name}: a coluna {c} nao existe em {dataset} (colunas: {', '.join(columns)})" for c in dict.fromkeys(used) if c and c not in columns]
    available = ", ".join(manifests) or "nenhum"
    problems = [f"o dataset {d or '(vazio)'} nao existe na camada curada; usado por {', '.join(ids)} (curados: {available})" for d, ids in missing.items()] + problems
    if problems and is_example(root, policy, kpis, dashboard):
        problems.insert(0, "os KPIs ainda sao o exemplo generico: rode python scripts/synapse_analytics.py init para gerar o rascunho com os dados do projeto")
    return problems


def _tokens(name: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return set(re.split(r"[^a-z0-9]+", plain)) - {""}


def _label(name: str) -> str:
    return re.sub(r"[_\s]+", " ", name).strip()


def _plural(word: str) -> str:
    for end, plural in (("ao", "oes"), ("al", "ais"), ("el", "eis"), ("m", "ns"), ("r", "res"), ("z", "zes")):
        if word.endswith(end):
            return word[: -len(end)] + plural
    return word if word.endswith("s") else word + "s"


def _business_names(dataset: str, info: dict[str, Any], names: dict[str, Any]) -> dict[str, str]:
    """Names a manager would use; technical names stay only where the dataset does not say what it is."""
    words = [w for w in _label(dataset).lower().split() if w not in names["technical_words"]] or [_label(dataset)]
    items = [w for w in words if w in names["item_words"]]
    rest = [w for w in words if w not in names["item_words"]]
    rows = f"itens de {' '.join(rest)}" if items and rest else " ".join(words)
    row = f"item de {' '.join(rest)}" if items and rest else re.sub(r"s$", "", words[0]) if len(words) == 1 else "registro"
    found = {"rows": rows, "row": row}
    tokens = _tokens(dataset)
    if tokens & set(names["sale_words"]) and not tokens & set(names["not_sale_words"]):
        for key, allowed in (("value", "value_words"), ("quantity", "quantity_words")):
            needed = {"valor", "receita", "faturamento", "venda", "vendas", "total", "amount", "revenue", "sales"} if key == "value" else {"quantidade", "qtd", "qtde", "quantity"}
            column = next((c for c in info["sums"] if _tokens(c) <= set(names[allowed]) and _tokens(c) & needed), None)
            if column:
                found[key] = column
    return found


def _profile(table: CuratedTable, rules: dict[str, Any]) -> dict[str, Any]:
    """Role of each column: ids, periods, measures (sum or avg), yes/no and categories."""
    summary = (table.manifest.get("source") or {}).get("summary") or {}
    weights = summary.get("weights", {})
    found: dict[str, Any] = {"rows": len(table.rows), "weights": weights, "count": summary.get("count"), "key": None, "ids": [], "periods": [], "sums": [], "avgs": [], "flags": [], "categories": []}
    for name in table.header:
        values = [row[name] for row in table.rows if row[name] is not None]
        distinct = set(values)
        tokens = _tokens(name)
        if name.endswith(tuple(rules["ignored_suffixes"])) or MASK in distinct:
            continue
        if summary and name in {summary["count"], *weights.values()}:
            continue  # number of records: the weight of counts and averages, not a measure
        if summary and name in table.numeric and name not in weights:
            if 2 <= len(distinct) <= rules["max_category_values"]:  # a code: in a summary only the measures of the fact are amounts
                found["categories"].append((name, len(distinct)))
            continue
        if tokens & set(rules["id_words"]):
            if len(distinct) == found["rows"] and found["key"] is None:
                found["key"] = name
            elif len(distinct) > 1:
                found["ids"].append(name)
        elif len(distinct) < 2 or tokens & set(rules["ignored_words"]):
            continue
        elif name not in table.numeric and all(PERIOD.fullmatch(str(v)) for v in distinct):
            found["periods"].append(name)
        elif {str(v).lower() for v in distinct} <= set(rules["yes_words"]) | set(rules["no_words"]):
            found["flags"].append((name, next(str(v) for v in distinct if str(v).lower() in rules["yes_words"])))
        elif name in table.numeric:
            if distinct == {0.0, 1.0}:
                found["flags"].append((name, None))
            elif tokens & set(rules["calendar_words"]):
                continue
            else:
                additive = tokens & set(rules["sum_words"]) and not tokens & set(rules["average_words"])
                found["sums" if additive else "avgs"].append(name)
        elif len(distinct) <= rules["max_category_values"]:
            found["categories"].append((name, len(distinct)))
    money = set(rules["money_words"])
    for kind in ("sums", "avgs"):
        found[kind].sort(key=lambda c: not _tokens(c) & money)  # money first; keeps the column order otherwise
    limit = rules["preferred_category_values"]
    found["categories"].sort(key=lambda item: item[1] > limit)
    return found


def _draft_dataset(name: str, table: CuratedTable, info: dict[str, Any], rules: dict[str, Any], alone: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    money = set(rules["money_words"])
    names = rules["business_names"]
    business = _business_names(name, info, names)
    title = business["rows"]
    kpis: list[dict[str, Any]] = []

    def unit(column: str) -> str:
        return "currency_brl" if _tokens(column) & money else "number"

    def add(suffix: str, text: str, measure: dict[str, Any], fmt: str, why: str, **extra: Any) -> dict[str, Any]:
        spec = {"id": re.sub(r"\W+", "_", f"{name}_{suffix}"), "title": text, "dataset": name, "measure": measure, **extra,
                "format": fmt, "target": None, "source": SOURCE, "why": why}
        kpis.append(spec)
        return spec

    def counted() -> dict[str, Any]:
        return {"agg": "count", **({"weight": info["count"]} if info["count"] else {})}

    def average(column: str) -> dict[str, Any]:
        return {"agg": "avg", "column": column, **({"weight": info["weights"][column]} if column in info["weights"] else {})}

    lead: dict[str, Any] | None = None
    for column in info["sums"][:2]:
        known = next((names[key] for key in ("value", "quantity") if business.get(key) == column), None)
        spec = add(f"{column}_total", known or f"Total de {_label(column)}", {"agg": "sum", "column": column}, unit(column), f"soma, pelo nome da coluna {column}")
        lead = lead or spec
    count = add("registros", f"Numero de {title}", counted(), "integer", "soma dos registros do resumo por mes" if info["count"] else "uma linha por registro" + (f", chave {info['key']}" if info["key"] else ""))
    if info["sums"]:
        column = info["sums"][0]
        add(f"{column}_medio", f"Valor medio por {business['row']}" if business.get("value") == column else f"Media de {_label(column)} por registro", average(column), unit(column), "total dividido pelo numero de registros")
    for column, yes in info["flags"][:1]:
        if yes is None:
            spec = add(f"{column}_taxa", f"Taxa de {_label(column)}", {"agg": "avg", "column": column}, "percent", f"coluna 0/1 {column}")
        else:
            spec = add(f"{column}_{yes}", f"Registros com {_label(column)} = {yes}", counted(), "integer", f"coluna de sim ou nao {column}",
                       filters=[{"column": column, "op": "in", "value": [yes]}])
        lead = lead or spec
    for column in info["ids"][:1]:
        add(f"{column}_distintos", f"Numero de {_plural(_label(re.sub(r'(^id_|_id$)', '', column)))}", {"agg": "count_distinct", "column": column},
            "integer", f"valores diferentes de {column}")
    for column in info["avgs"][:1 if info["sums"] else 2]:
        spec = add(f"{column}_media", f"Media de {_label(column)}", average(column), unit(column),
                   f"media, porque o nome {column} nao indica um valor que se soma")
        lead = lead or spec
    lead = lead or count

    def plot(spec: dict[str, Any]) -> dict[str, Any]:
        return {"dataset": name, "y": spec["measure"], "unit": spec["format"], "source": SOURCE, **({"filters": spec["filters"]} if spec.get("filters") else {})}

    over_time = lead if info["sums"] else count  # a yes/no or average by date of another event would mislead
    review = "(revise a mensagem com o dono)"
    charts: list[dict[str, Any]] = []
    where = "" if alone else f" em {title}"
    for column in info["periods"]:
        when = f" de {_label(column)}" if len(info["periods"]) > 1 else ""
        if len({str(row[column])[:7] for row in table.rows if row[column] is not None}) >= rules["min_periods"]:
            charts.append({"id": f"{over_time['id']}_por_mes", "type": "line", "title": f"{over_time['title']} por mes{when}{where} {review}", "x": column,
                           "x_grain": "month", "sort": "natural", "natural_order": True, "last_n": rules["last_periods"], **plot(over_time)})
            break
    for column, size in info["categories"][: rules["bars_per_dataset"]]:
        top = {"top_n": rules["top_n"]} if size > rules["preferred_category_values"] else {}
        charts.append({"id": re.sub(r"\W+", "_", f"{lead['id']}_por_{column}"), "type": "bar", "title": f"{lead['title']} por {_label(column)}{where} {review}",
                       "x": column, "sort": "desc", **top, **plot(lead)})
    return kpis[: rules["kpis_per_dataset"]], charts, lead["id"]


def _replaced(name: str, manifests: dict[str, dict[str, Any]]) -> str | None:
    """Lines or summary per month of the same fact: only one feeds the KPIs, the one that has the whole history."""
    steps = {str(t.get("step", "")) for t in manifests[name].get("transformations", [])}
    if "serve_gold" in steps:
        summary = manifests.get(f"{name[:52]}_resumo")
        if summary and not _lines_win(manifests[name], summary):
            return f"linha a linha so cabem os meses mais recentes; os indicadores usam {name[:52]}_resumo, com todo o historico"
    if "serve_summary" in steps:
        for other, lines in manifests.items():
            if f"{other[:52]}_resumo" == name and _lines_win(lines, manifests[name]):
                return f"resumo antigo: {other} ja tem todo o historico, linha a linha"
    return None


def _lines_win(lines: dict[str, Any], summary: dict[str, Any]) -> bool:
    complete = ((lines.get("source") or {}).get("period") or {}).get("complete", True)
    return bool(complete) and str(lines.get("created_at")) > str(summary.get("created_at"))


def propose(root: Path, policy: dict[str, Any]) -> dict[str, Any]:
    """KPIs, charts and what was left out (with the reason) for the curated datasets of the project."""
    rules = policy["draft"]
    store = DatasetStore(root)
    skipped: dict[str, str] = {}
    usable: list[tuple[str, CuratedTable, dict[str, Any]]] = []
    manifests = curated_manifests(root)
    for name, manifest in manifests.items():
        if any(str(t.get("step", "")).startswith("ml_") for t in manifest.get("transformations", [])):
            continue  # segments, anomalies and rules have their own drafts (ml_segments.py)
        if any(t.get("step") == "serve_periods" for t in manifest.get("transformations", [])):
            skipped[name] = "vendas por periodo para a previsao; os totais ja estao no dataset de vendas"
            continue
        replaced = _replaced(name, manifests)
        if replaced:
            skipped[name] = replaced
            continue
        if any(t.get("step") == "serve_customers" for t in manifest.get("transformations", [])):
            skipped[name] = "resumo por cliente para segmentacao; os totais ja estao no dataset de vendas"
            continue
        table = CuratedTable(store, name)
        if not table.rows:
            skipped[name] = "sem linhas"
            continue
        usable.append((name, table, _profile(table, rules)))
    usable.sort(key=lambda item: (not item[2]["sums"], -len(item[2]["categories"]), -item[2]["rows"]))
    kept: list[tuple[str, CuratedTable, dict[str, Any]]] = []
    for name, table, info in usable:
        twin = next((k for k, _, other in kept if info["key"] and other["key"] == info["key"] and other["rows"] == info["rows"]), None)
        if twin:
            skipped[name] = f"mesmos registros de {twin}, que tem mais categorias"
        elif len(kept) >= rules["max_datasets"]:
            skipped[name] = f"limite de {rules['max_datasets']} datasets no rascunho; inclua a mao se importar"
        else:
            kept.append((name, table, info))
    kpis: list[dict[str, Any]] = []
    charts: list[dict[str, Any]] = []
    leads: list[str] = []
    for name, table, info in kept:
        new_kpis, new_charts, lead = _draft_dataset(name, table, info, rules, alone=len(kept) == 1)
        kpis += new_kpis
        charts += new_charts
        leads.append(lead)
    return {"kpis": kpis, "charts": charts, "leads": leads, "datasets": [name for name, _, _ in kept], "skipped": skipped}


def write_draft(root: Path, policy: dict[str, Any]) -> dict[str, Any]:
    """Write the drafts where the files are missing or still the generic example; edited files are never touched."""
    files = policy["project_files"]
    paths = {key: root / files[key] for key in ("kpis", "dashboard")}
    current = {key: _read(path) for key, path in paths.items()}
    example = is_example(root, policy, current["kpis"], current["dashboard"])
    todo = [key for key in paths if current[key] is None or example]
    if not todo:
        return {"written": [], "note": "kpis.json e dashboard.json ja foram editados e nao mudaram"}
    draft = propose(root, policy)
    if not draft["kpis"]:
        return {"written": [], "note": "nenhum dataset curado com linhas: gere a camada curada (synapse_data.py extract, clean, curate) e rode init de novo",
                "skipped": draft["skipped"]}
    ml = {"kpis": [k for k in (current["kpis"] or {}).get("kpis", []) if k not in _own([k])],
          "charts": [c for c in (current["dashboard"] or {}).get("charts", []) if c not in _own([c])]}
    kpis_doc = {"schema": "synapse-analytics-kpis.v1",
                "instructions": "Rascunho gerado das colunas reais de datasets/curated. Confirme com o dono do negocio se cada valor se soma ou tira media, os titulos e as metas.",
                "kpis": draft["kpis"] + ml["kpis"]}
    known = [k["id"] for k in (kpis_doc if "kpis" in todo else current["kpis"] or {}).get("kpis", [])]
    dash_doc = {"schema": "synapse-analytics-dashboard.v1", "instructions": "Rascunho: troque os titulos pela mensagem de cada grafico.",
                "title": "Painel de indicadores", "subtitle": f"Dados curados: {', '.join(draft['datasets'])}",
                "kpis": sorted(known, key=lambda k: k not in draft["leads"])[: policy["draft"]["dashboard_kpis"]],  # main KPI of each dataset first
                 "charts": draft["charts"] + ml["charts"]}
    for key, doc in (("kpis", kpis_doc), ("dashboard", dash_doc)):
        if key in todo:
            paths[key].parent.mkdir(parents=True, exist_ok=True)
            paths[key].write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"written": [files[key] for key in todo], "datasets": draft["datasets"], "skipped": draft["skipped"],
            "confirm": {k["id"]: k["why"] for k in draft["kpis"]} if "kpis" in todo else {}}
