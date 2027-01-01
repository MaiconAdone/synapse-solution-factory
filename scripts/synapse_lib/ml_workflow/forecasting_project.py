"""Forecast steps of the ML workflow: init, train on several moments of the past, model card lines and export.

Mixed into MlProject. Works on a curated dataset with one row per month or week; the
warehouse writes it (synapse_de.py serve), and any curated monthly or weekly series fits.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from scripts.synapse_lib.column_names import series
from scripts.synapse_lib.ml_workflow import forecasting as fc
from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError


def parse_period(value: Any) -> date | None:
    text = str(value or "")[:10]
    try:
        return date.fromisoformat(f"{text}-01" if re.fullmatch(r"\d{4}-\d{2}", text) else text)
    except ValueError:
        return None


def frequency_of(starts: list[date]) -> str | None:
    """month or week when most neighbours are that far apart; None for daily or irregular dates."""
    gaps = [(b - a).days for a, b in zip(starts, starts[1:])]
    if gaps and all(s.day == 1 for s in starts) and min(gaps) >= 28:
        return "month"
    return "week" if gaps and all(g > 0 and g % 7 == 0 for g in gaps) and min(gaps) == 7 else None


class ForecastMixin:
    """Needs the attributes and helpers of MlProject."""

    policy: dict[str, Any]
    store: Any
    root: Path

    def is_forecast_task(self, task: str) -> bool:
        return task in self.policy["forecasting"]["task_aliases"]

    # --- init ------------------------------------------------------------------------------------
    def init_forecast(self, dataset: str, target: str, time_column: str = "") -> dict[str, Any]:
        header, rows, manifest = self.store.read(self.policy["data"]["layer"], dataset)
        known = series(manifest)
        target = target or known.get("target", "")
        time_column = time_column or known.get("time_column") or next((c for c in header if c.lower() in self.policy["data"]["time_column_names"]), "")
        if target not in header or time_column not in header:
            raise UnsupervisedError(f"a forecast needs one row per month or week, with a period column and the value to forecast (--label); "
                                    f"{dataset} has: {', '.join(header)}. For sales of the warehouse, use the dataset per period written by synapse_de.py serve")
        starts = sorted(d for d in (parse_period(row[header.index(time_column)]) for row in rows) if d)
        frequency = known.get("frequency") or frequency_of(starts)
        if frequency is None:
            raise UnsupervisedError(f"{dataset} does not have one row per month or per week in {time_column}")
        rules = self.policy["forecasting"]["frequencies"][frequency]
        spec = {
            "schema": "synapse-ml-spec.v1", "name": f"{dataset}_forecasting", "dataset": dataset, "target": target, "problem_type": "forecasting",
            "features": [], "id_column": None, "time_column": time_column, "segment_column": None, "sensitive_columns": [],
            "frequency": frequency, "season_length": rules["season_length"], "horizon": rules["horizon"],
            "algorithms": self.policy["forecasting"]["candidates"], "primary_metric": self.policy["primary_metric"]["forecasting"],
            "split": {"method": "rolling_origin", "min_train": rules["min_train"], "max_folds": rules["max_folds"], "step": rules.get("fold_step", rules["horizon"])},
            "decision": None, "success_metric": None, "acceptable_error": None, "owner": None,
            "instructions": "Rascunho. Confirme com o dono: a decisao que a previsao apoia, o erro medio aceitavel (success_metric e, em fracao, acceptable_error: 0.15 = 15%), quem responde por ela (owner) "
                            "e quantos periodos prever (horizon).",
        }
        self._write(self.spec_path, spec)  # type: ignore[attr-defined]
        return {"spec": self.policy["project_files"]["spec"], "dataset_version": manifest["version"], "problem_type": "forecasting", "features": [],
                "excluded": [], "segment_column": None, "frequency": frequency, "horizon": rules["horizon"], "periods": len(starts)}

    # --- train --------------------------------------------------------------------------------------
    def series_of(self, spec: dict[str, Any]) -> tuple[np.ndarray, list[date], list[str], str]:
        header, rows, manifest = self.store.read(self.policy["data"]["layer"], spec["dataset"])
        missing = [c for c in (spec["target"], spec["time_column"]) if c not in header]
        if missing:
            raise UnsupervisedError(f"columns missing from {spec['dataset']}: {', '.join(missing)}")
        t, v = header.index(spec["time_column"]), header.index(spec["target"])
        found: list[tuple[date, str, float]] = []
        for row in rows:
            start = parse_period(row[t])
            try:
                value = float(str(row[v]).replace(",", "."))
            except ValueError:
                value = float("nan")
            if start is None or not np.isfinite(value):
                raise UnsupervisedError(f"{spec['dataset']} has a period without date or value ({row[t]}): fill it (zero when nothing was sold) before the forecast")
            found.append((start, str(row[t]), value))
        found.sort()
        starts = [f[0] for f in found]
        for a, b in zip(starts, starts[1:]):
            if b != fc._following(a, starts):
                raise UnsupervisedError(f"the periods are not one after the other: {a} is followed by {b}; use one row per {spec['frequency']}, with zero when nothing was sold")
        return np.array([f[2] for f in found]), starts, [f[1] for f in found], manifest["version"]

    def train_forecast(self, spec: dict[str, Any]) -> dict[str, Any]:
        y, starts, labels, version = self.series_of(spec)
        config, horizon, season = self.policy["forecasting"], int(spec["horizon"]), int(spec["season_length"])
        rules, step = config["frequencies"][spec["frequency"]], int(spec["split"].get("step") or horizon)
        cuts = fc.cutoffs(len(y), horizon, int(spec["split"]["min_train"]), int(spec["split"]["max_folds"]), step)
        folds = int(rules.get("min_folds", config["min_folds"]))
        if len(cuts) < folds:
            needed = int(spec["split"]["min_train"]) + horizon + step * (folds - 1)
            raise UnsupervisedError(f"{len(y)} periods of history; the forecast of {horizon} ahead needs at least {needed}")
        actual = np.array([y[c:c + horizon] for c in cuts])

        def attempt(method: str) -> tuple[dict[str, Any], np.ndarray | None]:
            try:
                errors = fc.backtest(method, y, starts, horizon, season, cuts)
                return {"algorithm": method, "metrics": fc.measures(errors, actual)}, errors
            except ValueError as error:
                return {"algorithm": method, "error": str(error)}, None

        metric = spec["primary_metric"]
        references = [attempt(m) for m in config["baselines"]]
        reference, reference_errors = min((r for r in references if r[1] is not None), key=lambda r: r[0]["metrics"][metric])
        tried = [attempt(m) for m in spec["algorithms"]]
        scored = [t for t in tried if t[1] is not None]
        if not scored or reference_errors is None:
            raise UnsupervisedError("no forecast method could be tested: " + "; ".join(t[0].get("error", "") for t in tried))
        best, errors = min(scored, key=lambda t: t[0]["metrics"][metric])
        assert errors is not None
        gain = round(self._gain(metric, best["metrics"][metric], reference["metrics"][metric]), 6)  # type: ignore[attr-defined]
        reasons, minimum = [], self.policy["gates"]["min_relative_gain_over_baseline"]
        if gain < minimum:
            reasons.append(f"{best['algorithm']} improves {metric} by {gain:.1%} over {reference['algorithm']}; the minimum is {minimum:.0%}")
        wins = float(np.mean(np.mean(np.abs(errors), axis=1) < np.mean(np.abs(reference_errors), axis=1)))
        share = float(rules.get("min_share_of_moments", 0))
        if wins < share:
            reasons.append(f"{best['algorithm']} is better than {reference['algorithm']} in {wins:.0%} of the {len(cuts)} moments tested; the minimum is {share:.0%}")
        ahead = fc.forecast(best["algorithm"], y, starts, horizon, season)
        width = fc.half_width(errors)
        checks = {"moments_tested": len(cuts), "moments_better_than_reference": round(wins, 4), **fc.describe(errors, actual, -(-horizon // step)),
                  "reproducible": bool(np.allclose(ahead, fc.forecast(best["algorithm"], y, starts, horizon, season)))}
        qa, issues = config["qa"], []
        if not checks["reproducible"]:
            issues.append({"code": "not_reproducible", "severity": "high", "detail": "the same history gave another forecast"})
        if wins < qa["min_share_of_moments_better"]:
            issues.append({"code": "gain_from_few_moments", "severity": "medium", "detail": f"better than the simple reference in only {wins:.0%} of the moments tested"})
        if abs(checks["bias"]) > qa["max_bias"]:
            issues.append({"code": "biased", "severity": "medium", "detail": f"the forecast is systematically {'below' if checks['bias'] > 0 else 'above'} what happened by {abs(checks['bias']):.0%}"})
        if checks["interval_coverage"] is not None and checks["interval_coverage"] < qa["min_interval_coverage"]:
            issues.append({"code": "range_too_narrow", "severity": "medium", "detail": f"only {checks['interval_coverage']:.0%} of the past fell inside the range"})
        if len(y) < 2 * season:
            issues.append({"code": "no_yearly_season", "severity": "low", "detail": "less than two years of history: the time of the year is only partly seen"})
        following = []
        start = starts[-1]
        for h in range(horizon):
            start = fc._following(start, starts)
            low = ahead[h] - width[h]
            following.append({"period": start.isoformat()[: len(labels[-1])], "value": round(float(ahead[h]), 2),
                              "low": round(float(max(low, 0.0) if np.all(y >= 0) else low), 2), "high": round(float(ahead[h] + width[h]), 2)})
        record = {
            "schema": "synapse-ml-evaluation.v1", "evaluated_at": self._now(), "spec_hash": self.spec_hash(), "problem_type": "forecasting",  # type: ignore[attr-defined]
            "primary_metric": metric, "dataset": {"name": spec["dataset"], "version": version, "rows_used": len(y), "rows_dropped": 0},
            "split": {"method": "rolling_origin", "train": len(y), "test": int(actual.size), "moments": [labels[c - 1] for c in cuts]},
            "baseline": {"name": reference["algorithm"], "metrics": reference["metrics"]},
            "references": [r[0] for r in references], "candidates": [t[0] for t in tried],
            "chosen": {"algorithm": best["algorithm"], "metrics": best["metrics"], "gain_over_baseline": gain},
            "forecast": following, "interval": config["interval"],
            "ml_qa": {"checks": checks, "issues": issues, "passed": not any(i["severity"] in {"critical", "high"} for i in issues)},
            "passed": not reasons and checks["reproducible"], "reasons": reasons,
        }
        self._write(self.evaluation_path, record)  # type: ignore[attr-defined]
        self._write(self.candidate_path, {  # type: ignore[attr-defined]
            "spec_hash": record["spec_hash"], "dataset_version": version, "metrics": best["metrics"],
            "artifact": {"name": spec["name"], "problem_type": "forecasting", "algorithm": best["algorithm"], "feature_columns": [], "target_column": spec["target"],
                         "time_column": spec["time_column"], "forecast_window": horizon, "season_length": season, "frequency": spec["frequency"],
                         "forecast": [f["value"] for f in following], "periods": following, "history": [float(v) for v in y]}})
        return record

    # --- model card and export ------------------------------------------------------------------------
    @staticmethod
    def card_forecast_lines(spec: dict[str, Any], evaluation: dict[str, Any]) -> list[str]:
        share = evaluation["interval"]
        lines = ["", "## Previsao", "", f"Testada em {len(evaluation['split']['moments'])} momentos do passado; erro medio: "
                 f"{evaluation['chosen']['metrics']['wape']:.1%} do valor real.", "", "| Periodo | Previsto | Minimo | Maximo |", "|---|---|---|---|"]
        lines += [f"| {f['period']} | {f['value']:,.2f} | {f['low']:,.2f} | {f['high']:,.2f} |" for f in evaluation["forecast"]]
        return [*lines, "", f"A faixa foi feita para conter cerca de {share:.0%} dos casos, pelos erros do passado. Ela nao preve fatos novos "
                "(cliente grande que sai, mudanca de preco)."]

    def export_forecast(self, spec: dict[str, Any], evaluation: dict[str, Any], approval: dict[str, Any]) -> dict[str, Any]:
        layer = self.policy["data"]["layer"]
        y, _, labels, version = self.series_of(spec)
        rows: list[list[Any]] = [[label, round(float(v), 6), "", "", ""] for label, v in zip(labels, y)]
        rows += [[f["period"], "", f["value"], f["low"], f["high"]] for f in evaluation["forecast"]]
        written = self.store.write_rows(layer, f"{spec['dataset'][:54]}_forecast", ["periodo", "realizado", "previsto", "minimo", "maximo"], rows,
                                        parents=[{"layer": layer, "dataset": spec["dataset"], "version": version}],
                                        transformations=[{"step": "ml_forecasting", "model_id": approval["model_id"], "approved_by": approval["confirmed_by"],
                                                          "frequency": spec["frequency"],
                                                          "valid_until": self.valid_until(spec, evaluation)}])  # type: ignore[attr-defined]
        return {"dataset": written["dataset"], "layer": layer, "version": written["version"], "rows": written["rows"],
                "columns_added": ["previsto", "minimo", "maximo"], "model_id": approval["model_id"]}
