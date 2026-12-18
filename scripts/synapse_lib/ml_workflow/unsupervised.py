"""Unsupervised ML: clustering (segmentation) and anomaly detection on the curated layer.

Concepts from Data Mining and Machine Learning (Zaki, Meira), Data Mining:
Concepts and Techniques (Han, Kamber, Pei), Data Mining: The Textbook
(Aggarwal), Data Clustering (Aggarwal, Reddy) and Handbook of Cluster Analysis
(Hennig et al.). Every number comes from config/ml_policy.json#unsupervised.
Reports carry metrics, column names and ids - never row values.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from scipy.stats.contingency import association, crosstab
from sklearn.cluster import HDBSCAN, AgglomerativeClustering, KMeans
from sklearn.covariance import MinCovDet
from sklearn.decomposition import PCA
from sklearn.ensemble import IsolationForest
from sklearn.metrics import adjusted_rand_score, calinski_harabasz_score, davies_bouldin_score, silhouette_score
from sklearn.mixture import GaussianMixture
from sklearn.neighbors import LocalOutlierFactor


class UnsupervisedError(ValueError):
    """Invalid unsupervised spec or data."""


def _number(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError:
        return None


# --- preparation ----------------------------------------------------------------------------------
def prepare(records: list[dict[str, Any]], numeric: list[str], categorical: list[str], prep: dict[str, Any]) -> tuple[np.ndarray, dict[str, Any]]:
    """Standardized numeric columns plus one-hot categories; PCA above the policy limit."""
    columns: list[np.ndarray] = []
    names: list[str] = []
    means: dict[str, float] = {}
    stds: dict[str, float] = {}
    for name in numeric:
        values = np.array([float(r[name]) for r in records])
        std = float(values.std())
        if std == 0:
            continue
        means[name], stds[name] = float(values.mean()), std
        columns.append((values - means[name]) / std)
        names.append(name)
    levels: dict[str, list[str]] = {}
    for name in categorical:
        found = sorted({str(r.get(name)) for r in records if r.get(name) not in (None, "")})
        levels[name] = found
        for level in found:
            columns.append(np.array([1.0 if str(r.get(name)) == level else 0.0 for r in records]))
            names.append(f"{name}={level}")
    if not columns:
        raise UnsupervisedError("no usable feature (constant or empty columns)")
    matrix = np.column_stack(columns)
    info: dict[str, Any] = {"columns": names, "means": means, "stds": stds, "levels": levels, "pca": None}
    if matrix.shape[1] > int(prep["pca_above_features"]):
        pca = PCA(n_components=float(prep["pca_variance"]), svd_solver="full", random_state=0)
        matrix = pca.fit_transform(matrix)
        info["pca"] = {"components": int(pca.n_components_), "explained_variance": round(float(pca.explained_variance_ratio_.sum()), 4)}
    return matrix, info


# --- clustering ------------------------------------------------------------------------------------
def _segments(labels: np.ndarray) -> list[int]:
    """Segment ids, without the noise label -1."""
    return sorted({int(x) for x in labels[labels >= 0]})


def fit_clusters(algorithm: str, matrix: np.ndarray, k: int, seed: int, min_rows: int) -> np.ndarray:
    if algorithm == "kmeans":
        return np.asarray(KMeans(n_clusters=k, n_init=10, random_state=seed).fit_predict(matrix))
    if algorithm == "ward":
        return np.asarray(AgglomerativeClustering(n_clusters=k, linkage="ward").fit_predict(matrix))
    if algorithm == "gaussian_mixture":
        return np.asarray(GaussianMixture(n_components=k, random_state=seed).fit_predict(matrix))
    if algorithm == "hdbscan":
        return np.asarray(HDBSCAN(min_cluster_size=max(2, min_rows)).fit_predict(matrix))
    raise UnsupervisedError(f"unknown clustering algorithm {algorithm}")


def _silhouette(matrix: np.ndarray, labels: np.ndarray, sample: int, seed: int) -> float | None:
    mask = labels >= 0
    if len(_segments(labels)) < 2 or mask.sum() < 3:
        return None
    size = int(min(sample, mask.sum()))
    return float(silhouette_score(matrix[mask], labels[mask], sample_size=size if size < mask.sum() else None, random_state=seed))


def _describe(matrix: np.ndarray, labels: np.ndarray, sample: int, seed: int) -> dict[str, Any]:
    mask = labels >= 0
    segments = _segments(labels)
    n = len(labels)
    shares = {str(s): round(float((labels == s).sum()) / n, 4) for s in segments}
    result: dict[str, Any] = {"segments": len(segments), "segment_shares": shares, "noise_share": round(float((~mask).sum()) / n, 4),
                              "silhouette": None, "calinski_harabasz": None, "davies_bouldin": None}
    silhouette = _silhouette(matrix, labels, sample, seed)
    if silhouette is not None:
        result.update({"silhouette": round(silhouette, 4),
                       "calinski_harabasz": round(float(calinski_harabasz_score(matrix[mask], labels[mask])), 4),
                       "davies_bouldin": round(float(davies_bouldin_score(matrix[mask], labels[mask])), 4)})
    return result


def jaccard_stability(algorithm: str, matrix: np.ndarray, labels: np.ndarray, k: int, seed: int, min_rows: int,
                      bootstraps: int, fraction: float) -> dict[str, float]:
    """Hennig's subsetting scheme: mean Jaccard of each segment with its best match in refits on 80% samples."""
    rng = np.random.default_rng(seed)
    n = len(labels)
    segments = _segments(labels)
    totals = {s: 0.0 for s in segments}
    for _ in range(bootstraps):
        idx = np.sort(rng.choice(n, size=max(2, int(n * fraction)), replace=False))
        refit = fit_clusters(algorithm, matrix[idx], k, seed, min_rows)
        original = labels[idx]
        for s in segments:
            members = original == s
            best = 0.0
            for d in _segments(refit):
                other = refit == d
                union = float((members | other).sum())
                if union:
                    best = max(best, float((members & other).sum()) / union)
            totals[s] += best
    return {str(s): round(totals[s] / bootstraps, 4) for s in segments}


