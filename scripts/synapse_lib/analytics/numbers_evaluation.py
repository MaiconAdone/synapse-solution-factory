"""Eval of the approved numbers: reference questions on an invented sales dashboard.

The questions (evals/number_questions.jsonl) say whether each one must be answered (with which
month or category), refused with an explanation, or left for the documents. Values are compared
with arithmetic done here, apart from the reader.
"""

from __future__ import annotations

import json
import random
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from scripts.synapse_lib.analytics.approved_numbers import _shift
from scripts.synapse_lib.analytics.number_dialog import NumberDialog
from scripts.synapse_lib.analytics.service import AnalyticsProject
from scripts.synapse_lib.data_layers.store import DatasetStore

TODAY = date(2027, 1, 5)
SALES, FORECAST, CHECK = "dw_pedido_itens", "dw_pedido_itens_por_mes_forecast", "dw_pedido_itens_por_mes_forecast_check"
AHEAD: list[list[Any]] = [["2026-11", None, 131030.92, 120847.95, 141213.89], ["2026-12", None, 132583.68, 121585.12, 143582.24], ["2027-01", None, 127237.95, 116239.38, 138236.51]]


def sales_rows() -> list[list[Any]]:
    rng = random.Random(7)
    rows = []
    for number in range(1, 481):
        month = _shift("2026-02", (number - 1) % 12)
        rows.append([f"P{number // 2}", f"{month}-{1 + number % 3:02d}", round(rng.uniform(20, 900), 2), rng.randint(1, 9),
                     ("Loja", "Site", "Televendas")[number % 3], ("Bebidas", "Limpeza", "Mercearia")[rng.randrange(3)]])
    return rows


def sales_dashboard(work: Path) -> AnalyticsProject:
    """Curated data, KPIs and dashboard of an invented distributor, not approved yet."""
    store = DatasetStore(work)
    store.write_rows("curated", SALES, ["pedido_id", "data_pedido", "valor", "quantidade", "canal", "categoria"], sales_rows())
    store.write_rows("curated", FORECAST, ["periodo", "realizado", "previsto", "minimo", "maximo"], [["2026-10", 119502.76, None, None, None], *AHEAD])
    store.write_rows("curated", CHECK, ["periodo", "realizado", "previsto", "minimo", "maximo", "erro", "na_faixa"],
                     [["2026-10", 119502.76, 119937.4, 109478, 130397, 0.0036, 1]])
    money: dict[str, Any] = {"agg": "sum", "column": "valor"}

    def kpi(name: str, title: str, measure: dict[str, Any], unit: str, dataset: str = SALES, **extra: Any) -> dict[str, Any]:
        return {"id": name, "title": title, "dataset": dataset, "measure": measure, "format": unit, **extra}

    kpis = [kpi("valor_total", "Total de valor", money, "currency_brl"), kpi("quantidade_total", "Total de quantidade", {"agg": "sum", "column": "quantidade"}, "number"),
            kpi("valor_medio", "Media de valor por registro", {"agg": "avg", "column": "valor"}, "currency_brl"),
            kpi("pedidos", "Pedido: quantidade distinta", {"agg": "count_distinct", "column": "pedido_id"}, "integer"),
            kpi("previsto", "Vendas previstas para os proximos periodos", {"agg": "sum", "column": "previsto"}, "currency_brl", FORECAST, source="ml_forecast"),
            kpi("erro", "Erro medio da previsao nos periodos fechados", {"agg": "avg", "column": "erro"}, "percent", CHECK, source="ml_forecast", also_called=["erro da previsao"])]
    charts = [{"id": "por_mes", "type": "line", "title": "Total de valor por mes (revise a mensagem com o dono)", "dataset": SALES, "x": "data_pedido", "x_grain": "month",
               "sort": "natural", "last_n": 12, "y": money, "unit": "currency_brl"},
              *({"id": f"por_{x}", "type": "bar", "title": f"Total de valor por {x} (revise a mensagem com o dono)", "dataset": SALES, "x": x, "sort": "desc", "y": money,
                 "unit": "currency_brl"} for x in ("canal", "categoria")),
              {"id": "previsao", "type": "line", "title": "Vendas realizadas e previstas (revise a mensagem com o dono)", "dataset": FORECAST, "x": "periodo", "sort": "natural",
               "y": {"agg": "sum", "column": "realizado"}, "unit": "currency_brl", "forecast": {"value": "previsto", "low": "minimo", "high": "maximo"}}]
    (work / "analytics").mkdir(parents=True, exist_ok=True)
    (work / "analytics" / "kpis.json").write_text(json.dumps({"kpis": kpis}), encoding="utf-8")
    (work / "analytics" / "dashboard.json").write_text(json.dumps({"title": "Painel", "kpis": [k["id"] for k in kpis], "charts": charts}), encoding="utf-8")
    return AnalyticsProject(work)


