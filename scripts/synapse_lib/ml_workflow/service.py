"""Predictive ML workflow of a project (config/ml_policy.json).

init (draft spec from a curated dataset) -> train (baseline + candidates on a holdout,
ML QA) -> confirm (model owner, registers the model) -> card (model card) -> monitor
(drift reference). Unsupervised tasks live in unsupervised_project.py (clustering,
anomaly) and association_project.py (association rules)
and add export (segments or anomaly scores to the curated layer). Reports carry metrics and
column names, never rows.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.synapse_lib.data_layers.store import DatasetStore
from scripts.synapse_lib.ml_workflow.association_project import AssociationMixin
from scripts.synapse_lib.column_names import code_columns, is_sensitive
from scripts.synapse_lib.ml_workflow.forecasting_project import ForecastMixin, frequency_of, parse_period
from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError
from scripts.synapse_lib.ml_workflow.forecast_tracking import TrackingMixin, acceptable_error
from scripts.synapse_lib.ml_workflow.unsupervised_project import OWNER_KEYS, UnsupervisedMixin
from scripts.synapse_lib.model_service import ModelService, ModelServiceError
from scripts.synapse_lib.qa.ml_qa import run_ml_qa
from scripts.synapse_lib.schemas.models import ModelTrainingRequest

SYNAPSE_ROOT = Path(__file__).resolve().parents[3]
SPEC_SCHEMA = "synapse-ml-spec.v1"


class MlError(UnsupervisedError):
    pass


def _json_file(root: Path, relative: str) -> dict[str, Any]:
    path = root / relative
    if not path.exists():
        path = SYNAPSE_ROOT / relative
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_policy(root: Path) -> dict[str, Any]:
    return _json_file(root, "config/ml_policy.json")


def _number(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        result = float(str(value).replace(",", "."))
    except ValueError:
        return None
    return result if math.isfinite(result) else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MlProject(UnsupervisedMixin, AssociationMixin, ForecastMixin, TrackingMixin):
    """ML workflow inside one project folder, with that folder's own policies."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.policy = load_policy(self.root)
        self.qa_thresholds = _json_file(self.root, "config/qa_policy.json")["ml_qa"]["thresholds"]
        self.store = DatasetStore(self.root)
        files, outputs = self.policy["project_files"], self.policy["outputs"]
        self.spec_path = self.root / files["spec"]
        self.approval_path = self.root / files["approval"]
        self.evaluation_path = self.root / outputs["evaluation"]
        self.candidate_path = self.root / outputs["candidate"]
        self.card_path = self.root / outputs["model_card"]
        self.reference_path = self.root / outputs["reference"]

    # --- documents ---------------------------------------------------------------------------
    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _write(path: Path, data: dict[str, Any]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def spec(self) -> dict[str, Any]:
        spec = self._read(self.spec_path)
        if spec is None:
            raise MlError(f"missing {self.policy['project_files']['spec']}: run init --dataset <curated> --label <coluna alvo>")
        return spec

    def spec_hash(self) -> str:
        spec = {k: v for k, v in self.spec().items() if k != "instructions" and k not in OWNER_KEYS}
        return hashlib.sha256(json.dumps(spec, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]

    def dataset_version(self) -> str | None:
        return self.store.current_version(self.policy["data"]["layer"], self.spec()["dataset"])

    def evaluation(self) -> dict[str, Any] | None:
        """The evaluation of the current spec and dataset version, or None when it is stale."""
        record = self._read(self.evaluation_path)
        if not record or not self.spec_path.exists():
            return None
        current = record.get("spec_hash") == self.spec_hash() and record.get("dataset", {}).get("version") == self.dataset_version()
        return record if current else None

    def approval(self) -> dict[str, Any] | None:
        record = self._read(self.approval_path)
        if not record or not self.spec_path.exists():
            return None
        current = record.get("spec_hash") == self.spec_hash() and record.get("dataset_version") == self.dataset_version()
        return record if current else None

    # --- init: draft spec ----------------------------------------------------------------------
    @staticmethod
    def _now() -> str:
        return _now()

    def init(self, dataset: str, label: str, force: bool = False, task: str = "", contamination: float | None = None,
             transaction: str = "", item: str = "") -> dict[str, Any]:
        if self.spec_path.exists() and not force:
            raise MlError(f"{self.policy['project_files']['spec']} already exists (use --force to redo the draft)")
        if task and self.is_forecast_task(task):
            return self.init_forecast(dataset, label)
        if task and task != "supervised" and self.unsupervised_task(task) == "association":
            if label:
                raise MlError("association has no target: use --transaction and --item instead of --label")
            return self.init_association(dataset, transaction, item)
        if task and task != "supervised":
            return self.init_unsupervised(dataset, self.unsupervised_task(task), label or None, contamination)
        if not label:
            raise MlError("init needs --label (supervised) or --task clustering|anomaly|association (no target) or --task forecasting")
        data = self.policy["data"]
        header, rows, manifest = self.store.read(data["layer"], dataset)
        if label not in header:
            raise MlError(f"column {label} is not in {dataset}; columns: {', '.join(header)}")
        columns = {name: [row[i] for row in rows] for i, name in enumerate(header)}
        n = max(len(rows), 1)

        def numeric(name: str) -> bool:
            values = [v for v in columns[name] if v not in (None, "")]
            return bool(values) and all(_number(v) is not None for v in values)

        def distinct(name: str) -> int:
            return len({v for v in columns[name] if v not in (None, "")})

        sensitive = [c for c in header if c != label and is_sensitive(c, data["sensitive_column_patterns"])]
        time_column = next((c for c in header if c != label and c.lower() in data["time_column_names"]), None)
        id_like = [c for c in header if c != label and (c.lower() == "id" or c.lower().endswith("_id") or c.lower().startswith("id_"))
                   and distinct(c) / n >= data["id_like_unique_ratio"]]
        id_column = next((c for c in id_like), None)
        label_levels = distinct(label)
        if label_levels == 2:
            problem = "classification"
        elif numeric(label):
            problem = "regression"
        else:
            raise MlError(f"{label} has {label_levels} classes; classification supports exactly two (or use a numeric target)")
        excluded = set(sensitive) | set(id_like) | {label} | ({time_column} if time_column else set())
        excluded |= {c for c in code_columns(header, manifest, data["code_words"]) if c != label and numeric(c)}  # digits that name something
        features = [c for c in header if c not in excluded and numeric(c) and not c.lower().endswith("_id")]
        flags = [c for c in header if c.endswith(tuple(data["technical_flag_suffixes"]))]  # marks of the treatment, not behavior
        segment = next((c for c in header if c not in excluded and c not in flags and not numeric(c) and 2 <= distinct(c) <= data["segment_max_levels"]), None)
        if not features and time_column and problem == "regression":
            problem = "forecasting"
            starts = sorted(d for d in map(parse_period, columns[time_column]) if d)
            if frequency_of(starts):  # one row per month or week: tested on several moments of the past
                return self.init_forecast(dataset, label, time_column)
        if not features and problem != "forecasting":
            raise MlError(f"no numeric feature columns in {dataset} besides ids, time, sensitive columns and the target")
        spec = {
            "schema": SPEC_SCHEMA,
            "name": f"{dataset}_{label}",
            "dataset": dataset,
            "target": label,
            "problem_type": problem,
            "features": features,
            "id_column": id_column,
            "time_column": time_column,
            "segment_column": segment,
            "sensitive_columns": sensitive,
            "algorithms": self.policy["candidates"][problem],
            "primary_metric": self.policy["primary_metric"][problem],
            "split": {"method": "time" if problem == "forecasting" else "random",
                      "test_fraction": self.policy["split"]["test_fraction"], "seed": self.policy["split"]["seed"]},
            "decision": None,
            "success_metric": None,
            "owner": None,
            "instructions": ("Rascunho. Confirme com o dono do modelo: o que o modelo decide (decision), a metrica de sucesso "
                             "(success_metric), quem responde por ele (owner) e se alguma feature so existe depois do evento "
                             "previsto (vazamento). Colunas sensiveis ficam fora das features e so medem justica."),
        }
        self._write(self.spec_path, spec)
        return {"spec": self.policy["project_files"]["spec"], "dataset_version": manifest["version"], "problem_type": problem,
                "features": features, "excluded": sorted(excluded - {label}), "segment_column": segment}

    # --- train: baseline + candidates on a holdout, ML QA --------------------------------------
    def _records(self, spec: dict[str, Any]) -> tuple[list[dict[str, Any]], int, str]:
        header, rows, manifest = self.store.read(self.policy["data"]["layer"], spec["dataset"])
        needed = [spec["target"], *spec["features"]] + ([spec["time_column"]] if spec["problem_type"] == "forecasting" else [])
        missing = [c for c in needed if c not in header]
        if missing:
            raise MlError(f"columns missing from {spec['dataset']}: {', '.join(missing)}")
        records, dropped = [], 0
        for index, row in enumerate(rows):
            raw = dict(zip(header, row, strict=False))
            record: dict[str, Any] = {"_row": index, "_id": raw.get(spec.get("id_column") or "") or index}
            values = {c: _number(raw.get(c)) for c in spec["features"]}
            target = raw.get(spec["target"])
            if spec["problem_type"] != "classification":
                target = _number(target)
            if target in (None, "") or any(v is None for v in values.values()):
                dropped += 1
                continue
            record.update(values)
            record[spec["target"]] = target
            for extra in (spec.get("time_column"), spec.get("segment_column"), *spec.get("sensitive_columns", [])):
                if extra:
                    record[extra] = raw.get(extra)
            records.append(record)
        return records, dropped, manifest["version"]

    @staticmethod
    def _split(records: list[dict[str, Any]], spec: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        fraction, seed = spec["split"]["test_fraction"], spec["split"]["seed"]
        if spec["split"]["method"] == "time":
            ordered = sorted(records, key=lambda r: str(r.get(spec.get("time_column") or "", "")))
            cut = max(1, int(round(len(ordered) * (1 - fraction))))
            return ordered[:cut], ordered[cut:]

        def bucket(record: dict[str, Any]) -> float:
            digest = hashlib.sha256(f"{seed}:{record['_id']}".encode()).hexdigest()
            return int(digest[:8], 16) / 0xFFFFFFFF

        train = [r for r in records if bucket(r) >= fraction]
        test = [r for r in records if bucket(r) < fraction]
        return train, test

    @staticmethod
    def _metrics(problem: str, y: list[Any], pred: list[Any], prob: list[float] | None, classes: list[str]) -> dict[str, float]:
        if problem == "classification":
            positive = classes[1]
            tp = sum(1 for a, b in zip(y, pred, strict=True) if str(a) == positive and str(b) == positive)
            fp = sum(1 for a, b in zip(y, pred, strict=True) if str(a) != positive and str(b) == positive)
            fn = sum(1 for a, b in zip(y, pred, strict=True) if str(a) == positive and str(b) != positive)
            precision = tp / (tp + fp) if tp + fp else 0.0
            recall = tp / (tp + fn) if tp + fn else 0.0
            metrics = {"accuracy": sum(1 for a, b in zip(y, pred, strict=True) if str(a) == str(b)) / len(y),
                       "precision": precision, "recall": recall,
                       "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0}
            if prob is not None:
                metrics["log_loss"] = -sum(math.log(min(max(p if str(a) == positive else 1 - p, 1e-9), 1.0))
                                           for a, p in zip(y, prob, strict=True)) / len(y)
            return {k: round(v, 6) for k, v in metrics.items()}
        errors = [float(b) - float(a) for a, b in zip(y, pred, strict=True)]
        mean = sum(float(a) for a in y) / len(y)
        ss_tot = sum((float(a) - mean) ** 2 for a in y)
        return {"rmse": round(math.sqrt(sum(e * e for e in errors) / len(errors)), 6),
                "mae": round(sum(abs(e) for e in errors) / len(errors), 6),
                "r2": round(1 - sum(e * e for e in errors) / ss_tot, 6) if ss_tot else 0.0}

    def _gain(self, metric: str, model: float, baseline: float) -> float:
        if metric in self.policy["lower_is_better"]:
            return (baseline - model) / abs(baseline) if baseline else (0.0 if model >= baseline else 1.0)
        return (model - baseline) / abs(baseline) if baseline else (1.0 if model > baseline else 0.0)

    def _fit(self, spec: dict[str, Any], algorithm: str, train: list[dict[str, Any]], horizon: int) -> dict[str, Any]:
        request = ModelTrainingRequest.model_validate({
            "model_name": spec["name"], "feature_columns": spec["features"], "target_column": spec["target"],
            "problem_type": spec["problem_type"], "algorithm": algorithm, "time_column": spec.get("time_column"),
            "forecast_window": max(1, horizon), "season_length": int(spec.get("season_length") or 1)})
        artifact, _ = ModelService(self.root).fit(request, train)
        return artifact

    def _predict(self, artifact: dict[str, Any], test: list[dict[str, Any]]) -> tuple[list[Any], list[float] | None]:
        if artifact["problem_type"] == "forecasting":
            return list(artifact["forecast"][: len(test)]), None
        service = ModelService(self.root)
        preds, probs = [], []
        for record in test:
            prediction, details = service.predict_artifact(artifact, {c: record[c] for c in artifact["feature_columns"]})
            preds.append(prediction)
            if "probability" in details:
                probs.append(float(details["probability"]))
        return preds, (probs if artifact["problem_type"] == "classification" else None)

    def _baseline(self, spec: dict[str, Any], train: list[dict[str, Any]], test: list[dict[str, Any]], classes: list[str]) -> list[Any]:
        y = [r[spec["target"]] for r in train]
        if spec["problem_type"] == "classification":
            majority = max(classes, key=lambda c: sum(1 for v in y if str(v) == c))
            return [majority] * len(test)
        if spec["problem_type"] == "forecasting":
            ordered = sorted(train, key=lambda r: str(r.get(spec.get("time_column") or "", "")))
            return [ordered[-1][spec["target"]]] * len(test)
        mean = sum(float(v) for v in y) / len(y)
        return [mean] * len(test)

    def train(self) -> dict[str, Any]:
        spec = self.spec()
        if spec["problem_type"] in self.policy["unsupervised"]["tasks"]:
            return self.train_association(spec) if spec["problem_type"] == "association" else self.train_unsupervised(spec)
        if spec.get("frequency"):
            return self.train_forecast(spec)
        problem, metric, target = spec["problem_type"], spec["primary_metric"], spec["target"]
        records, dropped, version = self._records(spec)
        reasons: list[str] = []
        if len(records) < self.policy["data"]["min_rows"]:
            raise MlError(f"{len(records)} usable rows; the minimum is {self.policy['data']['min_rows']}")
        train, test = self._split(records, spec)
        if not train or not test:
            raise MlError("the split left the train or the test set empty")
        classes = sorted({str(r[target]) for r in records}) if problem == "classification" else []
        y_test = [r[target] for r in test]
        baseline_pred = self._baseline(spec, train, test, classes)
        baseline = {"name": self.policy["baselines"][problem], "metrics": self._metrics(problem, y_test, baseline_pred, None, classes)}
        candidates, artifacts = [], {}
        for algorithm in spec["algorithms"]:
            try:
                artifact = self._fit(spec, algorithm, train, len(test))
            except (ModelServiceError, ValueError) as error:  # pydantic errors are ValueErrors
                candidates.append({"algorithm": algorithm, "error": str(error)})
                continue
            preds, probs = self._predict(artifact, test)
            candidates.append({"algorithm": algorithm, "metrics": self._metrics(problem, y_test, preds, probs, classes)})
            artifacts[algorithm] = (artifact, preds, probs)
        scored = [c for c in candidates if "metrics" in c]
        if not scored:
            raise MlError("no candidate could be trained: " + "; ".join(c["error"] for c in candidates))
        lower = metric in self.policy["lower_is_better"]
        best = sorted(scored, key=lambda c: c["metrics"][metric], reverse=not lower)[0]
        gain = round(self._gain(metric, best["metrics"][metric], baseline["metrics"][metric]), 6)
        if gain < self.policy["gates"]["min_relative_gain_over_baseline"]:
            reasons.append(f"{best['algorithm']} improves {metric} by {gain:.1%} over the baseline; the minimum is "
                           f"{self.policy['gates']['min_relative_gain_over_baseline']:.0%}")
        artifact, preds, probs = artifacts[best["algorithm"]]
        qa = self._qa(spec, train, test, artifact, preds, probs, classes)
        if not qa["passed"]:
            reasons += [f"ML QA: {i['detail']}" for i in qa["issues"] if i["severity"] in {"critical", "high"}]
        record = {
            "schema": "synapse-ml-evaluation.v1",
            "evaluated_at": _now(),
            "spec_hash": self.spec_hash(),
            "problem_type": problem,
            "primary_metric": metric,
            "dataset": {"name": spec["dataset"], "version": version, "rows_used": len(records), "rows_dropped": dropped},
            "split": {"method": spec["split"]["method"], "train": len(train), "test": len(test)},
            "baseline": baseline,
            "candidates": candidates,
            "chosen": {"algorithm": best["algorithm"], "metrics": best["metrics"], "gain_over_baseline": gain},
            "ml_qa": {"checks": qa["checks"], "issues": qa["issues"], "passed": qa["passed"]},
            "passed": not reasons,
            "reasons": reasons,
        }
        self._write(self.evaluation_path, record)
        self._write(self.candidate_path, {"spec_hash": record["spec_hash"], "dataset_version": version, "metrics": best["metrics"],
                                          "artifact": artifact})
        return record

    def _qa(self, spec: dict[str, Any], train: list[dict[str, Any]], test: list[dict[str, Any]], artifact: dict[str, Any],
            preds: list[Any], probs: list[float] | None, classes: list[str]) -> dict[str, Any]:
        target, problem = spec["target"], spec["problem_type"]

        def encoded(value: Any) -> float:
            return (1.0 if str(value) == classes[1] else 0.0) if problem == "classification" else float(value)

        data: dict[str, Any] = {"train_ids": [r["_id"] for r in train], "test_ids": [r["_id"] for r in test]}
        if spec["features"]:
            data.update({"rows": [{**{c: r[c] for c in spec["features"]}, target: encoded(r[target])} for r in train],
                         "features": spec["features"], "target": target})
        if problem == "classification":
            data.update({"y_true": [int(encoded(r[target])) for r in test], "y_pred": [int(encoded(p)) for p in preds], "y_prob": probs})
            if spec.get("segment_column"):
                data["segments"] = [r.get(spec["segment_column"]) for r in test]
            if spec.get("sensitive_columns"):
                data["groups"] = [r.get(spec["sensitive_columns"][0]) for r in test]
        result = run_ml_qa(data, self.qa_thresholds)
        if problem == "classification":
            service = ModelService(self.root)

            def predict(rows: list[dict[str, Any]]) -> list[int]:
                return [int(encoded(service.predict_artifact(artifact, row)[0])) for row in rows]

            robustness = run_ml_qa({"predict": predict, "rows": [{c: r[c] for c in spec["features"]} for r in test],
                                    "numeric_features": spec["features"]}, self.qa_thresholds)
            result["checks"].update(robustness["checks"])
            result["issues"] += robustness["issues"]
        first = self._predict(self._fit(spec, artifact["algorithm"], train, len(test)), test)[0]
        reproducible = [str(round(v, 9)) if isinstance(v, float) else str(v) for v in first] == \
            [str(round(v, 9)) if isinstance(v, float) else str(v) for v in preds]
        result["checks"]["reproducible"] = reproducible
        if not reproducible:
            result["issues"].append({"code": "not_reproducible", "severity": "high", "detail": "retraining with the same seed changed the predictions"})
        result["passed"] = not any(i["severity"] in {"critical", "high"} for i in result["issues"])
        return result

    # --- confirm, card, monitor ----------------------------------------------------------------
    def confirm(self, approver: str) -> dict[str, Any]:
        approver = (approver or "").strip()
        if not approver:
            raise MlError("confirm needs --approver (the model owner)")
        evaluation = self.evaluation()
        if evaluation is None:
            raise MlError("no evaluation for the current spec and dataset version: run train first")
        if not evaluation["passed"]:
            raise MlError("the evaluation must pass before the approval: " + "; ".join(evaluation["reasons"]))
        candidate = self._read(self.candidate_path) or {}
        if candidate.get("spec_hash") != evaluation["spec_hash"]:
            raise MlError("the candidate model does not match the evaluation: run train again")
        spec = self.spec()
        if spec["problem_type"] in self.policy["unsupervised"]["tasks"]:
            missing = self.owner_check(spec, evaluation)
            if missing:
                raise MlError("the owner's part is missing: " + "; ".join(missing))
        if spec.get("frequency"):
            acceptable_error(spec)  # a wrong limit is refused before anything is registered
        registered = ModelService(self.root).register(candidate["artifact"], evaluation["chosen"]["metrics"], {
            "approved_by": approver, "spec_hash": evaluation["spec_hash"], "dataset": spec["dataset"],
            "dataset_version": evaluation["dataset"]["version"],
            "metrics_scope": "holdout" if evaluation["split"]["test"] else "full dataset (unsupervised)"})
        record = {"confirmed_by": approver, "confirmed_at": _now(), "spec_hash": evaluation["spec_hash"],
                  "dataset_version": evaluation["dataset"]["version"], "model_id": registered["model_id"],
                  "algorithm": evaluation["chosen"]["algorithm"], "metrics": evaluation["chosen"]["metrics"]}
        if spec["problem_type"] in self.policy["unsupervised"]["tasks"]:  # what the owner decided, frozen with the approval
            record["owner_decisions"] = {key: spec[key] for key in OWNER_KEYS if key in spec}
        self._write(self.approval_path, record)
        if spec.get("frequency"):
            self.remember_forecast(spec, evaluation, record)
        return record

    def _approved(self) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        approval, evaluation = self.approval(), self.evaluation()
        if approval is None or evaluation is None:
            raise MlError("the model needs the owner's approval for the current version: run confirm --approver first")
        return self.spec(), evaluation, approval

    def card(self) -> Path:
        spec, evaluation, approval = self._approved()
        if spec["problem_type"] in self.policy["unsupervised"]["tasks"]:
            self.card_path.parent.mkdir(parents=True, exist_ok=True)
            card = self.card_association_lines if spec["problem_type"] == "association" else self.card_unsupervised_lines
            self.card_path.write_text("\n".join(card(spec, evaluation, approval)), encoding="utf-8")
            return self.card_path
        chosen, baseline = evaluation["chosen"], evaluation["baseline"]
        qa = evaluation["ml_qa"]
        lines = [
            f"# Model card: {spec['name']}", "",
            f"- Modelo registrado: `{approval['model_id']}` ({chosen['algorithm']}), aprovado por {approval['confirmed_by']} em {approval['confirmed_at']}",
            f"- Decisao apoiada: {spec.get('decision') or 'a confirmar com o dono do modelo'}",
            f"- Metrica de sucesso: {spec.get('success_metric') or 'a confirmar'}; dono: {spec.get('owner') or approval['confirmed_by']}", "",
            "## Dados", "",
            f"- Dataset curado `{spec['dataset']}` versao `{evaluation['dataset']['version']}`: {evaluation['dataset']['rows_used']} linhas usadas, "
            f"{evaluation['dataset']['rows_dropped']} descartadas por valor ausente",
            f"- Alvo: `{spec['target']}` ({spec['problem_type']}); features: {', '.join(spec['features']) or 'serie temporal'}",
            f"- Fora das features: id `{spec.get('id_column')}`, tempo `{spec.get('time_column')}`, sensiveis {spec.get('sensitive_columns') or 'nenhuma'}",
            f"- Divisao {evaluation['split']['method']}: {evaluation['split']['train']} treino, {evaluation['split']['test']} teste (holdout)", "",
            "## Desempenho no holdout", "",
            "| Modelo | " + " | ".join(chosen["metrics"]) + " |",
            "|---|" + "---|" * len(chosen["metrics"]),
            f"| baseline ({baseline['name']}) | " + " | ".join(str(baseline["metrics"].get(k, "-")) for k in chosen["metrics"]) + " |",
        ]
        lines += [f"| {c['algorithm']} | " + " | ".join(str(c["metrics"].get(k, "-")) for k in chosen["metrics"]) + " |"
                  for c in evaluation["candidates"] if "metrics" in c]
        if spec.get("frequency"):
            lines += self.card_forecast_lines(spec, evaluation)
        lines += ["", f"Ganho do escolhido sobre o baseline em {evaluation['primary_metric']}: {chosen['gain_over_baseline']:.1%}.", "",
                  "## QA de ML", ""]
        lines += [f"- {name}: {value}" for name, value in qa["checks"].items()]
        lines += [f"- limitacao ({i['severity']}): {i['detail']}" for i in qa["issues"]] or ["- sem problemas encontrados"]
        lines += ["", "## Monitoramento", "", f"- Drift: `{self.policy['monitoring']['drift_command']}`",
                  f"- {self.policy['monitoring']['rule']}", ""]
        self.card_path.parent.mkdir(parents=True, exist_ok=True)
        self.card_path.write_text("\n".join(lines), encoding="utf-8")
        return self.card_path

    def monitor(self, dataset: str = "") -> dict[str, Any]:
        spec, _, approval = self._approved()
        if spec["problem_type"] == "association":
            return self.monitor_association(dataset)
        if dataset:
            raise MlError("monitor --dataset is for association rules; the other models use synapse_ci.py drift")
        if spec["problem_type"] in self.policy["unsupervised"]["tasks"]:
            train, _, version = self.records_unsupervised(spec)
            candidate = self._read(self.candidate_path) or {}
            assigned = candidate.get("assignments") or {}
            output = "segment" if spec["problem_type"] == "clustering" else "anomaly_score"
            for record in train:  # segments as categories ("s0", "s1"...) so drift uses the categorical PSI
                value = assigned.get(str(record["_row"]))
                record[output] = f"s{value}" if output == "segment" and value is not None else value
            columns = [*spec["features"], output]
        elif spec.get("frequency"):
            y, _, _, version = self.series_of(spec)
            train, columns = [{spec["target"]: float(v)} for v in y], [spec["target"]]
        else:
            records, _, version = self._records(spec)
            train, _ = self._split(records, spec)
            columns = spec["features"] or [spec["target"]]
        self.reference_path.parent.mkdir(parents=True, exist_ok=True)
        with self.reference_path.open("w", encoding="utf-8") as handle:
            for record in train:
                handle.write(json.dumps({c: record[c] for c in columns}) + "\n")
        return {"reference": self.policy["outputs"]["reference"], "rows": len(train), "columns": columns, "model_id": approval["model_id"],
                "dataset_version": version, "drift_command": self.policy["monitoring"]["drift_command"]}


def safe_name(value: str) -> bool:
    return bool(re.match(r"^[A-Za-z0-9_]{1,64}$", value or ""))