def cramers_v(groups: list[Any], labels: list[Any]) -> float:
    pairs = [(str(g), str(lab)) for g, lab in zip(groups, labels, strict=False) if g not in (None, "")]
    if len(pairs) < 2 or len({p[0] for p in pairs}) < 2 or len({p[1] for p in pairs}) < 2:
        return 0.0
    table = crosstab([p[0] for p in pairs], [p[1] for p in pairs]).count
    return round(float(association(table, method="cramer")), 4)


def profiles(records: list[dict[str, Any]], numeric: list[str], labels: np.ndarray, min_diff: float) -> dict[str, list[dict[str, Any]]]:
    """Features that distinguish each segment: standardized mean difference against the whole data."""
    out: dict[str, list[dict[str, Any]]] = {}
    for s in _segments(labels):
        traits: list[dict[str, Any]] = []
        for name in numeric:
            values = np.array([float(r[name]) for r in records])
            std = float(values.std())
            if std == 0:
                continue
            diff = float((values[labels == s].mean() - values.mean()) / std)
            if abs(diff) >= min_diff:
                traits.append({"feature": name, "std_mean_diff": round(diff, 3)})
        out[str(s)] = sorted(traits, key=lambda t: -abs(t["std_mean_diff"]))[:3]
    return out


def cluster(records: list[dict[str, Any]], spec: dict[str, Any], policy: dict[str, Any], seed: int) -> dict[str, Any]:
    config, prep = policy["clustering"], policy["preparation"]
    gates = config["gates"]
    matrix, info = prepare(records, spec["features"], spec.get("categorical_features", []), prep)
    n = len(records)
    min_rows = max(int(gates["min_segment_rows"]), int(np.ceil(gates["min_segment_share"] * n)))
    sample = int(config["selection_sample_rows"])
    candidates: list[dict[str, Any]] = []
    fitted: dict[str, tuple[np.ndarray, int]] = {}
    for algorithm in spec["algorithms"]:
        if algorithm == "ward" and n > int(config["hierarchical_max_rows"]):
            candidates.append({"algorithm": algorithm, "error": f"skipped: more than {config['hierarchical_max_rows']} rows"})
            continue
        ks = [0] if algorithm == "hdbscan" else list(range(int(config["k_min"]), min(int(config["k_max"]), n - 1) + 1))
        best: tuple[float, int, np.ndarray] | None = None
        try:
            for k in ks:
                labels = fit_clusters(algorithm, matrix, k, seed, min_rows)
                score = _silhouette(matrix, labels, sample, seed)
                if score is not None and (best is None or score > best[0]):
                    best = (score, k, labels)
        except ValueError as error:
            candidates.append({"algorithm": algorithm, "error": str(error)})
            continue
        if best is None:
            candidates.append({"algorithm": algorithm, "error": "fewer than two segments found"})
            continue
        _, k, labels = best
        described = _describe(matrix, labels, sample, seed)
        k_used = k or described["segments"]
        candidates.append({"algorithm": algorithm, "metrics": {"k": k_used, **described}})
        fitted[algorithm] = (labels, k)
    scored = [c["metrics"] | {"algorithm": c["algorithm"]} for c in candidates if c.get("metrics", {}).get("silhouette") is not None]
    if not scored:
        raise UnsupervisedError("no clustering candidate produced two or more segments: " + "; ".join(str(c.get("error")) for c in candidates))

    def admissible(c: dict[str, Any]) -> bool:
        return (c["segments"] <= int(config["k_max"]) and c["noise_share"] <= float(gates["max_noise_share"])
                and min(c["segment_shares"].values()) >= float(gates["min_segment_share"]))

    chosen = max([c for c in scored if admissible(c)] or scored, key=lambda c: c["silhouette"])
    labels, k = fitted[chosen["algorithm"]]
    permuted = np.random.default_rng(seed).permuted(matrix, axis=0)
    baseline_labels = fit_clusters(chosen["algorithm"], permuted, k, seed, min_rows)
    baseline_silhouette = _silhouette(permuted, baseline_labels, sample, seed) or 0.0
    stability_rows = np.arange(n) if n <= sample else np.sort(np.random.default_rng(seed).choice(n, size=sample, replace=False))
    stability = jaccard_stability(chosen["algorithm"], matrix[stability_rows], labels[stability_rows], k, seed, min_rows,
                                  int(config["stability"]["bootstraps"]), float(config["stability"]["sample_fraction"]))
    qa_cfg = config["qa"]
    sensitive = {c: cramers_v([r.get(c) for r in records], [int(x) for x in labels]) for c in spec.get("sensitive_columns", [])}
    segment_profiles = profiles(records, spec["features"], labels, float(qa_cfg["profile_min_std_mean_diff"]))
    reproducible = adjusted_rand_score(labels, fit_clusters(chosen["algorithm"], matrix, k, seed, min_rows)) == 1.0
    issues = [{"code": "sensitive_drives_segments", "severity": "high", "detail": f"{c} explains the segments (Cramer's V {v} > {qa_cfg['sensitive_cramers_v_max']})"}
              for c, v in sensitive.items() if v > float(qa_cfg["sensitive_cramers_v_max"])]
    issues += [{"code": "segment_without_profile", "severity": "medium", "detail": f"segment {s} has no feature with |std mean diff| >= {qa_cfg['profile_min_std_mean_diff']}"}
               for s, traits in segment_profiles.items() if not traits]
    if not reproducible:
        issues.append({"code": "not_reproducible", "severity": "high", "detail": "refitting with the same seed changed the segments"})
    reasons = []
    gain = round(chosen["silhouette"] - baseline_silhouette, 4)
    if chosen["silhouette"] < float(gates["silhouette_min"]):
        reasons.append(f"silhouette {chosen['silhouette']} < {gates['silhouette_min']}: no substantial structure")
    if gain < float(gates["silhouette_gain_over_permuted_min"]):
        reasons.append(f"silhouette gain over permuted data {gain} < {gates['silhouette_gain_over_permuted_min']}")
    unstable = {s: j for s, j in stability.items() if j < float(gates["jaccard_stability_min"])}
    if unstable:
        reasons.append(f"unstable segments (Jaccard < {gates['jaccard_stability_min']}): {unstable}")
    small = {s: v for s, v in chosen["segment_shares"].items() if v < float(gates["min_segment_share"]) or v * n < int(gates["min_segment_rows"])}
    if small:
        reasons.append(f"segments below {gates['min_segment_share']:.0%} or {gates['min_segment_rows']} rows: {small}")
    if chosen["noise_share"] > float(gates["max_noise_share"]):
        reasons.append(f"noise {chosen['noise_share']:.0%} > {gates['max_noise_share']:.0%}")
    if chosen["segments"] > int(config["k_max"]):
        reasons.append(f"{chosen['segments']} segments > {config['k_max']}")
    reasons += [f"ML QA: {i['detail']}" for i in issues if i["severity"] in {"critical", "high"}]
    centroids = {str(s): matrix[labels == s].mean(axis=0).round(6).tolist() for s in _segments(labels)}
    return {
        "candidates": candidates,
        "baseline": {"name": config["baseline"], "metrics": {"silhouette": round(baseline_silhouette, 4)}},
        "chosen": {"algorithm": chosen["algorithm"], "metrics": {k2: chosen[k2] for k2 in ("silhouette", "calinski_harabasz", "davies_bouldin", "segments", "noise_share")},
                   "segment_shares": chosen["segment_shares"], "gain_over_baseline": gain, "jaccard_stability": stability},
        "profiles": segment_profiles,
        "ml_qa": {"checks": {"sensitive_cramers_v": sensitive, "reproducible": reproducible}, "issues": issues,
                  "passed": not any(i["severity"] in {"critical", "high"} for i in issues)},
        "preparation": info,
        "labels": [int(x) for x in labels],
        "artifact": {"algorithm": chosen["algorithm"], "k": k, "centroids": centroids, "preparation": info},
        "reasons": reasons,
    }


