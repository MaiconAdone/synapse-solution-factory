"""Association rules (market basket): what is bought or happens together.

Apriori with vertical bitsets, no extra library. Concepts from Data Mining:
Concepts and Techniques (Han, Kamber, Pei): support, confidence and lift.
Rules are mined on the training transactions and must hold on the holdout, with a
Fisher exact test corrected by the number of rules tested, so a coincidence of a
few transactions is not sold as a pattern. Numbers come from
config/ml_policy.json#unsupervised.association.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from itertools import combinations
from typing import Any

import numpy as np
from scipy.stats import hypergeom

from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError

Baskets = dict[str, set[str]]


def to_baskets(pairs: list[tuple[str, str]]) -> Baskets:
    baskets: Baskets = defaultdict(set)
    for transaction, item in pairs:
        baskets[transaction].add(item)
    return dict(baskets)


def is_holdout(transaction: str, fraction: float, seed: int) -> bool:
    digest = hashlib.sha256(f"{seed}:{transaction}".encode()).hexdigest()
    return int(digest[:8], 16) / 0xFFFFFFFF < fraction


def rule_id(antecedent: list[str], consequent: str) -> str:
    """Stable id from the content: an approval never moves to another rule after a new train."""
    return "r_" + hashlib.sha256("\x1f".join([*sorted(antecedent), "=>", consequent]).encode()).hexdigest()[:8]


def _bitsets(baskets: Baskets) -> dict[str, int]:
    bits: dict[str, int] = defaultdict(int)
    for position, items in enumerate(baskets.values()):
        for item in items:
            bits[item] |= 1 << position
    return dict(bits)


def frequent_itemsets(baskets: Baskets, min_count: int, max_items: int, max_itemsets: int) -> dict[tuple[str, ...], int]:
    """Level-wise Apriori: every subset of a frequent itemset is frequent. Returns itemset -> transactions."""
    level: dict[tuple[str, ...], int] = {(item,): bits for item, bits in sorted(_bitsets(baskets).items()) if bits.bit_count() >= min_count}
    counts: dict[tuple[str, ...], int] = {key: bits.bit_count() for key, bits in level.items()}
    size = 1
    while level and size < max_items:
        by_prefix: dict[tuple[str, ...], list[tuple[str, ...]]] = defaultdict(list)
        for key in level:
            by_prefix[key[:-1]].append(key)
        following: dict[tuple[str, ...], int] = {}
        for group in by_prefix.values():
            for left, right in combinations(group, 2):
                key = (*left, right[-1])
                if size > 1 and any(sub not in level for sub in combinations(key, size)):
                    continue
                bits = level[left] & level[right]
                if (count := bits.bit_count()) >= min_count:
                    following[key] = bits
                    counts[key] = count
                    if len(counts) > max_itemsets:
                        raise UnsupervisedError(f"more than {max_itemsets} frequent itemsets: raise min_support or group the items")
        level, size = following, size + 1
    return counts


def measure(baskets: Baskets, antecedent: list[str], consequent: str) -> dict[str, float]:
    """Support, confidence and lift of one rule on any set of transactions."""
    n, needed = len(baskets), set(antecedent)
    with_antecedent = [items for items in baskets.values() if needed <= items]
    both = sum(consequent in items for items in with_antecedent)
    base = sum(consequent in items for items in baskets.values())
    confidence = both / len(with_antecedent) if with_antecedent else 0.0
    return {"support": round(both / n, 4) if n else 0.0, "confidence": round(confidence, 4),
            "lift": round(confidence * n / base, 4) if base else 0.0, "transactions": both}


def p_value(baskets: Baskets, antecedent: list[str], consequent: str) -> float:
    """One-sided Fisher exact test: chance of this many joint transactions if the items were independent."""
    needed = set(antecedent)
    with_antecedent = [items for items in baskets.values() if needed <= items]
    both = sum(consequent in items for items in with_antecedent)
    base = sum(consequent in items for items in baskets.values())
    return float(hypergeom.sf(both - 1, len(baskets), base, len(with_antecedent)))


def holds(metrics: dict[str, float], gates: dict[str, Any]) -> bool:
    return metrics["confidence"] >= float(gates["min_confidence"]) and metrics["lift"] >= float(gates["min_lift"])


def mine(baskets: Baskets, config: dict[str, Any]) -> list[dict[str, Any]]:
    """Rules with one consequent that pass the gates, without the redundant longer versions."""
    gates, n = config["gates"], len(baskets)
    min_count = max(int(gates["min_rule_transactions"]), int(np.ceil(float(gates["min_support"]) * n)))
    counts = frequent_itemsets(baskets, min_count, int(config["max_items"]), int(config["max_itemsets"]))
    rules: list[dict[str, Any]] = []
    kept: dict[str, list[tuple[set[str], float]]] = defaultdict(list)
    for key in sorted((k for k in counts if len(k) > 1), key=lambda k: (len(k), k)):
        for consequent in key:
            antecedent = tuple(i for i in key if i != consequent)
            confidence = counts[key] / counts[antecedent]
            metrics = {"support": round(counts[key] / n, 4), "confidence": round(confidence, 4),
                       "lift": round(confidence * n / counts[(consequent,)], 4), "transactions": counts[key]}
            if not holds(metrics, gates):
                continue
            if any(shorter < set(antecedent) and better >= confidence for shorter, better in kept[consequent]):
                continue  # a simpler rule already says it with the same confidence
            kept[consequent].append((set(antecedent), confidence))
            rules.append({"id": rule_id(list(antecedent), consequent), "antecedent": list(antecedent), "consequent": consequent, **metrics})
    return rules


def _replicated(train: Baskets, test: Baskets, config: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    mined = mine(train, config)
    alpha = float(config["gates"]["max_p_value"]) / max(1, len(mined))  # Bonferroni over the rules tested
    rules = []
    for rule in mined:
        holdout = measure(test, rule["antecedent"], rule["consequent"])
        if holds(holdout, config["gates"]) and p_value(test, rule["antecedent"], rule["consequent"]) <= alpha:
            rules.append({**rule, "holdout": holdout})
    return sorted(rules, key=lambda r: (-r["holdout"]["lift"], -r["holdout"]["confidence"], r["id"])), len(mined)


def associate(pairs: list[tuple[str, str]], config: dict[str, Any], seed: int, fraction: float) -> dict[str, Any]:
    """Mine on train, keep what holds on the holdout and compare with shuffled baskets (no association)."""
    def split(baskets: Baskets) -> tuple[Baskets, Baskets]:
        test = {t: items for t, items in baskets.items() if is_holdout(t, fraction, seed)}
        return {t: items for t, items in baskets.items() if t not in test}, test

    baskets = to_baskets(pairs)
    train, test = split(baskets)
    if len(baskets) < int(config["min_transactions"]) or not test:
        raise UnsupervisedError(f"{len(baskets)} transactions; the minimum is {config['min_transactions']}")
    rules, mined = _replicated(train, test, config)
    order = np.random.default_rng(seed).permutation(len(pairs))
    shuffled = to_baskets([(pairs[i][0], pairs[int(j)][1]) for i, j in enumerate(order)])
    baseline_rules, _ = _replicated(*split(shuffled), config)
    limit = int(config["max_rules"])
    metrics = {"rules": len(rules), "mined": mined, "replication_rate": round(len(rules) / mined, 4) if mined else 0.0,
               "best_lift": rules[0]["holdout"]["lift"] if rules else 0.0}
    reasons = []
    if not rules:
        reasons.append("no rule passes support, confidence and lift on the training transactions and holds on the holdout")
    elif len(rules) <= len(baseline_rules):
        reasons.append(f"{len(rules)} rules, not more than the {len(baseline_rules)} found in shuffled baskets")
    single = sum(len(items) == 1 for items in baskets.values()) / len(baskets)
    issues = []
    if single > float(config["qa"]["max_single_item_share"]):
        issues.append({"code": "mostly_single_item_baskets", "severity": "medium",
                       "detail": f"{single:.0%} of the transactions have one item: check the transaction column"})
    if len(rules) > limit:
        issues.append({"code": "rules_truncated", "severity": "low", "detail": f"{len(rules)} rules hold; only the {limit} with the highest lift are kept"})
    return {
        "transactions": {"total": len(baskets), "train": len(train), "test": len(test)},
        "items": len({item for _, item in pairs}),
        "baseline": {"name": config["baseline"], "metrics": {"rules": len(baseline_rules)}},
        "candidates": [{"algorithm": "apriori", "metrics": metrics}],
        "chosen": {"algorithm": "apriori", "metrics": metrics, "gain_over_baseline": len(rules) - len(baseline_rules)},
        "rules": rules[:limit],
        "ml_qa": {"checks": {"single_item_share": round(single, 4), "replication_rate": metrics["replication_rate"]}, "issues": issues, "passed": True},
        "reasons": reasons,
    }
