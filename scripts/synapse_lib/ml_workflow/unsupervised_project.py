"""Unsupervised steps of the ML workflow (clustering and anomaly detection).

Mixed into MlProject: init --task, train, the owner's review before confirm,
the model card and the export of segments or anomaly scores to the curated layer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.synapse_lib.column_names import behavior, code_columns, is_sensitive
from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError, cluster, detect

OWNER_KEYS = ("segment_names", "segment_names_previous", "owner_review", "approved_rules", "acceptable_error")  # filled by the owner after train; outside the spec hash


def _number(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError:
        return None


class UnsupervisedMixin:
    """Needs the attributes and helpers of MlProject."""

    policy: dict[str, Any]
    store: Any
    root: Path

    # --- init -----------------------------------------------------------------------------------
    def unsupervised_task(self, task: str) -> str:
        aliases = self.policy["unsupervised"]["task_aliases"]
        if task not in aliases:
            raise UnsupervisedError(f"unknown task {task}; use one of {', '.join(sorted(aliases))}")
        return str(aliases[task])

    def init_unsupervised(self, dataset: str, task: str, incident: str | None, contamination: float | None) -> dict[str, Any]:
        data, config = self.policy["data"], self.policy["unsupervised"]
        header, rows, manifest = self.store.read(data["layer"], dataset)
        if incident and incident not in header:
            raise UnsupervisedError(f"column {incident} is not in {dataset}; columns: {', '.join(header)}")
        columns = {name: [row[i] for row in rows] for i, name in enumerate(header)}
        n = max(len(rows), 1)

        def numeric(name: str) -> bool:
            values = [v for v in columns[name] if v not in (None, "")]
            return bool(values) and all(_number(v) is not None for v in values)

        def distinct(name: str) -> int:
            return len({v for v in columns[name] if v not in (None, "")})

        sensitive = [c for c in header if is_sensitive(c, data["sensitive_column_patterns"])]
        time_column = next((c for c in header if c.lower() in data["time_column_names"]), None)
        id_like = [c for c in header if (c.lower() == "id" or c.lower().endswith("_id") or c.lower().startswith("id_"))
                   and distinct(c) / n >= data["id_like_unique_ratio"]]
        flags = [c for c in header if c.endswith(tuple(data["technical_flag_suffixes"]))]  # marks of the treatment, not behavior
        excluded = set(sensitive) | set(id_like) | set(flags) | ({time_column} if time_column else set()) | ({incident} if incident else set())
        codes = {c for c in code_columns(header, manifest, data["code_words"]) if numeric(c)}  # digits that name something
        excluded |= codes
        features = [c for c in header if c not in excluded and numeric(c) and not c.lower().endswith("_id")]
        categorical = [c for c in header if c not in excluded and not numeric(c) and 2 <= distinct(c) <= data["segment_max_levels"]]
        entity = behavior(manifest)
        if entity:  # one row per customer: only the behavior forms the groups, the register (name, city) describes them
            features, categorical = [c for c in entity["features"] if c in features], []
        if not features:
            raise UnsupervisedError(f"no numeric feature columns in {dataset} besides ids, time and sensitive columns")
        spec: dict[str, Any] = {
            "schema": "synapse-ml-spec.v1",
            "name": f"{dataset}_{task}",
            "dataset": dataset,
            "target": None,
            "problem_type": task,
            "features": features,
            "categorical_features": categorical,
            "id_column": entity.get("id_column") or next(iter(id_like), None),
            "time_column": time_column,
            "segment_column": None,
            "sensitive_columns": sensitive,
            "algorithms": config[task]["candidates"],
            "primary_metric": self.policy["primary_metric"][task],
            "split": {"method": "none", "test_fraction": 0.0, "seed": self.policy["split"]["seed"]},
            "decision": None,
            "success_metric": None,
            "owner": None,
        }
        if task == "anomaly":
            spec.update({"incident_column": incident, "contamination": contamination or config["anomaly"]["default_contamination"],
                         "owner_review": {"reviewed": 0, "confirmed_real": 0}})
            spec["instructions"] = ("Rascunho. Confirme com o dono: decisao, metrica de sucesso, dono e a taxa esperada de anomalias "
                                    "(contamination). Sem coluna de incidentes, o dono revisa as primeiras anomalias de "
                                    f"{config['anomaly']['review_output']} e preenche owner_review antes do confirm.")
        else:
            spec["segment_names"] = {}
            spec["instructions"] = ("Rascunho. Confirme com o dono: decisao, metrica de sucesso e dono. Depois do train, o dono da "
                                    "nome e acao a cada segmento em segment_names (ex.: {\"0\": \"fieis: programa de fidelidade\"}).")
        self._write(self.spec_path, spec)  # type: ignore[attr-defined]
        return {"spec": self.policy["project_files"]["spec"], "dataset_version": manifest["version"], "problem_type": task,
                "features": features, "categorical_features": categorical, "excluded": sorted(excluded)}

    # --- train ------------------------------------------------------------------------------------
    def records_unsupervised(self, spec: dict[str, Any]) -> tuple[list[dict[str, Any]], int, str]:
        header, rows, manifest = self.store.read(self.policy["data"]["layer"], spec["dataset"])
        missing = [c for c in spec["features"] + spec.get("categorical_features", []) if c not in header]
        if missing:
            raise UnsupervisedError(f"columns missing from {spec['dataset']}: {', '.join(missing)}")
        keep = [*spec.get("categorical_features", []), *spec.get("sensitive_columns", []),
                *([spec["incident_column"]] if spec.get("incident_column") else [])]
        records, dropped = [], 0
        for index, row in enumerate(rows):
            raw = dict(zip(header, row, strict=False))
            values = {c: _number(raw.get(c)) for c in spec["features"]}
            if any(v is None for v in values.values()):
                dropped += 1
                continue
            records.append({"_row": index, "_id": raw.get(spec.get("id_column") or "") or index, **values, **{c: raw.get(c) for c in keep}})
        return records, dropped, manifest["version"]

    def train_unsupervised(self, spec: dict[str, Any]) -> dict[str, Any]:
        records, dropped, version = self.records_unsupervised(spec)
        if len(records) < self.policy["data"]["min_rows"]:
            raise UnsupervisedError(f"{len(records)} usable rows; the minimum is {self.policy['data']['min_rows']}")
        seed = int(spec["split"]["seed"])
        config = self.policy["unsupervised"]
        result = cluster(records, spec, config, seed) if spec["problem_type"] == "clustering" else detect(records, spec, config, seed)
        record = {
            "schema": "synapse-ml-evaluation.v1",
            "evaluated_at": self._now(),  # type: ignore[attr-defined]
            "spec_hash": self.spec_hash(),  # type: ignore[attr-defined]
            "problem_type": spec["problem_type"],
            "primary_metric": result.get("primary_metric", spec["primary_metric"]),
            "dataset": {"name": spec["dataset"], "version": version, "rows_used": len(records), "rows_dropped": dropped},
            "split": {"method": "none", "train": len(records), "test": 0},
            "baseline": result["baseline"],
            "candidates": result["candidates"],
            "chosen": result["chosen"],
            "ml_qa": result["ml_qa"],
            "preparation": {k: v for k, v in result["preparation"].items() if k in ("columns", "pca")},
            "passed": not result["reasons"],
            "reasons": result["reasons"],
        }
        if spec["problem_type"] == "clustering":
            record["profiles"] = result["profiles"]
        else:
            record["review"] = {"file": config["anomaly"]["review_output"], "size": len(result["review"])}
            self._write(self.root / config["anomaly"]["review_output"], {"spec_hash": record["spec_hash"], "ids": result["review"]})  # type: ignore[attr-defined]
        assignments = result["labels"] if spec["problem_type"] == "clustering" else result["scores"]
        numbered = {str(r["_row"]): a for r, a in zip(records, assignments, strict=False)}
        if self._forget_owner_part(spec, version, numbered):
            record["owner_part_reset"] = "the result changed: the owner must fill segment_names or owner_review again"
        self._write(self.evaluation_path, record)  # type: ignore[attr-defined]
        self._write(self.candidate_path, {  # type: ignore[attr-defined]
            "spec_hash": record["spec_hash"], "dataset_version": version, "metrics": record["chosen"]["metrics"],
            "artifact": {"name": spec["name"], "problem_type": spec["problem_type"], "algorithm": record["chosen"]["algorithm"],
                         "feature_columns": spec["features"], "target_column": spec.get("incident_column") or "", **result["artifact"]},
            "assignments": numbered,
            "flagged_rows": [r["_row"] for r, f in zip(records, result.get("flagged", []), strict=False) if f]})
        return record

    def _forget_owner_part(self, spec: dict[str, Any], version: str, assignments: dict[str, Any]) -> bool:
        """Segment numbers and the reviewed anomalies belong to one training: another result needs the owner again."""
        previous = self._read(self.candidate_path) or {}  # type: ignore[attr-defined]
        if previous.get("dataset_version") == version and previous.get("assignments") == assignments:
            return False
        if spec["problem_type"] == "clustering":
            if not any(str(name).strip() for name in (spec.get("segment_names") or {}).values()):
                return False
            spec["segment_names_previous"], spec["segment_names"] = spec["segment_names"], {}
        else:
            if not int((spec.get("owner_review") or {}).get("reviewed") or 0):
                return False
            spec["owner_review"] = {"reviewed": 0, "confirmed_real": 0}
        self._write(self.spec_path, spec)  # type: ignore[attr-defined]
        return True

    # --- confirm: the owner's part --------------------------------------------------------------------
    def owner_check(self, spec: dict[str, Any], evaluation: dict[str, Any]) -> list[str]:
        if spec["problem_type"] == "association":
            return list(self.association_owner_check(spec, evaluation))  # type: ignore[attr-defined]
        if spec["problem_type"] == "clustering":
            segments = list(evaluation["chosen"]["segment_shares"])
            names = spec.get("segment_names") or {}
            unnamed = [s for s in segments if not str(names.get(s, "")).strip()]
            return [f"name every segment and its action in ml/model_spec.json#segment_names (missing: {', '.join(unnamed)})"] if unnamed else []
        if evaluation["chosen"].get("labeled"):
            return []
        gates = self.policy["unsupervised"]["anomaly"]["gates"]
        review = spec.get("owner_review") or {}
        reviewed, real = int(review.get("reviewed") or 0), int(review.get("confirmed_real") or 0)
        needed = min(int(gates["review_size"]), int(evaluation.get("review", {}).get("size") or gates["review_size"]))
        if reviewed < needed:
            return [f"the owner must review the top {needed} anomalies in {self.policy['unsupervised']['anomaly']['review_output']} "
                    f"and fill owner_review (reviewed {reviewed})"]
        if real / reviewed < float(gates["review_precision_min"]):
            return [f"only {real}/{reviewed} reviewed anomalies are real; the minimum is {gates['review_precision_min']:.0%}"]
        return []

    # --- model card ---------------------------------------------------------------------------------------
    def card_unsupervised_lines(self, spec: dict[str, Any], evaluation: dict[str, Any], approval: dict[str, Any]) -> list[str]:
        chosen = evaluation["chosen"]
        lines = [
            f"# Model card: {spec['name']}", "",
            f"- Modelo registrado: `{approval['model_id']}` ({chosen['algorithm']}, {spec['problem_type']}), aprovado por "
            f"{approval['confirmed_by']} em {approval['confirmed_at']}",
            f"- Decisao apoiada: {spec.get('decision') or 'a confirmar com o dono do modelo'}",
            f"- Metrica de sucesso: {spec.get('success_metric') or 'a confirmar'}; dono: {spec.get('owner') or approval['confirmed_by']}", "",
            "## Dados", "",
            f"- Dataset curado `{spec['dataset']}` versao `{evaluation['dataset']['version']}`: {evaluation['dataset']['rows_used']} linhas usadas, "
            f"{evaluation['dataset']['rows_dropped']} descartadas por valor ausente",
            f"- Features numericas (padronizadas): {', '.join(spec['features'])}; categoricas: {', '.join(spec.get('categorical_features') or []) or 'nenhuma'}",
            f"- PCA: {evaluation.get('preparation', {}).get('pca') or 'nao aplicado'}",
            f"- Fora das features: id `{spec.get('id_column')}`, tempo `{spec.get('time_column')}`, sensiveis {spec.get('sensitive_columns') or 'nenhuma'}", "",
            "## Avaliacao sem alvo", "",
            f"- Baseline ({evaluation['baseline']['name']}): {evaluation['baseline']['metrics']}",
        ]
        lines += [f"- {c['algorithm']}: {c.get('metrics') or c.get('error')}" for c in evaluation["candidates"]]
        lines += [f"- Escolhido {chosen['algorithm']}: {chosen['metrics']}; ganho sobre o baseline {chosen['gain_over_baseline']}"]
        if spec["problem_type"] == "clustering":
            names = spec.get("segment_names") or {}
            lines += ["", "## Segmentos", "", "| Segmento | Nome e acao | Participacao | Estabilidade (Jaccard) | Perfil |", "|---|---|---|---|---|"]
            for s, share in chosen["segment_shares"].items():
                profile = ", ".join(f"{t['feature']} {t['std_mean_diff']:+}" for t in evaluation.get("profiles", {}).get(s, [])) or "-"
                lines.append(f"| {s} | {names.get(s, '-')} | {share:.1%} | {chosen['jaccard_stability'].get(s)} | {profile} |")
        else:
            review = spec.get("owner_review") or {}
            lines += ["", "## Anomalias", "",
                      f"- Taxa esperada (contamination): {chosen['contamination']:.1%}; marcadas: {chosen['flagged']}",
                      f"- Incidentes conhecidos: {'sim' if chosen.get('labeled') else 'nao'}; revisao do dono: "
                      f"{review.get('confirmed_real', 0)}/{review.get('reviewed', 0)} reais"]
        lines += ["", "## QA de ML", ""]
        lines += [f"- {name}: {value}" for name, value in evaluation["ml_qa"]["checks"].items()]
        lines += [f"- limitacao ({i['severity']}): {i['detail']}" for i in evaluation["ml_qa"]["issues"]] or ["- sem problemas encontrados"]
        lines += ["", "## Monitoramento", "", f"- Drift: `{self.policy['monitoring']['drift_command']}` "
                  "(inclui a distribuicao dos segmentos ou das anomalias)", f"- {self.policy['monitoring']['rule']}", ""]
        return lines

    # --- export ---------------------------------------------------------------------------------------
    def export(self) -> dict[str, Any]:
        """Write the approved segments, anomaly scores or association rules as a new curated dataset, with lineage."""
        spec, evaluation, approval = self._approved()  # type: ignore[attr-defined]
        if spec.get("frequency"):
            result = self.export_forecast(spec, evaluation, approval)  # type: ignore[attr-defined]
            if self.tracking:  # type: ignore[attr-defined]
                result["checks_dataset"] = self.write_checks(spec, self.track()["checks"])  # type: ignore[attr-defined]
            return self._with_analytics(result, [])
        if spec["problem_type"] not in self.policy["unsupervised"]["tasks"]:
            raise UnsupervisedError("export is for forecasts and models without a target (clustering, anomaly, association)")
        if spec["problem_type"] == "association":
            return self._with_analytics(self.export_association(), [])  # type: ignore[attr-defined]
        candidate = self._read(self.candidate_path) or {}  # type: ignore[attr-defined]
        if candidate.get("spec_hash") != evaluation["spec_hash"]:
            raise UnsupervisedError("the candidate does not match the evaluation: run train again")
        layer = self.policy["data"]["layer"]
        header, rows, manifest = self.store.read(layer, spec["dataset"])
        assignments, flagged = candidate["assignments"], set(candidate.get("flagged_rows") or [])
        names = spec.get("segment_names") or {}
        if spec["problem_type"] == "clustering":
            name, extra = f"{spec['dataset']}_segments", ["segment", "segment_name"]

            def added(index: int) -> list[Any]:
                label = assignments.get(str(index))
                return [] if label is None else [label, names.get(str(label), "Sem grupo definido" if label == -1 else "")]
        else:
            name, extra = f"{spec['dataset']}_anomalies", ["anomaly_score", "is_anomaly"]

            def added(index: int) -> list[Any]:
                score = assignments.get(str(index))
                return [] if score is None else [score, 1 if index in flagged else 0]
        out = [[*row, *added(i)] if added(i) else [*row, "", ""] for i, row in enumerate(rows)]
        written = self.store.write_rows(layer, name[:64], [*header, *extra], out,
                                        parents=[{"layer": layer, "dataset": spec["dataset"], "version": manifest["version"]}],
                                        transformations=[{"step": f"ml_{spec['problem_type']}", "model_id": approval["model_id"],
                                                          "approved_by": approval["confirmed_by"]}])
        result = {"dataset": written["dataset"], "layer": layer, "version": written["version"], "rows": written["rows"], "columns_added": extra,
                  "model_id": approval["model_id"]}
        return self._with_analytics(result, spec["features"])

    def _with_analytics(self, result: dict[str, Any], features: list[str]) -> dict[str, Any]:
        analytics_policy = self.root / "config" / "analytics_policy.json"
        if analytics_policy.exists():  # projects with the analytics module get KPIs per segment drafted right away
            import json  # noqa: PLC0415

            from scripts.synapse_lib.analytics.ml_segments import merge  # noqa: PLC0415

            policy = json.loads(analytics_policy.read_text(encoding="utf-8-sig"))
            result["analytics"] = merge(self.root, policy, {result["dataset"]: features})
        return result
