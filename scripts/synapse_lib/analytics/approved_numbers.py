"""Answers questions about numbers with the KPIs, charts and forecast the business owner approved.

Read-only and local: no model, no free query to a database. A question is answered only when
every word of it is understood (config/analytics_policy.json#number_questions); a detail the
dashboard does not show (a product, a quarter, a customer) is refused, never replaced by the
total. Every value is recomputed with SQL before it is given.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib.analytics.kpis import SQL_AGG, CuratedTable, _where, format_value, load_policy
from scripts.synapse_lib.analytics.service import AnalyticsProject

MONTHS = ("janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro")
MONTH_KEY = re.compile(r"\d{4}-\d{2}")
REVIEW_NOTE = re.compile(r"\s*\(revise[^)]*\)")


def _fold(text: str) -> str:
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+(?:[-/][0-9]+)*", plain))


def _singular(word: str) -> str:
    for plural, single in (("oes", "ao"), ("ais", "al"), ("eis", "el"), ("res", "r"), ("zes", "z"), ("ses", "s"), ("ens", "em")):
        if len(word) > 4 and word.endswith(plural):
            return word[: -len(plural)] + single
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def _words(text: str) -> list[str]:
    return [_singular(w) for w in _fold(text.replace("_", " ")).split()]


def _has(text: str, phrase: str) -> bool:
    return re.search(rf"\b{re.escape(phrase)}\b", text) is not None


def _shift(month: str, steps: int) -> str:
    total = int(month[:4]) * 12 + int(month[5:7]) - 1 + steps
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def month_label(key: str) -> str:
    return f"{MONTHS[int(key[5:7]) - 1]} de {key[:4]}" if MONTH_KEY.fullmatch(key) else key


@dataclass
class Metric:
    """One approved measure: its KPI (when there is one) and the charts that break it down."""

    id: str
    title: str
    dataset: str
    measure: dict[str, Any]
    filters: list[dict[str, Any]]
    unit: str
    names: list[str]
    source: str = ""
    kpi: bool = False
    charts: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Periods:
    months: list[str] = field(default_factory=list)
    unsupported: str | None = None
    every: bool = False


class ApprovedNumbers:
    def __init__(self, root: Path, today: Callable[[], date] = date.today) -> None:
        self.root = root.resolve()
        self.today = today
        self.policy = load_policy(self.root)
        self.rules = self.policy["number_questions"]
        self.vocabulary = {name: {w for term in self.rules[name] for w in _words(term)} for name in ("generic_words", "neutral_words", "filler_words", "ranking_words")}
        self._state: str | None = None
        self.load()

    # --- what is approved -------------------------------------------------------------------------
    def load(self) -> None:
        """Reads the definitions again when they, the approval or the data changed (a chat can stay open for days)."""
        project = AnalyticsProject(self.root, self.policy)
        datasets = sorted({s.get("dataset", "") for s in [*project.kpis_doc.get("kpis", []), *project.dashboard_doc.get("charts", [])]})
        state = json.dumps([project.spec_hash(), project.approval(), [project.store.current_version("curated", d) if d else None for d in datasets]], sort_keys=True)
        if state == self._state:
            return
        self._state, self.project = state, project
        self.metrics, self.forecasts = self._metrics()
        self._series_cache: dict[str, list[tuple[str, float]]] = {}

    def approved(self) -> bool:
        return self.project.approved()

    def _metrics(self) -> tuple[list[Metric], list[dict[str, Any]]]:
        shown = self.project.dashboard_doc.get("kpis", [])
        found: dict[str, Metric] = {}

        def key(spec: dict[str, Any], measure: dict[str, Any]) -> str:
            return json.dumps([spec.get("dataset"), measure.get("agg"), measure.get("column"), spec.get("filters", [])], sort_keys=True)

        def add(spec: dict[str, Any], measure: dict[str, Any], unit: str, kpi: bool) -> Metric:
            title = REVIEW_NOTE.sub("", spec.get("title", spec["id"]))
            names = [title, *spec.get("also_called", [])]
            if set(_words(str(measure.get("column") or ""))) & set(self.rules["quantity_columns"]) and measure.get("agg") == "sum":
                names += self.rules["quantity_names"]
            return Metric(spec["id"], title, spec["dataset"], measure, spec.get("filters", []), unit, names, spec.get("source", ""), kpi)

        for spec in self.project.kpis_doc.get("kpis", []):
            if not shown or spec["id"] in shown:
                found.setdefault(key(spec, spec["measure"]), add(spec, spec["measure"], spec.get("format", "number"), True))
        forecasts = []
        for chart in self.project.dashboard_doc.get("charts", []):
            if chart.get("forecast"):
                forecasts.append(chart)
            if chart.get("forecast") or chart.get("check"):
                continue
            metric = found.setdefault(key(chart, chart["y"]), add(chart, chart["y"], chart.get("unit", "number"), False))
            metric.charts.append(chart)
        return list(found.values()), forecasts

    def _table(self, dataset: str) -> CuratedTable:
        return self.project.table(dataset)

    def _series(self, chart: dict[str, Any]) -> list[tuple[str, float]]:
        """Points the chart shows, each one checked against SQL over the same curated data."""
        if chart["id"] not in self._series_cache:
            from scripts.synapse_lib.analytics.kpis import compute_series

            table = self._table(chart["dataset"])
            series = compute_series(table, chart)
            where, params = _where(chart.get("filters", []), table.numeric)
            x = f'"{table.column(chart["x"])}"'
            group = f"substr({x}, 1, 7)" if chart.get("x_grain") == "month" else x
            expression = SQL_AGG[chart["y"]["agg"]].format(c=f'"{chart["y"].get("column")}"')
            connection = table.sqlite()
            try:
                rows = connection.execute(f"SELECT {group}, {expression} FROM t{where} GROUP BY 1", params).fetchall()
            finally:
                connection.close()
            expected = {"" if k is None else str(int(k) if isinstance(k, float) and k.is_integer() else k): float(v or 0.0) for k, v in rows}
            if any(abs(value - expected.get(label, float("nan"))) > 1e-6 * max(1.0, abs(value)) or label not in expected for label, value in series):
                raise ValueError(f"{chart['id']} does not match SQL")
            self._series_cache[chart["id"]] = series
        return self._series_cache[chart["id"]]

    def _monthly(self, metric: Metric) -> dict[str, Any] | None:
        return next((c for c in metric.charts if self._series(c) and all(MONTH_KEY.fullmatch(k) for k, _ in self._series(c))), None)

    def _breakdowns(self, metric: Metric) -> list[dict[str, Any]]:
        return [c for c in metric.charts if c is not self._monthly(metric)]

    def _dimension(self, chart: dict[str, Any]) -> str:
        return str(self.rules["dimension_names"].get(chart["x"], chart["x"].replace("_", " ")))

    # --- reading the question -----------------------------------------------------------------------
    def _periods(self, text: str) -> tuple[Periods, str]:
        found = Periods()
        current = self.today().strftime("%Y-%m")
        places: list[tuple[int, int, str]] = []
        for match in re.finditer(r"\b(20\d\d)-(\d\d)\b(?!-)", text):
            places.append((match.start(), match.end(), f"{match[1]}-{match[2]}"))
        for match in re.finditer(r"(?<!/)\b(\d{1,2})/(20\d\d)\b", text):
            places.append((match.start(), match.end(), f"{match[2]}-{int(match[1]):02d}"))
        for match in re.finditer(rf"\b({'|'.join(MONTHS)})\b(?:(?: de| do ano de)? (20\d\d)\b)?", text):
            number = MONTHS.index(match[1]) + 1
            places.append((match.start(), match.end(), f"{match[2]}-{number:02d}" if match[2] else f"?-{number:02d}"))
        for steps, phrases in ((-1, self.rules["last_month"]), (0, self.rules["this_month"]), (1, self.rules["next_month"])):
            for phrase in phrases:
                places += [(m.start(), m.end(), _shift(current, steps)) for m in re.finditer(rf"\b{phrase}\b", text)]
        places.sort()
        if any(not 1 <= int(key[-2:]) <= 12 for _, _, key in places):
            found.unsupported = "periodo invalido"
            places = []
        if len(places) > 1 and any(text[a[1]:b[0]].strip() in {"a", "ate", "ao", "ate o"} for a, b in zip(places, places[1:])) or (len(places) > 1 and _has(text, "entre")):
            found.unsupported = "intervalo de meses"
        if any(re.search(rf"\b(?:{'|'.join(self.rules['open_intervals'])})(?: o| a| de| do| da| em)?\s*$", text[:start]) for start, _, _ in places):
            found.unsupported = "intervalo de meses"  # "until november" is not november
        rest = text
        for start, end, key in reversed(places):
            rest = rest[:start] + " " + rest[end:]
            found.months.insert(0, key)
        for phrase in self.rules["every_month"]:
            if _has(rest, phrase):
                found.every, rest = True, re.sub(rf"\b{phrase}\b", " ", rest)
        for pattern in self.rules["unsupported_periods"]:
            other = re.search(rf"\b(?:{pattern})\b", rest)
            if other:
                found.unsupported = found.unsupported or other[0]
                rest = rest[: other.start()] + " " + rest[other.end():]
        return found, " ".join(rest.split())

    def _month(self, key: str, known: list[str], ahead: bool = False) -> str:
        """A month without a year is the latest one of the dashboard, or the next one of the forecast."""
        if not key.startswith("?"):
            return key
        same = [k for k in known if k.endswith(key[1:])]
        if same:
            return same[0] if ahead else same[-1]
        year = self.today().year
        month = f"{year}{key[1:]}"
        if ahead:
            return month if month >= self.today().strftime("%Y-%m") else f"{year + 1}{key[1:]}"
        return month if month <= self.today().strftime("%Y-%m") else f"{year - 1}{key[1:]}"

    def _name_match(self, metric: Metric, text: str, words: set[str]) -> set[str]:
        """Content words of the best name of the metric found in the question; counts need "quantos <name>"."""
        ignored = self.vocabulary["generic_words"] | self.vocabulary["filler_words"] | self.vocabulary["neutral_words"]
        best: set[str] = set()
        for name in metric.names:
            content = {w for w in _words(name) if w not in ignored}
            if content and content <= words and len(content) > len(best):
                if metric.measure["agg"].startswith("count"):
                    asked = [_singular(w) for m in re.finditer(r"\b(?:quant[oa]s|numero de|quantidade de|total de)((?: \w+){1,2})", text) for w in m[1].split()]
                    if not content & set(asked):
                        continue
                best = content
        return best

    def _own_words(self, metric: Metric, counted: bool) -> set[str]:
        """Words such as average or quantity are understood only when they say what this measure is."""
        own = {w for name in metric.names for w in _words(name)} & self.vocabulary["generic_words"]
        return own | ({"numero", "quantidade", "distinto", "distinta", "diferente"} if counted else set())

    def _values(self, chart: dict[str, Any], text: str) -> list[str]:
        singular = " ".join(_words(text))
        return [label for label, _ in self._series(chart) if label and _has(singular, " ".join(_words(label)))]

    def read(self, question: str) -> dict[str, Any] | None:
        """What the question asks, or None when it is not a question about numbers."""
        rules = self.rules
        full = re.sub(rf"\b(?:{'|'.join(rules['greetings'])})\b", " ", _fold(question))
        if any(_has(full, term) for term in rules["rule_terms"]):
            return None  # "quantos pedidos posso fazer" asks for a rule, not for a result
        periods, text = self._periods(full)
        words = set(_words(text))
        sales = [t for t in rules["sales_terms"] if _has(text, t)]
        verbs = [t for t in rules["sales_verbs"] if _has(text, t)]
        ahead = [t for t in rules["forecast_terms"] if _has(text, t)]
        accuracy = any(_has(text, t) for t in rules["accuracy_terms"])
        asks = any(_has(text, t) for t in rules["ask_terms"])
        known = self.vocabulary["filler_words"] | self.vocabulary["neutral_words"] | {w for t in [*sales, *verbs, *ahead] for w in _words(t)}
        how_many = re.search(r"\bquant[oa]s\b", text) is not None  # asks for a count; sales and forecast are amounts of money
        strong = bool(verbs or periods.months or periods.unsupported or any(_has(text, t) for t in rules["strong_asks"]))

        if ahead and (sales or verbs) and not accuracy:
            left = sorted(words - known - {"periodo", "mes", "proximo"})
            shown = {w for m in self.metrics for c in self._breakdowns(m) for w in _words(self._dimension(c))}
            if set(left) - shown - self.vocabulary["generic_words"] and not (periods.months or asks):
                return None
            if how_many:
                left.append("quantas")
            return {"kind": "forecast", "periods": periods, "left": left}

        scored = []
        for metric in self.metrics:
            content = self._name_match(metric, text, words)
            if content:
                broken = any(self._values(c, text) or set(_words(self._dimension(c))) <= words for c in self._breakdowns(metric))
                scored.append((len(content), broken, metric, content))
        chosen: list[Metric] = []
        if scored:
            top = max((s[0], s[1]) for s in scored)
            best = [s for s in scored if (s[0], s[1]) == top]
            chosen, known = [s[2] for s in best], known | set().union(*(s[3] for s in best))
        elif (sales or verbs) and not ahead:
            chosen = [m for m in self.metrics if m.kpi and m.unit == "currency_brl" and m.measure["agg"] == "sum" and not m.source.startswith("ml_")]
            if not chosen and (asks or strong):
                return {"kind": "unknown", "periods": periods, "left": []}
        elif asks and any(_has(text, t) for t in rules["common_terms"]):
            return {"kind": "unknown", "periods": periods, "left": []}
        if not chosen:
            return None
        if len(chosen) > 1:
            if not (asks or strong):
                return None
            return {"kind": "ambiguous", "metrics": chosen, "periods": periods, "left": []}
        metric = chosen[0]
        strong = strong or metric.measure["agg"].startswith("count")
        cuts = []
        for chart in self._breakdowns(metric):
            values, label = self._values(chart, text), set(_words(self._dimension(chart)))
            if values or label <= words:
                cuts.append((chart, values))
                known |= label | {w for v in values for w in _words(v)}
        if cuts:
            known |= self.vocabulary["ranking_words"]
        counted = metric.measure["agg"].startswith("count")
        known |= self._own_words(metric, counted)
        left = sorted(words - known)
        if not counted and metric.unit == "currency_brl" and how_many:
            left.append("quantas")
        about_sales = bool(sales and left and (cuts or periods.every or set(left) & self.vocabulary["generic_words"]))
        if about_sales:
            return {"kind": "metric", "metric": metric, "periods": periods, "cuts": cuts, "left": left}
        if left and not strong or not (asks or strong or cuts or periods.every):
            return None
        return {"kind": "metric", "metric": metric, "periods": periods, "cuts": cuts, "left": left}

    # --- answering ------------------------------------------------------------------------------------
    def _source(self, dataset: str) -> tuple[str, str]:
        manifest = self._table(dataset).manifest
        return f"{dataset}@{manifest['version']}", self._updated(dataset).strftime("%d/%m/%Y")

    def _updated(self, dataset: str) -> date:
        return datetime.fromisoformat(self._table(dataset).manifest["created_at"]).astimezone().date()

    def _open(self, dataset: str, month: str) -> str:
        """A month is partial when the data was last updated before it ended."""
        return " (mes ainda incompleto nos dados)" if self._updated(dataset).strftime("%Y-%m") <= month else ""

    def catalog(self) -> list[str]:
        """What the dashboard can answer, in words for the person asking."""
        items = []
        forecast = {chart["dataset"] for chart in self.forecasts}  # said once, with its months, at the end
        for metric in self.metrics:
            if metric.dataset in forecast:
                continue
            cuts = [f"por {self._dimension(c)}" for c in self._breakdowns(metric)]
            monthly = self._monthly(metric)
            if monthly:
                series = self._series(monthly)
                cuts.insert(0, f"por mes, de {month_label(series[0][0])} a {month_label(series[-1][0])}")
            items.append(metric.title + (f" ({'; '.join(cuts)})" if cuts else ""))
        for chart in self.forecasts:
            ahead = self._ahead(chart)
            if ahead:
                items.append(f"Previsao de vendas (de {month_label(ahead[0][0])} a {month_label(ahead[-1][0])})")
        return items

    def _ahead(self, chart: dict[str, Any]) -> list[tuple[str, float, float, float]]:
        from scripts.synapse_lib.analytics.kpis import compute_forecast

        return compute_forecast(self._table(chart["dataset"]), chart)

    def _refuse(self, why: str) -> dict[str, Any]:
        limit = int(self.rules["catalog_items"])
        items = self.catalog()
        listed = "\n".join(f"- {item}" for item in items[:limit])
        return {"status": "unavailable", "numbers": [], "sources": [],
                "text": f"{self.rules['messages']['unavailable']} {why}\n{self.rules['messages']['catalog']}\n{listed}".strip()}

    def _refuse_detail(self, left: list[str], question: str) -> dict[str, Any]:
        """Names the words that were not understood as the person wrote them."""
        said = [w for w in _fold(question).split() if set(_words(w)) & set(left)]
        return self._refuse(f"O painel nao tem esse detalhe ({', '.join(dict.fromkeys(said or left))}).")

    def _reply(self, dataset: str, lines: list[str], numbers: list[dict[str, Any]]) -> dict[str, Any]:
        source, updated = self._source(dataset)
        notes = []
        expired = self.project.forecast_note(dataset)
        if expired:
            notes.append(f"Atencao: {expired}")
        if (self.today() - self._updated(dataset)).days > int(self.policy["freshness_max_days"]):
            notes.append(f"Atencao: os dados tem mais de {self.policy['freshness_max_days']} dias.")
        return {"status": "answered", "numbers": numbers, "sources": [source],
                "text": "\n".join([*lines, *notes, f"[fonte: painel aprovado, {source}, dados de {updated}]"])}

    def answer(self, question: str) -> dict[str, Any] | None:
        """None when the question is not about numbers; otherwise status answered, unavailable or not_approved."""
        self.load()
        try:
            return self._answer(question)
        except ValueError:  # a value of the dashboard does not match SQL
            return {"status": "not_approved", "numbers": [], "sources": [], "text": self.rules["messages"]["mismatch"]}

    def about_numbers(self, question: str) -> bool:
        """Whether a caller without permission must be refused; in doubt, yes."""
        self.load()
        try:
            return self.read(question) is not None
        except ValueError:
            return True

    def _answer(self, question: str) -> dict[str, Any] | None:
        asked = self.read(question)
        if asked is None:
            return None
        if not self.approved():
            return {"status": "not_approved", "numbers": [], "sources": [], "text": self.rules["messages"]["not_approved"]}
        periods: Periods = asked["periods"]
        if periods.unsupported:
            return self._refuse(f"O painel nao mostra esse periodo ({periods.unsupported}).")
        if asked["kind"] == "unknown":
            return self._refuse("")
        if asked["kind"] == "ambiguous":
            return self._refuse("Ha mais de um indicador para essa pergunta: " + ", ".join(m.title for m in asked["metrics"]) + ".")
        if asked["left"]:
            return self._refuse_detail(asked["left"], question)
        return self._forecast(periods) if asked["kind"] == "forecast" else self._metric(asked["metric"], periods, asked["cuts"])

    def _forecast(self, periods: Periods) -> dict[str, Any]:
        if len(self.forecasts) != 1:
            return self._refuse("Nao ha previsao de vendas aprovada no painel." if not self.forecasts else "Ha mais de uma previsao no painel.")
        chart = self.forecasts[0]
        ahead = self._ahead(chart)
        months = [self._month(m, [a[0] for a in ahead], ahead=True) for m in periods.months]
        chosen = [a for a in ahead if not months or a[0] in months]
        if not ahead or len(chosen) < len(set(months)):
            return self._refuse("A previsao aprovada nao cobre esse periodo.")
        unit = chart.get("unit", "number")
        lines = [f"Previsao de vendas para {month_label(p)}: {format_value(v, unit)} (faixa provavel de {format_value(low, unit)} a {format_value(high, unit)})."
                 for p, v, low, high in chosen]
        return self._reply(chart["dataset"], lines, [{"metric": "forecast", "period": p, "value": v} for p, v, _, _ in chosen])

    def _metric(self, metric: Metric, periods: Periods, cuts: list[tuple[dict[str, Any], list[str]]]) -> dict[str, Any]:
        def show(value: float) -> str:
            return format_value(value, metric.unit)

        timed = bool(periods.months or periods.every)
        if timed and cuts or len(cuts) > 1:
            return self._refuse("O painel mostra cada quebra em separado, sem cruzar uma com a outra.")
        if timed:
            chart = self._monthly(metric)
            if chart is None:
                return self._refuse(f"O painel nao mostra {metric.title} por mes.")
            series = dict(self._series(chart))
            months = list(series) if periods.every else list(dict.fromkeys(self._month(m, list(series)) for m in periods.months))
            missing = [m for m in months if m not in series]
            if missing:
                return self._refuse(f"O painel nao tem {metric.title} de {', '.join(month_label(m) for m in missing)}.")
            return self._reply(metric.dataset, [f"{metric.title} em {month_label(m)}: {show(series[m])}{self._open(metric.dataset, m)}." for m in months],
                               [{"metric": metric.id, "period": m, "value": series[m]} for m in months])
        if cuts:
            chart, values = cuts[0]
            points = [(label, value) for label, value in self._series(chart) if not values or label in values]
            return self._reply(metric.dataset, [f"{metric.title} por {self._dimension(chart)}{self._coverage(metric)}:", *(f"- {label}: {show(value)}" for label, value in points)],
                               [{"metric": metric.id, "cut": label, "value": value} for label, value in points])
        if not metric.kpi:
            return self._refuse(f"{metric.title}: o painel so mostra esse numero por quebra.")
        from scripts.synapse_lib.analytics.kpis import compute_kpi

        result = compute_kpi(self._table(metric.dataset), {"id": metric.id, "title": metric.title, "measure": metric.measure, "filters": metric.filters})
        if not result["reconciled"] or result["value"] is None:
            raise ValueError(f"{metric.id} does not match SQL")
        return self._reply(metric.dataset, [f"{metric.title}{self._coverage(metric)}: {show(result['value'])}."], [{"metric": metric.id, "value": result["value"]}])

    def _coverage(self, metric: Metric) -> str:
        """The total covers the whole dataset, which can be longer than the months the chart shows."""
        chart = self._monthly(metric)
        if chart is None:
            return " (todos os dados carregados)"
        keys = sorted(str(row[chart["x"]])[:7] for row in self._table(metric.dataset).rows if row[chart["x"]] is not None)
        return f" (de {month_label(keys[0])} a {month_label(keys[-1])})"
