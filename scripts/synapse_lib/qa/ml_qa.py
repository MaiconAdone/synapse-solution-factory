"""ML QA checks (config/qa_policy.json -> ml_qa), model-agnostic and stdlib-only.

A project passes its test data, labels, predictions/probabilities and, when
available, a predict function and a reproduce function:

- split leakage: ids shared between train and test;
- target leakage: a feature that (almost) equals the target;
- segment gap: accuracy of the worst segment far below the overall accuracy
  (slice-based evaluation);
- calibration: expected calibration error of the probabilities;
- fairness: positive-rate and true-positive-rate gaps between groups;
- robustness: predictions flipping under small numeric perturbations;
- reproducibility: two runs with the same seed must match.
"""

from __future__ import annotations

import math
import random
import statistics
from typing import Any, Callable

Row = dict[str, Any]


def _accuracy(y_true: list[int], y_pred: list[int]) -> float:
    return sum(1 for a, b in zip(y_true, y_pred) if a == b) / len(y_true) if y_true else 0.0


def split_leakage(train_ids: list[Any], test_ids: list[Any]) -> float:
    test = set(test_ids)
    return len(test & set(train_ids)) / len(test) if test else 0.0


def target_leakage(rows: list[Row], features: list[str], target: str, threshold: float) -> list[str]:
    leaked = []
    y = [float(row[target]) for row in rows]
    for feature in features:
        values = [row.get(feature) for row in rows]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            continue
        x = [float(v) for v in values]  # type: ignore[arg-type]
        if statistics.pstdev(x) == 0 or statistics.pstdev(y) == 0:
            continue
        if abs(statistics.correlation(x, y)) >= threshold:
            leaked.append(feature)
    return leaked


def segment_accuracy(y_true: list[int], y_pred: list[int], segments: list[Any], min_size: int) -> dict[str, float]:
    groups: dict[str, list[int]] = {}
    for index, segment in enumerate(segments):
        groups.setdefault(str(segment), []).append(index)
    return {
        name: _accuracy([y_true[i] for i in idx], [y_pred[i] for i in idx])
        for name, idx in groups.items()
        if len(idx) >= min_size
    }


def expected_calibration_error(y_true: list[int], probabilities: list[float], bins: int) -> float:
    total = len(y_true)
    error = 0.0
    for b in range(bins):
        low, high = b / bins, (b + 1) / bins
        idx = [i for i, p in enumerate(probabilities) if (low <= p < high) or (b == bins - 1 and p == 1.0)]
        if idx:
            confidence = sum(probabilities[i] for i in idx) / len(idx)
            observed = sum(y_true[i] for i in idx) / len(idx)
            error += len(idx) / total * abs(confidence - observed)
    return error


def fairness_gaps(y_true: list[int], y_pred: list[int], groups: list[Any]) -> dict[str, float]:
    by_group: dict[str, list[int]] = {}
    for index, group in enumerate(groups):
        by_group.setdefault(str(group), []).append(index)
    positive_rate, tpr = {}, {}
    for name, idx in by_group.items():
        positive_rate[name] = sum(y_pred[i] for i in idx) / len(idx)
        positives = [i for i in idx if y_true[i] == 1]
        if positives:
            tpr[name] = sum(y_pred[i] for i in positives) / len(positives)
    return {
        "demographic_parity_gap": max(positive_rate.values()) - min(positive_rate.values()) if len(positive_rate) > 1 else 0.0,
        "equal_opportunity_gap": max(tpr.values()) - min(tpr.values()) if len(tpr) > 1 else 0.0,
    }


def flip_rate(predict: Callable[[list[Row]], list[int]], rows: list[Row], numeric: list[str], noise: float, seed: int = 7) -> float:
    rng = random.Random(seed)
    perturbed = [
        {key: (value * (1 + rng.uniform(-noise, noise)) if key in numeric and isinstance(value, (int, float)) else value) for key, value in row.items()}
        for row in rows
    ]
    before, after = predict(rows), predict(perturbed)
    return sum(1 for a, b in zip(before, after) if a != b) / len(rows) if rows else 0.0