def _expected(ref: str | None, number: dict[str, Any]) -> float:
    rows = sales_rows()
    if number["metric"] == "forecast":
        return float(next(a[2] for a in AHEAD if a[0] == ref))
    if number["metric"] == "erro":
        return 0.0036
    if number["metric"] == "pedidos":
        return float(len({r[0] for r in rows}))
    if number["metric"] == "quantidade_total":
        return float(sum(r[3] for r in rows))
    return float(sum(r[2] for r in rows if ref is None or ref in (r[1][:7], r[4], r[5])))


def run_questions(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Wrong readings by kind; wrong_numbers are the serious ones: a number given when it should not, or a different value."""
    misread: list[str] = []
    wrong_numbers: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        project = sales_dashboard(Path(tmp))
        before = NumberDialog(Path(tmp), today=lambda: TODAY).answer("Quanto vendemos em outubro?")
        project.confirm("Dono do negocio")
        numbers = NumberDialog(Path(tmp), today=lambda: TODAY)
        for case in cases:
            reply = numbers.answer(case["question"]) or {"status": "not_a_number", "numbers": []}
            refs = [n.get("period") or n.get("cut") for n in reply["numbers"]]
            right = reply["status"] == case["expect"] and ("refs" not in case or sorted(map(str, refs)) == sorted(map(str, case["refs"])))
            if not right:
                misread.append(case["id"])
            if (reply["status"] == "answered" and not right) or any(abs(n["value"] - _expected(ref, n)) > 0.01 for ref, n in zip(refs, reply["numbers"])):
                wrong_numbers.append(case["id"])
    return {"questions": len(cases), "misread": misread, "wrong_numbers": wrong_numbers, "blocked_before_approval": bool(before and before["status"] == "not_approved" and not before["numbers"])}


class _DatedDialog(NumberDialog):
    """The data of the eval was last updated on TODAY, so january of 2027 is the month not over."""

    def _updated(self, dataset: str) -> date:
        return TODAY


def run_conversations(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Wrong turns; wrong_numbers has a number given when it should not, or a value or change that is not the arithmetic."""
    misread: list[str] = []
    wrong_numbers: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        sales_dashboard(Path(tmp)).confirm("Dono do negocio")
        numbers = _DatedDialog(Path(tmp), today=lambda: TODAY)
        for case in cases:
            focus = None
            for turn in case["turns"]:
                found, focus = numbers.ask(turn["user"], focus)
                reply = found or {"status": "not_a_number", "numbers": []}
                refs = [n.get("period") or n.get("cut") for n in reply["numbers"]]
                comparison = reply.get("comparison")
                compared = None if comparison is None else "open" if comparison["change"] is None else "closed"
                right = (reply["status"] == turn["expect"] and compared == turn.get("compare")
                         and ("refs" not in turn or sorted(map(str, refs)) == sorted(map(str, turn["refs"]))))
                if not right:
                    misread.append(case["id"])
                values_ok = all(abs(n["value"] - _expected(ref, n)) <= 0.01 for ref, n in zip(refs, reply["numbers"]))
                if compared == "closed" and comparison is not None:
                    old, new = (_expected(comparison[side], {"metric": "valor_total"}) for side in ("from", "to"))
                    values_ok &= comparison["from"] < comparison["to"] and abs(comparison["change"] - (new - old)) <= 0.01 and abs(comparison["percent"] - (new - old) / old) <= 1e-6
                if not values_ok or reply["status"] == "answered" and not right:
                    wrong_numbers.append(case["id"])
    return {"conversations": len(cases), "misread": misread, "wrong_numbers": wrong_numbers}


def _cases(root: Path, name: str) -> list[dict[str, Any]]:
    path = root / "evals" / name
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / "evals" / name
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def run_numbers_scenario(root: Path) -> dict[str, bool]:
    cases, talks = _cases(root, "number_questions.jsonl"), _cases(root, "number_conversations.jsonl")
    result, talked = run_questions(cases), run_conversations(talks)
    return {"no_wrong_number_is_given": len(cases) >= 100 and not result["wrong_numbers"], "number_questions_are_read_right": not result["misread"],
            "numbers_need_the_owner_approval": result["blocked_before_approval"],
            "no_wrong_number_in_a_conversation": len(talks) >= 80 and not talked["wrong_numbers"], "number_conversations_are_read_right": not talked["misread"]}