# --- anomaly detection --------------------------------------------------------------------------------
def anomaly_scores(algorithm: str, fit_on: np.ndarray, score_on: np.ndarray, seed: int) -> np.ndarray:
    """Higher means more anomalous."""
    if algorithm == "robust_zscore":
        median = np.median(fit_on, axis=0)
        mad = np.median(np.abs(fit_on - median), axis=0)
        mad[mad == 0] = 1.0
        return np.asarray(np.max(np.abs(0.6745 * (score_on - median) / mad), axis=1))
    if algorithm == "isolation_forest":
        model = IsolationForest(n_estimators=200, random_state=seed).fit(fit_on)
        return np.asarray(-model.score_samples(score_on))
    if algorithm == "local_outlier_factor":
        model = LocalOutlierFactor(n_neighbors=min(20, len(fit_on) - 1), novelty=True).fit(fit_on)
        return np.asarray(-model.score_samples(score_on))
    if algorithm == "robust_mahalanobis":
        return np.asarray(MinCovDet(random_state=seed).fit(fit_on).mahalanobis(score_on))
    raise UnsupervisedError(f"unknown anomaly algorithm {algorithm}")


def _top(scores: np.ndarray, k: int) -> set[int]:
    return {int(i) for i in np.argsort(-scores, kind="stable")[:k]}