def run_ml_qa(data: dict[str, Any], thresholds: dict[str, Any]) -> dict[str, Any]:
    """Return {checks: {name: metric}, issues: [...], passed}. Missing inputs skip their check."""
    issues: list[dict[str, Any]] = []
    checks: dict[str, Any] = {}

    def flag(code: str, severity: str, detail: str) -> None:
        issues.append({"code": code, "severity": severity, "detail": detail})

    if "train_ids" in data and "test_ids" in data:
        rate = split_leakage(data["train_ids"], data["test_ids"])
        checks["split_leakage_rate"] = rate
        if rate > thresholds["split_leakage_max"]:
            flag("split_leakage", "critical", f"{rate:.1%} of the test ids are also in training")
    if "rows" in data and "target" in data:
        leaked = target_leakage(data["rows"], data.get("features", []), data["target"], thresholds["target_correlation_max"])
        checks["target_leakage_features"] = leaked
        if leaked:
            flag("target_leakage", "critical", f"features nearly equal to the target: {', '.join(leaked)}")
    y_true, y_pred = data.get("y_true"), data.get("y_pred")
    if y_true and y_pred:
        overall = _accuracy(y_true, y_pred)
        checks["accuracy"] = overall
        if data.get("segments"):
            per_segment = segment_accuracy(y_true, y_pred, data["segments"], thresholds["segment_min_size"])
            gap = overall - min(per_segment.values()) if per_segment else 0.0
            checks["segment_gap"] = gap
            if gap > thresholds["segment_gap_max"]:
                worst = min(per_segment, key=lambda name: per_segment[name])
                flag("segment_gap", "high", f"segment {worst} is {gap:.1%} below the overall accuracy")
        if data.get("groups"):
            gaps = fairness_gaps(y_true, y_pred, data["groups"])
            checks.update(gaps)
            if gaps["demographic_parity_gap"] > thresholds["demographic_parity_gap_max"] or gaps["equal_opportunity_gap"] > thresholds["equal_opportunity_gap_max"]:
                flag("fairness_gap", "high", f"group gaps: parity {gaps['demographic_parity_gap']:.1%}, opportunity {gaps['equal_opportunity_gap']:.1%}")
    if y_true and data.get("y_prob"):
        ece = expected_calibration_error(y_true, data["y_prob"], thresholds["calibration_bins"])
        checks["expected_calibration_error"] = ece
        if ece > thresholds["calibration_ece_max"]:
            flag("miscalibration", "medium", f"expected calibration error {ece:.3f}")
    if data.get("predict") and data.get("rows"):
        rate = flip_rate(data["predict"], data["rows"], data.get("numeric_features", []), thresholds["robustness_noise"])
        checks["robustness_flip_rate"] = rate
        if rate > thresholds["robustness_flip_rate_max"]:
            flag("not_robust", "medium", f"{rate:.1%} of predictions flip under {thresholds['robustness_noise']:.0%} noise")
    if data.get("reproduce"):
        first, second = data["reproduce"](), data["reproduce"]()
        checks["reproducible"] = first == second
        if first != second:
            flag("not_reproducible", "high", "two runs with the same seed produced different predictions")
    return {"checks": checks, "issues": issues, "passed": not any(i["severity"] in {"critical", "high"} for i in issues)}


# --- planted-defect fixtures for the eval gate ------------------------------------------

def _sigmoid(value: float) -> float:
    return 1 / (1 + math.exp(-value))


def synthetic_case(defect: str | None, seed: int = 11, size: int = 400) -> dict[str, Any]:
    rng = random.Random(seed)
    rows = []
    for i in range(size):
        x1, x2 = rng.gauss(0, 1), rng.gauss(0, 1)
        label = 1 if x1 + 0.3 * rng.gauss(0, 1) > 0 else 0
        rows.append({"id": i, "x1": x1, "x2": x2, "segment": "norte" if i % 2 else "sul", "group": "A" if i % 3 else "B", "y": label})

    def probability(row: Row) -> float:
        return _sigmoid(3.0 * row["x1"])

    def predict(batch: list[Row]) -> list[int]:
        return [1 if probability(row) >= 0.5 else 0 for row in batch]

    data: dict[str, Any] = {
        "train_ids": list(range(size, 2 * size)), "test_ids": [row["id"] for row in rows],
        "rows": rows, "features": ["x1", "x2"], "numeric_features": ["x1", "x2"], "target": "y",
        "y_true": [row["y"] for row in rows], "segments": [row["segment"] for row in rows], "groups": [row["group"] for row in rows],
        "predict": predict, "reproduce": lambda: predict(rows),
    }
    data["y_pred"] = predict(rows)
    data["y_prob"] = [probability(row) for row in rows]
    if defect == "split_leakage":
        data["train_ids"] = data["train_ids"][:300] + data["test_ids"][:100]
    elif defect == "target_leakage":
        for row in rows:
            row["x2"] = float(row["y"]) + rng.gauss(0, 0.01)
    elif defect == "segment_gap":
        data["y_pred"] = [1 - p if row["segment"] == "sul" and rng.random() < 0.45 else p for p, row in zip(data["y_pred"], rows)]
    elif defect == "miscalibration":
        data["y_prob"] = [0.99 if p >= 0.5 else 0.01 for p in data["y_pred"]]
        data["y_prob"] = [0.6 + 0.4 * p for p in data["y_prob"]]
    elif defect == "fairness_gap":
        data["y_pred"] = [0 if row["group"] == "B" else p for p, row in zip(data["y_pred"], rows)]
    elif defect == "not_robust":
        data["predict"] = lambda batch: [1 if (row["x1"] * 1000) % 2 > 1 else 0 for row in batch]
    elif defect == "not_reproducible":
        counter = {"n": 0}

        def unstable() -> list[int]:
            counter["n"] += 1
            local = random.Random(counter["n"])
            return [local.randint(0, 1) for _ in rows]

        data["reproduce"] = unstable
    elif defect is not None:
        raise ValueError(f"unknown defect {defect}")
    return data
