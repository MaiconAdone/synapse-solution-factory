"""Association steps of the ML workflow: init, train, owner's choice of rules, card, monitor and export.

Mixed into MlProject. The curated dataset is long: one row per item of a transaction.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from scripts.synapse_lib.ml_workflow.association import associate, holds, measure, to_baskets
from scripts.synapse_lib.column_names import is_sensitive
from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError

RULE_COLUMNS = ["rule_rank", "rule_id", "rule", "antecedent", "consequent", "support", "confidence", "lift", "transactions", "action"]


def _plain(text: Any) -> str:
    return unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower()


def rule_text(rule: dict[str, Any]) -> str:
    return f"{' + '.join(rule['antecedent'])} -> {rule['consequent']}"


class AssociationMixin:
    """Needs the attributes and helpers of MlProject."""

    policy: dict[str, Any]
    store: Any
    root: Path

    @property
    def association_policy(self) -> dict[str, Any]:
        return self.policy["unsupervised"]["association"]

    # --- init -------------------------------------------------------------------------------------
    def _basket_columns(self, header: list[str], rows: list[list[Any]], transaction: str, item: str) -> tuple[str, str]:
        hints = json.loads((self.root / "config/solution_recommendation_policy.json").read_text(encoding="utf-8-sig"))["basket_column_hints"]
        data = self.policy["data"]
        for name in (transaction, item):
            if name and name not in header:
                raise UnsupervisedError(f"column {name} is not in the dataset; columns: {', '.join(header)}")
        columns = {name: [row[i] for row in rows if row[i] not in (None, "")] for i, name in enumerate(header)}
        blocked = {c for c in header if is_sensitive(c, data["sensitive_column_patterns"]) or c.lower() in data["time_column_names"]}

        def pick(role: str, given: str, prefer: Any, taken: str = "") -> str:
            if given:
                if given in blocked:
                    raise UnsupervisedError(f"{given} is a sensitive or time column: it cannot be the {role} column")
                return given
            found = [c for c in header if c != taken and c not in blocked and columns[c] and any(h in _plain(c) for h in hints[role])
                     and len(set(columns[c])) / len(columns[c]) < data["id_like_unique_ratio"]]
            best = [c for c in found if prefer(c)] or found
            if len(best) != 1:
                raise UnsupervisedError(f"inform --{role} (candidates: {', '.join(best) or 'none'}; columns: {', '.join(header)})")
            return best[0]

        chosen = pick("transaction", transaction, lambda c: re.search(r"(^id_|_id$|^id$)", c.lower()))
        named = pick("item", item, lambda c: not all(re.fullmatch(r"-?\d+([.,]\d+)?", str(v)) for v in columns[c]), chosen)
        if chosen == named:
            raise UnsupervisedError("the transaction and the item must be different columns")
        return chosen, named

    def init_association(self, dataset: str, transaction: str, item: str) -> dict[str, Any]:
        config = self.association_policy
        header, rows, manifest = self.store.read(self.policy["data"]["layer"], dataset)
        transaction, item = self._basket_columns(header, rows, transaction, item)
        position = header.index(item)
        patterns = config["sensitive_item_patterns"]
        items = sorted({str(row[position]) for row in rows if row[position] not in (None, "")})
        excluded = [i for i in items if any(re.search(rf"\b{re.escape(p)}", _plain(i)) for p in patterns)]
        spec: dict[str, Any] = {
            "schema": "synapse-ml-spec.v1", "name": f"{dataset}_association", "dataset": dataset, "target": None,
            "problem_type": "association", "features": [], "transaction_column": transaction, "item_column": item,
            "excluded_items": excluded, "id_column": transaction, "time_column": None, "segment_column": None, "sensitive_columns": [],
            "algorithms": config["candidates"], "primary_metric": self.policy["primary_metric"]["association"],
            "split": {"method": "hash", "test_fraction": self.policy["split"]["test_fraction"], "seed": self.policy["split"]["seed"]},
            "decision": None, "success_metric": None, "owner": None, "approved_rules": {},
            "instructions": ("Rascunho. Confirme com o dono: decisao, metrica de sucesso, dono, colunas de transacao e de item e os itens "
                             "sensiveis fora das regras (excluded_items). Depois do train, o dono escolhe as regras uteis de "
                             "artifacts/ml/evaluation.json#rules em approved_rules (ex.: {\"r_1a2b3c4d\": \"oferecer no carrinho\"})."),
        }
        self._write(self.spec_path, spec)  # type: ignore[attr-defined]
        return {"spec": self.policy["project_files"]["spec"], "dataset_version": manifest["version"], "problem_type": "association",
                "transaction_column": transaction, "item_column": item, "items": len(items), "excluded_items": excluded}

    # --- train --------------------------------------------------------------------------------------
    def _pairs(self, spec: dict[str, Any], dataset: str = "") -> tuple[list[tuple[str, str]], int, str]:
        header, rows, manifest = self.store.read(self.policy["data"]["layer"], dataset or spec["dataset"])
        missing = [c for c in (spec["transaction_column"], spec["item_column"]) if c not in header]
        if missing:
            raise UnsupervisedError(f"columns missing from {dataset or spec['dataset']}: {', '.join(missing)}")
        t, i = header.index(spec["transaction_column"]), header.index(spec["item_column"])
        excluded = set(spec.get("excluded_items") or [])
        pairs = [(str(row[t]), str(row[i])) for row in rows if row[t] not in (None, "") and row[i] not in (None, "") and str(row[i]) not in excluded]
        return pairs, len(rows) - len(pairs), manifest["version"]

    def train_association(self, spec: dict[str, Any]) -> dict[str, Any]:
        pairs, dropped, version = self._pairs(spec)
        result = associate(pairs, self.association_policy, int(spec["split"]["seed"]), float(spec["split"]["test_fraction"]))
        size = result["transactions"]
        record = {
            "schema": "synapse-ml-evaluation.v1",
            "evaluated_at": self._now(),  # type: ignore[attr-defined]
            "spec_hash": self.spec_hash(),  # type: ignore[attr-defined]
            "problem_type": "association", "primary_metric": spec["primary_metric"],
            "dataset": {"name": spec["dataset"], "version": version, "rows_used": len(pairs), "rows_dropped": dropped,
                        "transactions": size["total"], "items": result["items"]},
            "split": {"method": "hash", "train": size["train"], "test": size["test"]},
            **{key: result[key] for key in ("baseline", "candidates", "chosen", "rules", "ml_qa")},
            "passed": not result["reasons"], "reasons": result["reasons"],
        }
        self._write(self.evaluation_path, record)  # type: ignore[attr-defined]
        self._write(self.candidate_path, {  # type: ignore[attr-defined]
            "spec_hash": record["spec_hash"], "dataset_version": version, "metrics": record["chosen"]["metrics"],
            "artifact": {"name": spec["name"], "problem_type": "association", "algorithm": "apriori",
                         "feature_columns": [spec["transaction_column"], spec["item_column"]], "target_column": "", "rules": result["rules"]}})
        return record

    def association_owner_check(self, spec: dict[str, Any], evaluation: dict[str, Any]) -> list[str]:
        chosen, known = spec.get("approved_rules") or {}, {r["id"] for r in evaluation["rules"]}
        if not chosen:
            return ["choose at least one useful rule and its action in ml/model_spec.json#approved_rules (ids in artifacts/ml/evaluation.json#rules)"]
        problems = []
        if unknown := sorted(set(chosen) - known):
            problems.append(f"rules not in the current evaluation: {', '.join(unknown)}")
        if empty := sorted(i for i, action in chosen.items() if not str(action or "").strip()):
            problems.append(f"write the action of each approved rule (missing: {', '.join(empty)})")
        return problems

    # --- outputs: only the rules frozen in the approval ------------------------------------------------
    @staticmethod
    def _approved_rules(evaluation: dict[str, Any], approval: dict[str, Any]) -> list[dict[str, Any]]:
        actions = approval["owner_decisions"]["approved_rules"]
        return [{**r, "action": actions[r["id"]]} for r in evaluation["rules"] if r["id"] in actions]

    def card_association_lines(self, spec: dict[str, Any], evaluation: dict[str, Any], approval: dict[str, Any]) -> list[str]:
        chosen, data, gates = evaluation["chosen"], evaluation["dataset"], self.association_policy["gates"]
        lines = [
            f"# Model card: {spec['name']}", "",
            f"- Modelo registrado: `{approval['model_id']}` (apriori, association), aprovado por {approval['confirmed_by']} em {approval['confirmed_at']}",
            f"- Decisao apoiada: {spec.get('decision') or 'a confirmar com o dono do modelo'}",
            f"- Metrica de sucesso: {spec.get('success_metric') or 'a confirmar'}; dono: {spec.get('owner') or approval['confirmed_by']}", "",
            "## Dados", "",
            f"- Dataset curado `{data['name']}` versao `{data['version']}`: {data['transactions']} transacoes, {data['items']} itens "
            f"({evaluation['split']['train']} transacoes de treino, {evaluation['split']['test']} de teste)",
            f"- Transacao: `{spec['transaction_column']}`; item: `{spec['item_column']}`; itens sensiveis fora das regras: {len(spec.get('excluded_items') or [])}", "",
            "## Regras aprovadas (medidas no teste)", "",
            f"Portoes: suporte >= {gates['min_support']:.0%}, confianca >= {gates['min_confidence']}, lift >= {gates['min_lift']}. "
            f"{chosen['metrics']['rules']} regras se mantiveram no teste, contra {evaluation['baseline']['metrics']['rules']} em cestas embaralhadas.", "",
            "| Regra | Suporte | Confianca | Lift | Acao |", "|---|---|---|---|---|",
        ]
        for rule in self._approved_rules(evaluation, approval):
            m = rule["holdout"]
            lines.append(f"| {rule_text(rule)} | {m['support']:.1%} | {m['confidence']:.0%} | {m['lift']} | {rule['action']} |")
        lines += ["", "Associacao nao e causa: teste a acao (por exemplo, um A/B) antes de escalar.", "", "## QA de ML", ""]
        lines += [f"- {name}: {value}" for name, value in evaluation["ml_qa"]["checks"].items()]
        lines += [f"- limitacao ({i['severity']}): {i['detail']}" for i in evaluation["ml_qa"]["issues"]]
        lines += ["", "## Monitoramento", "", f"- Regras em dados novos: `{self.association_policy['monitor_command']}`",
                  "- Regra que deixa de valer pede novo treino e nova aprovacao; nada e refeito sozinho.", ""]
        return lines

    def monitor_association(self, dataset: str = "") -> dict[str, Any]:
        """Save the approved rules as reference; with a newer curated dataset, check whether they still hold."""
        spec, evaluation, approval = self._approved()  # type: ignore[attr-defined]
        rules = self._approved_rules(evaluation, approval)
        self.reference_path.parent.mkdir(parents=True, exist_ok=True)  # type: ignore[attr-defined]
        self.reference_path.write_text("".join(json.dumps({"id": r["id"], **r["holdout"]}) + "\n" for r in rules), encoding="utf-8")  # type: ignore[attr-defined]
        result: dict[str, Any] = {"reference": self.policy["outputs"]["reference"], "rules": len(rules), "model_id": approval["model_id"],
                                  "drift_command": self.association_policy["monitor_command"]}
        if dataset:
            pairs, _, version = self._pairs(spec, dataset)
            baskets = to_baskets(pairs)
            if len(baskets) < int(self.association_policy["min_transactions"]):
                raise UnsupervisedError(f"{len(baskets)} transactions in {dataset}; the minimum is {self.association_policy['min_transactions']}")
            checked = [{"id": r["id"], "rule": rule_text(r), "reference": r["holdout"],
                        "current": measure(baskets, r["antecedent"], r["consequent"])} for r in rules]
            broken = [c for c in checked if not holds(c["current"], self.association_policy["gates"])
                      or c["current"]["support"] < float(self.association_policy["gates"]["min_support"])]
            result.update({"checked_on": {"dataset": dataset, "version": version, "transactions": len(baskets)}, "drift": bool(broken), "broken_rules": broken,
                           "next": "treine de novo no dataset novo e peca nova aprovacao" if broken else "regras continuam validas"})
        return result

    def export_association(self) -> dict[str, Any]:
        """Write the approved rules as a curated table, with lineage, one row per rule."""
        spec, evaluation, approval = self._approved()  # type: ignore[attr-defined]
        layer = self.policy["data"]["layer"]
        rows = [[rank, r["id"], rule_text(r), " + ".join(r["antecedent"]), r["consequent"], r["holdout"]["support"], r["holdout"]["confidence"],
                 r["holdout"]["lift"], r["holdout"]["transactions"], r["action"]]
                for rank, r in enumerate(self._approved_rules(evaluation, approval), 1)]
        written = self.store.write_rows(layer, f"{spec['dataset'][:58]}_rules", RULE_COLUMNS, rows,
                                        parents=[{"layer": layer, "dataset": spec["dataset"], "version": evaluation["dataset"]["version"]}],
                                        transformations=[{"step": "ml_association", "model_id": approval["model_id"], "approved_by": approval["confirmed_by"]}])
        return {"dataset": written["dataset"], "layer": layer, "version": written["version"], "rows": written["rows"], "columns_added": RULE_COLUMNS,
                "model_id": approval["model_id"]}