def detect(records: list[dict[str, Any]], spec: dict[str, Any], policy: dict[str, Any], seed: int) -> dict[str, Any]:
    config = policy["anomaly"]
    gates = config["gates"]
    matrix, info = prepare(records, spec["features"], spec.get("categorical_features", []), policy["preparation"])
    n = len(records)
    contamination = float(spec.get("contamination") or config["default_contamination"])
    k = max(1, int(round(contamination * n)))
    incident = spec.get("incident_column")
    truthy = {t.lower() for t in config["incident_truthy"]}
    y = np.array([str(r.get(incident, "")).strip().lower() in truthy for r in records]) if incident else None
    labeled = y is not None and bool(y.sum())
    rng = np.random.default_rng(seed)
    bootstraps, fraction = int(config["stability"]["bootstraps"]), float(config["stability"]["sample_fraction"])

    def evaluate(algorithm: str) -> tuple[dict[str, Any], np.ndarray]:
        scores = anomaly_scores(algorithm, matrix, matrix, seed)
        top = _top(scores, k)
        metrics: dict[str, Any] = {}
        if labeled and y is not None:
            incidents = int(y.sum())
            metrics["precision_at_k"] = round(sum(bool(y[i]) for i in top) / k, 4)
            wide = _top(scores, max(k, incidents))
            metrics["recall"] = round(sum(bool(y[i]) for i in wide) / incidents, 4)
        overlaps = []
        for _ in range(bootstraps):
            idx = rng.choice(n, size=max(2, int(n * fraction)), replace=False)
            overlaps.append(len(_top(anomaly_scores(algorithm, matrix[idx], matrix, seed), k) & top) / k)
        metrics["topk_stability"] = round(float(np.mean(overlaps)), 4)
        return metrics, scores

    baseline_metrics, _ = evaluate(config["baseline"])
    candidates: list[dict[str, Any]] = []
    scored: dict[str, np.ndarray] = {}
    for algorithm in spec["algorithms"]:
        try:
            metrics, scores = evaluate(algorithm)
        except ValueError as error:
            candidates.append({"algorithm": algorithm, "error": str(error)})
            continue
        candidates.append({"algorithm": algorithm, "metrics": metrics})
        scored[algorithm] = scores
    ok = [c for c in candidates if "metrics" in c]
    if not ok:
        raise UnsupervisedError("no anomaly candidate could be fitted: " + "; ".join(str(c.get("error")) for c in candidates))
    metric = "precision_at_k" if labeled else "topk_stability"
    chosen = max(ok, key=lambda c: c["metrics"][metric])
    scores = scored[chosen["algorithm"]]
    base = float(baseline_metrics[metric])
    gain = round((chosen["metrics"][metric] - base) / base, 4) if base else (1.0 if chosen["metrics"][metric] > 0 else 0.0)
    reasons = []
    if labeled:
        if chosen["metrics"]["precision_at_k"] < float(gates["precision_at_k_min"]):
            reasons.append(f"precision at k {chosen['metrics']['precision_at_k']} < {gates['precision_at_k_min']}")
        if chosen["metrics"]["recall"] < float(gates["recall_min"]):
            reasons.append(f"recall of known incidents {chosen['metrics']['recall']} < {gates['recall_min']}")
        if chosen["algorithm"] != config["baseline"] and gain < float(gates["min_relative_gain_over_baseline"]):
            reasons.append(f"gain over {config['baseline']} {gain:.1%} < {gates['min_relative_gain_over_baseline']:.0%}")
    elif chosen["metrics"]["topk_stability"] < float(gates["topk_stability_min"]):
        reasons.append(f"top-k stability {chosen['metrics']['topk_stability']} < {gates['topk_stability_min']}")
    flagged = np.zeros(n, dtype=bool)
    flagged[list(_top(scores, k))] = True
    qa_cfg = policy["clustering"]["qa"]
    sensitive = {c: cramers_v([r.get(c) for r in records], [bool(x) for x in flagged]) for c in spec.get("sensitive_columns", [])}
    reproducible = bool(np.allclose(scores, anomaly_scores(chosen["algorithm"], matrix, matrix, seed)))
    issues = [{"code": "sensitive_drives_anomalies", "severity": "high", "detail": f"{c} explains the anomalies (Cramer's V {v} > {qa_cfg['sensitive_cramers_v_max']})"}
              for c, v in sensitive.items() if v > float(qa_cfg["sensitive_cramers_v_max"])]
    if not reproducible:
        issues.append({"code": "not_reproducible", "severity": "high", "detail": "refitting with the same seed changed the scores"})
    reasons += [f"ML QA: {i['detail']}" for i in issues if i["severity"] in {"critical", "high"}]
    order = np.argsort(-scores, kind="stable")
    review = [{"id": records[i]["_id"], "score": round(float(scores[i]), 4)} for i in order[: int(gates["review_size"])]]
    return {
        "candidates": candidates,
        "baseline": {"name": config["baseline"], "metrics": baseline_metrics},
        "chosen": {"algorithm": chosen["algorithm"], "metrics": chosen["metrics"], "gain_over_baseline": gain,
                   "contamination": contamination, "flagged": k, "labeled": labeled},
        "primary_metric": metric,
        "ml_qa": {"checks": {"sensitive_cramers_v": sensitive, "reproducible": reproducible}, "issues": issues,
                  "passed": not any(i["severity"] in {"critical", "high"} for i in issues)},
        "preparation": info,
        "scores": [round(float(s), 6) for s in scores],
        "flagged": [bool(x) for x in flagged],
        "review": review,
        "artifact": {"algorithm": chosen["algorithm"], "contamination": contamination, "threshold": round(float(scores[order[k - 1]]), 6),
                     "preparation": info},
        "reasons": reasons,
    }
