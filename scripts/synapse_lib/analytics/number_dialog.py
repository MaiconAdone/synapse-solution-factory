"""A conversation about the approved numbers: follow-up questions and the comparison of two months.

Built on the reader of one question (approved_numbers.py). The caller keeps the focus, which says
what the last number of the conversation was about (never its value), and sends it back with the
next message. In doubt the dialog asks; it never guesses a month, an indicator or a cause
(config/analytics_policy.json#number_dialog).
"""

from __future__ import annotations

import re
from typing import Any

from scripts.synapse_lib.analytics.approved_numbers import ApprovedNumbers, Metric, Periods, _fold, _has, _shift, _words, month_label
from scripts.synapse_lib.analytics.kpis import format_value

Cuts = list[tuple[dict[str, Any], list[str]]]
Focus = dict[str, Any]


def _distance(a: str, b: str) -> int:
    return abs((int(a[:4]) - int(b[:4])) * 12 + int(a[5:7]) - int(b[5:7]))


class NumberDialog(ApprovedNumbers):
    """`answer` takes one question alone; `ask` also takes the focus and returns the next one.

    Focus: None before any number, {} when the thread was lost (another subject, a refused detail),
    or what the last number was about: kind, metric, months, chart, values and compared.
    """

    def answer(self, question: str) -> dict[str, Any] | None:
        return self.ask(question)[0]

    def about_numbers(self, question: str, focus: Focus | None = None) -> bool:
        self.load()
        try:
            return self._turn(question, focus)[0] is not None
        except ValueError:
            return True

    def ask(self, question: str, focus: Focus | None = None) -> tuple[dict[str, Any] | None, Focus | None]:
        self.load()
        try:
            reply, following = self._turn(question, focus)
        except ValueError:  # a value of the dashboard does not match SQL
            return {"status": "not_approved", "numbers": [], "sources": [], "text": self.rules["messages"]["mismatch"]}, {}
        if reply is None:
            return None, None if focus is None else {}
        if not self.approved():
            return {"status": "not_approved", "numbers": [], "sources": [], "text": self.rules["messages"]["not_approved"]}, {}
        return reply, following

    # --- one turn -----------------------------------------------------------------------------------
    def _turn(self, question: str, focus: Focus | None) -> tuple[dict[str, Any] | None, Focus | None]:
        self.dialog = self.policy["number_dialog"]
        full = re.sub(rf"\b(?:{'|'.join(self.rules['greetings'])})\b", " ", _fold(question))
        full = re.sub(r"^nao (?=e |em |no |na |por |quero )", "", full)  # "no, in november" corrects the last question
        if any(_has(full, term) for term in self.rules["rule_terms"]):
            return None, {}
        metric = next((m for m in self.metrics if focus and m.id == focus.get("metric")), None)
        if focus and focus["kind"] == "metric" and metric is None:
            focus = {}  # the dashboard changed during the conversation
        full, lost = self._relative_months(full, focus)
        if lost:
            return self._clarify("which_months"), focus
        if self._asks_why(full, focus):
            return {"status": "unavailable", "numbers": [], "sources": [], "text": self.dialog["messages"]["no_cause"]}, focus
        compared = self._compare(full, focus, metric)
        if compared is not None:
            return compared
        asked = self.read(full) or self._forecast_month(full) or self._fragment(full, focus, metric)
        if asked is None:
            return None, {}
        if asked["kind"] == "clarify":
            return self._clarify("which_number"), focus
        return self._reply_to(asked, full, focus, metric, _has(full.split(" ")[0] if full else "", "e") or "fragment" in asked)

    def _forecast_month(self, text: str) -> dict[str, Any] | None:
        """ "What is the forecast for december?": nothing but the forecast and a month was said."""
        periods, rest = self._periods(text)
        ahead = {w for t in self.rules["forecast_terms"] if _has(rest, t) for w in _words(t)}
        if not ahead or not periods.months or self._left(rest, ahead) or any(_has(text, t) for t in self.rules["accuracy_terms"]):
            return None
        return {"kind": "forecast", "periods": periods, "left": []}

    def _clarify(self, message: str) -> dict[str, Any]:
        return {"status": "clarify", "numbers": [], "sources": [], "text": self.dialog["messages"][message]}

    def _anchor(self, focus: Focus | None) -> str | None:
        """The one month the conversation is about."""
        return focus["months"][0] if focus and len(focus["months"]) == 1 else None

    def _relative_months(self, text: str, focus: Focus | None) -> tuple[str, bool]:
        """ "The month before" is counted from the month of the conversation, when there is one."""
        if not focus or not focus["months"]:
            return text, False
        for name, steps in (("previous_month", -1), ("following_month", 1)):
            for phrase in self.dialog[name]:
                if re.search(rf"\b{phrase}\b", text):
                    anchor = self._anchor(focus)
                    if anchor is None:
                        return text, True
                    return re.sub(rf"\b{phrase}\b", f" {_shift(anchor, steps)} ", text), False
        return text, False

    def _left(self, text: str, *also: set[str]) -> set[str]:
        known = self.vocabulary["filler_words"] | self.vocabulary["neutral_words"] | {w for t in self.dialog["reference_words"] for w in _words(t)}
        return set(_words(text)) - known.union(*also)

    def _sales_words(self, text: str) -> set[str]:
        return {w for t in [*self.rules["sales_terms"], *self.rules["sales_verbs"]] if _has(text, t) for w in _words(t)}

    def _asks_why(self, text: str, focus: Focus | None) -> bool:
        why = next((t for t in self.dialog["why_terms"] if _has(text, t)), None)
        if why is None:
            return False
        sales = self._sales_words(text)
        rest, changed = self._strip(text.replace(why, " "), "change_terms")
        periods, rest = self._periods(rest)
        if sales and (changed or periods.months or periods.unsupported):
            return True
        return bool(focus) and not self._left(rest, sales, self.vocabulary["ranking_words"])

    def _strip(self, text: str, name: str) -> tuple[str, bool]:
        pattern = rf"\b(?:{'|'.join(self.dialog[name])})\b"
        return " ".join(re.sub(pattern, " ", text).split()), re.search(pattern, text) is not None

    # --- comparison of two months ---------------------------------------------------------------------
    def _compare(self, text: str, focus: Focus | None, metric: Metric | None) -> tuple[dict[str, Any], Focus | None] | None:
        rest, changed = self._strip(text, "change_terms")
        rest, marked = self._strip(rest, "compare_marks")
        periods, rest = self._periods(rest)
        interval = self._periods(text)[0].unsupported
        ranked = bool(set(_words(rest)) & self.vocabulary["ranking_words"])
        again = bool(focus and focus.get("compared") and periods.months)  # "and with august?" after a comparison
        if not (changed or marked or ranked and (len(periods.months) == 2 or focus and periods.months) or again):
            return None
        skipped = self.vocabulary["ranking_words"] | {"ou", "entre", "mes", "meses", *self.dialog["reference_words"]}
        words = " ".join(w for w in rest.split() if w not in skipped and not set(_words(w)) & skipped)
        asked = self.read(f"quanto {words} em 2000-01")  # the month only marks it as a question about a result
        if asked is None:
            asked = self._compared_without_name(words, periods, focus, metric)
        if asked is None:
            return None
        if asked["kind"] == "clarify":
            return self._clarify("which_number"), focus
        if asked["kind"] == "metric" and asked["cuts"] and not (changed or periods.months or periods.unsupported):
            return None  # "does the store sell more than the site" is a question about one breakdown
        if asked["kind"] == "forecast":
            return self._refuse(self.dialog["messages"]["forecast_compare"]), {}
        if periods.unsupported == "intervalo de meses" and len(periods.months) == 2:
            periods.unsupported = None
        if periods.unsupported:
            return self._refuse(f"O painel nao mostra esse periodo ({periods.unsupported or interval})."), focus
        if asked["kind"] in {"unknown", "ambiguous"}:
            return self._refuse(""), {}
        if asked["left"]:
            return self._refuse_detail(asked["left"], text), {}
        if asked["cuts"]:
            return self._refuse(self.dialog["messages"]["one_at_a_time"]), {}
        chosen: Metric = asked["metric"]
        chart = self._monthly(chosen)
        if chart is None:
            return self._refuse(f"O painel nao mostra {chosen.title} por mes."), {}
        series = dict(self._series(chart))
        anchor = self._anchor(focus) if focus and focus["kind"] == "metric" and not focus["values"] else None
        if len(periods.months) > 2 or periods.every:
            return self._refuse(self.dialog["messages"]["two_months"]), focus
        wanted = [anchor, *periods.months] if len(periods.months) == 1 and anchor else periods.months
        pair = self._pair(wanted, list(series))
        if pair is None:
            return self._clarify("which_months"), focus
        missing = [m for m in pair if m not in series]
        if missing:
            return self._refuse(f"O painel nao tem {chosen.title} de {', '.join(month_label(m) for m in missing)}."), focus
        from_anchor = len(periods.months) == 1
        following = {"kind": "metric", "metric": chosen.id, "months": [anchor] if from_anchor else pair, "chart": None, "values": [], "compared": from_anchor}
        return self._comparison(chosen, min(pair), max(pair), series), following

    def _compared_without_name(self, words: str, periods: Periods, focus: Focus | None, metric: Metric | None) -> dict[str, Any] | None:
        """ "Was it better than september?": about the last number, or about sales when two months are named."""
        ahead = {w for t in self.rules["forecast_terms"] if _has(words, t) for w in _words(t)}
        if not self._left(words, ahead) and (ahead and (periods.months or focus) or focus and focus["kind"] == "forecast"):
            return {"kind": "forecast", "left": [], "cuts": []}
        if metric is None and len(periods.months) > 1:
            sales = self.read("quanto vendemos")
            metric = sales["metric"] if sales and sales["kind"] == "metric" else None
        if metric is None:
            return {"kind": "clarify"} if focus is not None and not self._left(words) else None
        cuts: Cuts = []
        known: set[str] = set()
        for chart in self._breakdowns(metric):
            values, label = self._values(chart, words), set(_words(self._dimension(chart)))
            if values or label <= set(_words(words)):
                cuts.append((chart, values))
                known |= label | {w for v in values for w in _words(v)}
        if self._left(words, known):
            return None
        kept = self._chart(metric, focus["chart"]) if focus and focus["values"] else None
        return {"kind": "metric", "metric": metric, "cuts": [(kept, focus["values"])] if focus and kept and not cuts else cuts, "left": []}

    def _pair(self, months: list[Any], known: list[str]) -> list[str] | None:
        """Two different months; one said without the year is the closest to the other, then the latest."""
        if len(months) != 2:
            return None

        def options(key: str) -> list[str]:
            return ([k for k in known if k.endswith(key[1:])] or [self._month(key, known)]) if key.startswith("?") else [key]

        pairs = [(a, b) for a in options(months[0]) for b in options(months[1]) if a != b]
        if not pairs:
            return None
        nearest = min(_distance(a, b) for a, b in pairs)
        return list(max((p for p in pairs if _distance(*p) == nearest), key=lambda p: max(p)))

    def _unfinished(self, metric: Metric, month: str) -> bool:
        """The month had not ended when the data was updated, or the data starts in the middle of it."""
        if self._open(metric.dataset, month):
            return True
        chart = self._monthly(metric)
        days = [str(r[chart["x"]])[:10] for r in self._table(metric.dataset).rows if r[chart["x"]] is not None] if chart else []
        first = min(days, default="")
        return first[:7] == month and len(first) == 10 and int(first[8:10]) > int(self.dialog["first_month_max_day"])

    def _comparison(self, metric: Metric, before: str, after: str, series: dict[str, float]) -> dict[str, Any]:
        def show(value: float) -> str:
            return format_value(value, metric.unit).replace("%", " p.p.")

        old, new = series[before], series[after]
        lines = [f"{metric.title}:", *(f"- {month_label(m)}: {format_value(series[m], metric.unit)}" for m in (before, after))]
        open_months = [m for m in (before, after) if self._unfinished(metric, m)]
        comparison: dict[str, Any] = {"from": before, "to": after, "change": None, "percent": None}
        if open_months:
            lines.append(self.dialog["messages"]["open_month"].format(month=" e ".join(month_label(m) for m in open_months)))
        else:
            change = new - old
            percent = change / old if old > 0 and metric.unit != "percent" else None
            comparison |= {"change": change, "percent": percent}
            share = "" if percent is None else f" ({'+' if change > 0 else '-'}{format_value(abs(percent), 'percent')})"
            direction = "sem mudanca" if abs(change) < 0.005 and metric.unit == "currency_brl" or change == 0 else f"{'alta' if change > 0 else 'queda'} de {show(abs(change))}{share}"
            lines.append(f"De {month_label(before)} para {month_label(after)}: {direction}.")
        return {**self._reply(metric.dataset, lines, [{"metric": metric.id, "period": m, "value": series[m]} for m in (before, after)]), "comparison": comparison}

    # --- follow-up questions ----------------------------------------------------------------------------
    def _chart(self, metric: Metric, name: str | None) -> dict[str, Any] | None:
        return next((c for c in metric.charts if c["id"] == name), None)

    def _fragment(self, text: str, focus: Focus | None, metric: Metric | None) -> dict[str, Any] | None:
        """A message that only makes sense after the last number: "and in november?", "and by channel?"."""
        if focus is None or any(_has(text, t) for t in self.rules["accuracy_terms"]):
            return None
        periods, rest = self._periods(text)
        words = set(_words(rest))
        ahead = {w for t in self.rules["forecast_terms"] if _has(rest, t) for w in _words(t)}
        total = any(_has(rest, t) for t in self.dialog["total_terms"])
        if ahead:
            kind, named = "forecast", []
        else:
            kind, named = str(focus.get("kind", "metric")), self._named(words)
            sales = self.read("quanto vendemos") if self._sales_words(rest) and not named else None
            if sales and sales["kind"] == "metric":
                named = [(sales["metric"], self._sales_words(rest))]
        if named:
            kind, metric = "metric", named[0][0]
        source = metric or next((m for m in self.metrics if m.charts), None)
        cuts: Cuts = []
        known = ahead | {w for _, content in named for w in content}
        for chart in self._breakdowns(source) if source and not ahead else []:
            values, label = self._values(chart, rest), set(_words(self._dimension(chart)))
            if values or label <= words:
                cuts.append((chart, values))
                known |= label | {w for v in values for w in _words(v)} | self.vocabulary["ranking_words"]
        left = self._left(rest, known, {w for t in self.dialog["total_terms"] for w in _words(t)})
        if not (periods.months or periods.every or periods.unsupported or cuts or ahead or named or total or left):
            return None
        if left and not (left & {w for t in self.dialog["detail_terms"] for w in _words(t)} or left <= self.vocabulary["generic_words"]
                         or text.startswith("e ") and (periods.months or periods.unsupported)):
            return None  # another subject
        if not focus and not named and not ahead:
            return {"kind": "clarify"}
        counted = bool(metric and metric.measure["agg"].startswith("count"))
        if re.search(r"\bquant[oa]s\b", rest) and not counted:
            left.add("quantas")
        if kind == "forecast" and (cuts or total):
            left.add("previsao por partes")
        found: dict[str, Any] = {"kind": kind, "metric": metric, "periods": periods, "cuts": cuts, "left": sorted(left), "total": total, "fragment": True}
        if len(named) > 1:
            found |= {"kind": "ambiguous", "metrics": [m for m, _ in named]}
        return found

    def _named(self, words: set[str]) -> list[tuple[Metric, set[str]]]:
        """The indicators a short follow-up names ("and the orders?")."""
        ignored = self.vocabulary["generic_words"] | self.vocabulary["filler_words"] | self.vocabulary["neutral_words"]
        found = []
        for metric in self.metrics:
            names = [{w for w in _words(name) if w not in ignored} for name in metric.names]
            best = max((n for n in names if n and n <= words), key=len, default=None)
            if best:
                found.append((metric, best))
        longest = max((len(n) for _, n in found), default=0)
        return [f for f in found if len(f[1]) == longest]

    def _reply_to(self, asked: dict[str, Any], text: str, focus: Focus | None, last: Metric | None, follows: bool) -> tuple[dict[str, Any], Focus | None]:
        periods: Periods = asked["periods"]
        kind = asked["kind"]
        if periods.unsupported:
            known = {"kind": "metric", "metric": asked["metric"].id, "months": [], "chart": None, "values": []} if kind == "metric" and not asked["left"] and not asked["cuts"] else {}
            return self._refuse(f"O painel nao mostra esse periodo ({periods.unsupported})."), focus if follows and focus and not asked["left"] else known
        if kind == "unknown":
            return self._refuse(""), {}
        if kind == "ambiguous":
            return self._refuse("Ha mais de um indicador para essa pergunta: " + ", ".join(m.title for m in asked["metrics"]) + "."), {}
        if asked["left"]:
            return self._refuse_detail(asked["left"], text), {}
        if kind == "forecast":
            reply = self._forecast(periods)
            return reply, {"kind": "forecast", "metric": None, "months": [n["period"] for n in reply["numbers"]], "chart": None, "values": []}
        metric: Metric = asked["metric"]
        cuts: Cuts = asked["cuts"]
        note = ""
        if follows and focus and focus["kind"] == "metric" and not asked.get("total") and not self._whole(asked):
            kept = self._chart(last, focus["chart"]) if last else None
            if focus["values"] and not (cuts and cuts[0][0] is kept):
                return self._refuse(self.dialog["messages"]["one_at_a_time"]), {}  # the last number was about one value: never drop it
            if focus["months"] and not (periods.months or periods.every):
                if not cuts:
                    periods.months = list(focus["months"])
                elif any(values for _, values in cuts):
                    return self._refuse(self.dialog["messages"]["one_at_a_time"]), {}
                else:
                    note = self.dialog["messages"]["whole_period"].format(cut=self._dimension(cuts[0][0]), month=" e ".join(month_label(m) for m in focus["months"]))
            elif kept and not focus["values"] and periods.months:
                note = self.dialog["messages"]["every_value"].format(cut=self._dimension(kept))
            if len(periods.months) == 1 and periods.months[0].startswith("?") and focus["months"]:
                monthly = self._monthly(metric)
                same = [k for k, _ in self._series(monthly) if k.endswith(periods.months[0][1:])] if monthly else []
                if same:  # without the year: the closest to the month of the conversation
                    periods.months = [min(same, key=lambda k: (_distance(k, focus["months"][-1]), -int(k[:4])))]
        reply = self._metric(metric, periods, cuts)
        if reply["status"] != "answered":
            return reply, focus if periods.months and not cuts and self._monthly(metric) else {}
        if note:
            lines = reply["text"].split("\n")
            reply["text"] = "\n".join([*lines[:-1], note, lines[-1]])
        months = [] if periods.every else [n["period"] for n in reply["numbers"] if "period" in n]
        return reply, {"kind": "metric", "metric": metric.id, "months": months, "chart": cuts[0][0]["id"] if cuts else None, "values": cuts[0][1] if cuts else []}

    def _whole(self, asked: dict[str, Any]) -> bool:
        """The person asked for everything ("and how much did we sell in all?")."""
        return bool(asked["periods"].every and not asked["cuts"]) and "fragment" not in asked
