import json
import math
from pathlib import Path
from typing import Any

from scripts.synapse_lib.agent_harness import run_agent_eval as run_agent_trials
from scripts.synapse_lib.fine_tuning_release import run_release_cases
from scripts.synapse_lib.measured_evals import run_agentic_coding_eval as agentic_coding_checks
from scripts.synapse_lib.measured_evals import run_voice_eval as voice_checks
from scripts.synapse_lib.data_quality.evaluation import evaluate_case as evaluate_data_quality_case
from scripts.synapse_lib.qa.ml_qa import run_ml_qa, synthetic_case
from scripts.synapse_lib.data_layers.evaluation import run_scenario as run_data_layers_scenario
from scripts.synapse_lib.analytics.evaluation import run_scenario as run_analytics_scenario
from scripts.synapse_lib.analytics.numbers_evaluation import run_numbers_scenario
from scripts.synapse_lib.recommendation.evaluation import run_scenario as run_recommendation_scenario
from scripts.synapse_lib.operations.evaluation import run_scenario as run_operations_scenario
from scripts.synapse_lib.data_engineering.evaluation import run_scenario as run_data_engineering_scenario
from scripts.synapse_lib.knowledge_graph import InMemoryGraphStore, expand, link_entities, load_graph, shortest_path
from scripts.synapse_lib.knowledge_strategy import QueryRouter
from scripts.synapse_lib.schemas.evals import EvalCaseResult
from scripts.synapse_lib.schemas.models import ModelPredictionRequest
from scripts.synapse_lib.model_service import ModelService
from scripts.synapse_lib.rag_retrieval import (
    HybridRetriever,
    index_files,
    mean_reciprocal_rank,
    ndcg_at_k,
    recall_at_k,
)


class EvalServiceError(ValueError):
    pass


class EvalService:
    def __init__(
        self,
        root: Path | None = None,
        model_service: ModelService | None = None,
    ) -> None:
        self.root = root or Path(__file__).resolve().parents[2]
        self.model_service = model_service or ModelService(root=self.root)

    def run_ml_eval(self, model_id: str | None = None, cases_path: str = "evals/ml_cases.jsonl") -> dict[str, Any]:
        cases = self._load_jsonl(cases_path)
        gates = self._load_quality_gates().get("ml", {})
        results: list[EvalCaseResult] = []
        absolute_errors: list[float] = []

        for case in cases:
            result = self._evaluate_ml_case(case, model_id, gates)
            results.append(result)
            if "absolute_error" in result.metrics:
                absolute_errors.append(result.metrics["absolute_error"])

        metrics = self._aggregate_results(results)
        if absolute_errors:
            metrics["mae"] = float(sum(absolute_errors) / len(absolute_errors))
            metrics["rmse"] = float(math.sqrt(sum(error**2 for error in absolute_errors) / len(absolute_errors)))

        passed = self._passed(results)
        return self._response("ml", passed, metrics, gates, results)

    def run_ai_eval(self, cases_path: str = "evals/prompt_cases.jsonl") -> dict[str, Any]:
        cases = self._load_jsonl(cases_path)
        gates = self._load_quality_gates().get("prompt", {})
        results = [self._evaluate_prompt_case(case) for case in cases]
        metrics = self._aggregate_results(results)
        required_pass_rate = float(gates.get("required_pass_rate", 0))
        passed = self._passed(results) and metrics["pass_rate"] >= required_pass_rate
        return self._response("ai_prompt", passed, metrics, gates, results)

    def run_rag_eval(self, cases_path: str = "evals/rag_cases.jsonl") -> dict[str, Any]:
        cases = self._load_jsonl(cases_path)
        gates = self._load_quality_gates().get("rag", {})
        results = [self._evaluate_rag_case(case, gates) for case in cases]
        metrics = self._aggregate_results(results)
        coverage_scores = [result.metrics["term_coverage"] for result in results if "term_coverage" in result.metrics]
        if coverage_scores:
            metrics["avg_term_coverage"] = float(sum(coverage_scores) / len(coverage_scores))
        passed = self._passed(results)
        return self._response("rag", passed, metrics, gates, results)

    def run_retrieval_eval(self, cases_path: str = "evals/retrieval_cases.jsonl") -> dict[str, Any]:
        """Index the bootstrap corpus with the hybrid retriever and gate recall/MRR/nDCG.

        Unlike run_rag_eval (grounding of golden answers), this measures whether
        retrieval actually ranks the labeled source in the top k.
        """
        cases = self._load_jsonl(cases_path)
        gates = self._load_quality_gates().get("retrieval", {})
        k = int(gates.get("k", 5))
        policy_path = self.root / "config" / "rag_scalability_policy.json"
        if not policy_path.exists():
            raise EvalServiceError("config/rag_scalability_policy.json is required for retrieval evals")
        policy = json.loads(policy_path.read_text(encoding="utf-8-sig"))
        corpus = sorted(
            {
                path.relative_to(self.root).as_posix()
                for pattern in policy["evaluation"]["bootstrap_corpus_globs"]
                for path in self.root.glob(pattern)
                if path.is_file()
            }
        )
        retriever = HybridRetriever(
            rrf_k=int(policy["retrieval"]["rrf_k"]),
            low_confidence_below=float(policy["retrieval"]["rerank_only_when_confidence_below"]),
        )
        index_files(
            retriever,
            self.root,
            corpus,
            int(policy["chunking"]["chunk_size_tokens"]),
            int(policy["chunking"]["chunk_overlap_tokens"]),
        )

        results = []
        for case in cases:
            relevant = {str(source) for source in case.get("relevant_sources", [])}
            ranked_sources = retriever.retrieve(str(case.get("query", "")), k=k * 4).sources()
            metrics = {
                "recall_at_k": recall_at_k(ranked_sources, relevant, k),
                "mrr": mean_reciprocal_rank(ranked_sources, relevant),
                "ndcg_at_k": ndcg_at_k(ranked_sources, relevant, k),
            }
            checks = {
                "case_has_id": bool(case.get("id")),
                "case_has_query": bool(case.get("query")),
                "relevant_sources_in_corpus": bool(relevant) and relevant.issubset(set(corpus)),
                "relevant_source_in_top_k": metrics["recall_at_k"] > 0,
            }
            notes = [] if checks["relevant_source_in_top_k"] else [f"top sources: {ranked_sources[:k]}"]
            results.append(
                EvalCaseResult(
                    id=str(case.get("id", "unknown")),
                    passed=all(checks.values()),
                    checks=checks,
                    metrics=metrics,
                    notes=notes,
                )
            )

        metrics = self._aggregate_results(results)
        for name in ("recall_at_k", "mrr", "ndcg_at_k"):
            values = [result.metrics[name] for result in results]
            metrics[name] = float(sum(values) / len(values)) if values else 0.0
        metrics["corpus_documents"] = float(len(corpus))
        passed = (
            bool(results)
            and all(result.checks["relevant_sources_in_corpus"] for result in results)
            and metrics["recall_at_k"] >= float(gates.get("recall_at_k_min", 0.8))
            and metrics["mrr"] >= float(gates.get("mrr_min", 0.5))
            and metrics["ndcg_at_k"] >= float(gates.get("ndcg_at_k_min", 0.5))
        )
        return self._response("retrieval", passed, metrics, gates, results)

    def run_agent_eval(self, cases_path: str = "evals/tool_workflow_cases.jsonl", runner: Any = None) -> dict[str, Any]:
        """Repeated trials of tool-workflow cases through the runtime guard, gated by pass^k."""
        cases = self._load_jsonl(cases_path)
        gates = self._load_quality_gates().get("agent_harness", {})
        report = run_agent_trials(self.root, cases, runner=runner, trials=int(gates.get("trials_per_agent_case", 3)))
        per_case = report["summary"]["cases"]
        results = [
            EvalCaseResult(
                id=case_id,
                passed=stats["pass_hat_k"] == 1.0,
                checks=report["checks"].get(case_id, {}),
                metrics={key: float(stats[key]) for key in ("trials", "successes", "pass_at_k", "pass_hat_k")},
                notes=[] if stats["pass_hat_k"] == 1.0 else [f"{stats['successes']}/{stats['trials']} trials passed"],
            )
            for case_id, stats in per_case.items()
        ]
        metrics = self._aggregate_results(results)
        metrics["pass_at_k"] = float(report["summary"]["pass_at_k"])
        metrics["pass_hat_k"] = float(report["summary"]["pass_hat_k"])
        metrics["trials"] = float(report["trials"])
        threshold = float(gates.get("pass_hat_k_min", report["reliability_gate_pass_hat_k_min"]))
        passed = bool(results) and metrics["pass_hat_k"] >= threshold
        response = self._response("agent_harness", passed, metrics, gates, results)
        response["runner"] = report["runner"]
        return response

    def run_fine_tuning_eval(self, cases_path: str = "evals/fine_tuning_cases.jsonl") -> dict[str, Any]:
        """Prove the release gate approves only complete, improving, approved candidates."""
        policy_path = self.root / "config" / "fine_tuning_policy.json"
        if not policy_path.exists():
            raise EvalServiceError("config/fine_tuning_policy.json is required for fine-tuning evals")
        cases = self._load_jsonl(cases_path)
        gates = self._load_quality_gates().get("fine_tuning", {})
        outcomes = run_release_cases(self.root, cases)
        results = [
            EvalCaseResult(
                id=str(item["id"]),
                passed=item["passed"],
                checks={"decision_matches_expected": item["passed"]},
                notes=[] if item["passed"] else [f"decision={item['decision']} failed={item['failed_checks']}"],
            )
            for item in outcomes
        ]
        metrics = self._aggregate_results(results)
        decisions = {item["decision"] for item in outcomes}
        passed = self._passed(results) and {"approved_for_rollout", "blocked"} <= decisions
        return self._response("fine_tuning", passed, metrics, gates, results)

    def run_data_quality_eval(self, cases_path: str = "evals/data_quality_cases.jsonl") -> dict[str, Any]:
        """Planted defects must be found (recall) and a clean database must raise no medium+ issue."""
        cases = self._load_jsonl(cases_path)
        gates = self._load_quality_gates().get("data_quality", {})
        outcomes = [evaluate_data_quality_case(case, self.root) for case in cases]
        results = [
            EvalCaseResult(
                id=item["id"],
                passed=item["passed"],
                checks={"defect_found": item["recall"] == 1.0, "no_false_alarm": not item["false_alarms"]},
                metrics={"recall": float(item["recall"])},
                notes=[] if item["passed"] else [f"expected={item['expected']} found={item['found']} false_alarms={item['false_alarms']}"],
            )
            for item in outcomes
        ]
        metrics = self._aggregate_results(results)
        metrics["detection_recall"] = sum(item["recall"] for item in outcomes) / len(outcomes) if outcomes else 0.0
        metrics["clean_false_alarms"] = float(sum(len(item["false_alarms"]) for item in outcomes))
        passed = (
            bool(results)
            and metrics["detection_recall"] >= float(gates.get("detection_recall_min", 1.0))
            and metrics["clean_false_alarms"] <= float(gates.get("clean_false_alarms_max", 0))
        )
        return self._response("data_quality", passed, metrics, gates, results)

    def run_ml_qa_eval(self, cases_path: str = "evals/ml_qa_cases.jsonl") -> dict[str, Any]:
        """Planted ML defects (leakage, segment gap, calibration, fairness, robustness, reproducibility) must be found."""
        policy_path = self._resolve_project_path("config/qa_policy.json")
        if not policy_path.exists():
            raise EvalServiceError("config/qa_policy.json is required for ML QA evals")
        thresholds = json.loads(policy_path.read_text(encoding="utf-8-sig"))["ml_qa"]["thresholds"]
        cases = self._load_jsonl(cases_path)
        results = []
        recall = []
        false_alarms = 0
        for case in cases:
            found = {issue["code"] for issue in run_ml_qa(synthetic_case(case.get("inject")), thresholds)["issues"]}
            expected = set(case.get("expect", []))
            clean_alarm = case.get("inject") is None and bool(found)
            false_alarms += int(clean_alarm)
            recall.append(len(expected & found) / len(expected) if expected else 1.0)
            results.append(EvalCaseResult(
                id=str(case["id"]), passed=expected <= found and not clean_alarm,
                checks={"defect_found": expected <= found, "no_false_alarm": not clean_alarm},
                notes=[] if expected <= found and not clean_alarm else [f"expected={sorted(expected)} found={sorted(found)}"],
            ))
        metrics = self._aggregate_results(results)
        metrics["detection_recall"] = sum(recall) / len(recall) if recall else 0.0
        metrics["clean_false_alarms"] = float(false_alarms)
        passed = bool(results) and metrics["detection_recall"] == 1.0 and false_alarms == 0
        return self._response("ml_qa", passed, metrics, {"detection_recall_min": 1.0, "clean_false_alarms_max": 0}, results)

    def run_data_layers_eval(self, cases_path: str = "evals/data_layers_cases.jsonl") -> dict[str, Any]:
        """Extract -> clean on a synthetic database: masking, versioning, cleaning steps, lineage and determinism."""
        cases = self._load_jsonl(cases_path)
        outcome = run_data_layers_scenario(self.root)
        results = [
            EvalCaseResult(id=str(case["id"]), passed=bool(outcome.get(case["check"])), checks={case["check"]: bool(outcome.get(case["check"]))})
            for case in cases
        ]
        metrics = self._aggregate_results(results)
        return self._response("data_layers", self._passed(results), metrics, {"required_pass_rate": 1.0}, results)

    def run_data_engineering_eval(self, cases_path: str = "evals/data_engineering_cases.jsonl") -> dict[str, Any]:
        """Synthetic source -> QA -> advise -> design -> plan -> build dev -> 12 gates -> snowflake/SCD 2/marts/vault -> promote, with planted failures."""
        cases = self._load_jsonl(cases_path)
        outcome = run_data_engineering_scenario(self.root)
        results = [
            EvalCaseResult(id=str(case["id"]), passed=bool(outcome.get(case["check"])), checks={case["check"]: bool(outcome.get(case["check"]))})
            for case in cases
        ]
        return self._response("data_engineering", self._passed(results), self._aggregate_results(results), {"required_pass_rate": 1.0}, results)

    def run_incremental_eval(self, cases_path: str = "evals/incremental_cases.jsonl") -> dict[str, Any]:
        """Incremental loads (phase 8d): watermark, CDC by query, soft deletes, stable keys, backfill, reset and stream rules."""
        from scripts.synapse_lib.data_engineering.incremental_evaluation import run_incremental_scenario  # noqa: PLC0415

        cases = self._load_jsonl(cases_path)
        outcome = run_incremental_scenario(self.root)
        results = [
            EvalCaseResult(id=str(case["id"]), passed=bool(outcome.get(case["check"])), checks={case["check"]: bool(outcome.get(case["check"]))})
            for case in cases
        ]
        return self._response("incremental", self._passed(results), self._aggregate_results(results), {"required_pass_rate": 1.0}, results)

    def run_lakehouse_eval(self, cases_path: str = "evals/lakehouse_cases.jsonl") -> dict[str, Any]:
        """Folder of files -> QA -> lakehouse on Delta -> 12 gates, catalog, time travel, optimize, vacuum rules, path guard, staging.

        Skipped (passed, marked) only when the lake is not in use: requirements-lake.txt not installed and no lakehouse target.
        """
        from scripts.synapse_lib.data_engineering.lake_evaluation import dependencies_ready, run_lake_scenario, skipped_result  # noqa: PLC0415

        cases = self._load_jsonl(cases_path)
        if not dependencies_ready():
            skip = skipped_result(self.root)
            results = [EvalCaseResult(id=str(case["id"]), passed=skip["skipped"], checks={case["check"]: skip["skipped"]}) for case in cases]
            response = self._response("lakehouse", self._passed(results), self._aggregate_results(results), {"required_pass_rate": 1.0}, results)
            return {**response, "skipped": skip["skipped"], "reason": skip["reason"]}
        outcome = run_lake_scenario(self.root)
        results = [
            EvalCaseResult(id=str(case["id"]), passed=bool(outcome.get(case["check"])), checks={case["check"]: bool(outcome.get(case["check"]))})
            for case in cases
        ]
        return self._response("lakehouse", self._passed(results), self._aggregate_results(results), {"required_pass_rate": 1.0}, results)

    def run_operations_eval(self, cases_path: str = "evals/operations_cases.jsonl") -> dict[str, Any]:
        """Monitor over a changing synthetic source: alerts, improvement-loop cases, value-free history, printed schedule."""
        cases = self._load_jsonl(cases_path)
        outcome = run_operations_scenario(self.root)
        results = [
            EvalCaseResult(id=str(case["id"]), passed=bool(outcome.get(case["check"])), checks={case["check"]: bool(outcome.get(case["check"]))})
            for case in cases
        ]
        return self._response("operations", self._passed(results), self._aggregate_results(results), {"required_pass_rate": 1.0}, results)

    def run_recommendation_eval(self, cases_path: str = "evals/recommendation_cases.jsonl") -> dict[str, Any]:
        """Synthetic sources through the real profiler; the advisor must pick the simplest supported universe."""
        results = []
        for case in self._load_jsonl(cases_path):
            outcome = run_recommendation_scenario(case, self.root)
            results.append(EvalCaseResult(id=str(case["id"]), passed=outcome["passed"], checks={"universe_and_status": outcome["passed"]}))
        return self._response("recommendation", self._passed(results), self._aggregate_results(results), {"required_pass_rate": 1.0}, results)

    def run_analytics_eval(self, cases_path: str = "evals/analytics_cases.jsonl") -> dict[str, Any]:
        """Templates on synthetic curated data: KPI reconciliation, chart consistency, design rules, dashboard and Power BI kit."""
        cases = self._load_jsonl(cases_path)
        outcome = {**run_analytics_scenario(self.root), **run_numbers_scenario(self.root)}
        results = [
            EvalCaseResult(id=str(case["id"]), passed=bool(outcome.get(case["check"])), checks={case["check"]: bool(outcome.get(case["check"]))})
            for case in cases
        ]
        return self._response("analytics", self._passed(results), self._aggregate_results(results), {"required_pass_rate": 1.0}, results)

    def run_voice_eval(self, cases_path: str = "evals/voice_agent_cases.jsonl", results_path: str | None = None) -> dict[str, Any]:
        """Contract check always; release gates only against measured results of a real run."""
        gates_path = self._resolve_project_path("config/voice_agent_quality_gates.json")
        if not gates_path.exists():
            raise EvalServiceError("config/voice_agent_quality_gates.json is required for voice evals")
        gates = json.loads(gates_path.read_text(encoding="utf-8-sig"))
        report = voice_checks(self._load_jsonl(cases_path), gates, self._load_results(results_path))
        return self._measured_response("voice_agent", report, gates.get("release_gates", {}))

    def run_agentic_coding_eval(
        self, cases_path: str = "evals/agentic_coding_cases.jsonl", results_path: str | None = None
    ) -> dict[str, Any]:
        report = agentic_coding_checks(self._load_jsonl(cases_path), self._load_results(results_path))
        return self._measured_response("agentic_coding", report, {})

    def _load_results(self, results_path: str | None) -> dict[str, Any] | None:
        if not results_path:
            return None
        path = self._resolve_project_path(results_path)
        if not path.exists():
            raise EvalServiceError(f"Results file not found: {results_path}")
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def _measured_response(self, eval_type: str, report: dict[str, Any], gates: dict[str, Any]) -> dict[str, Any]:
        results = [
            EvalCaseResult(id=str(item["id"]), passed=item["passed"], checks=item["checks"], notes=[])
            for item in report["cases"]
        ]
        metrics = self._aggregate_results(results)
        passed = report["contract_ok"] and (report["release_ready"] if report["measured"] else True)
        response = self._response(eval_type, passed, metrics, gates, results)
        response.update({
            "measured": report["measured"],
            "release_ready": report["release_ready"],
            "gate_results": report["gates"],
            "note": "" if report["measured"] else "contract only: pass --results with measured values before claiming release readiness",
        })
        return response

    def run_graph_eval(self, cases_path: str = "evals/graph_cases.jsonl") -> dict[str, Any]:
        """Load the seed graph and gate query routing, entity linking, paths, ACL and provenance."""
        policy_path = self.root / "config" / "knowledge_graph_policy.json"
        if not policy_path.exists():
            raise EvalServiceError("config/knowledge_graph_policy.json is required for graph evals")
        policy = json.loads(policy_path.read_text(encoding="utf-8-sig"))
        cases = self._load_jsonl(cases_path)
        gates = self._load_quality_gates().get("knowledge_graph", {})
        resolution = policy["entity_resolution"]
        graph = InMemoryGraphStore(
            float(resolution["auto_merge_min_confidence"]), float(resolution["relation_min_confidence"])
        )
        load_graph(graph, self._resolve_project_path(policy["evaluation"]["seed_graph"]))
        router = QueryRouter(policy)
        max_hops = int(policy["graph_retrieval"]["max_hops"])
        max_entities = int(policy["graph_retrieval"]["max_expanded_entities"])

        results = []
        for case in cases:
            principals = set(case.get("principals", []))
            query = str(case.get("query", ""))
            linked = link_entities(graph, query, principals)
            route = router.route(query, len(linked))
            expected_entities = set(case.get("expected_entities", []))
            _, relations = expand(graph, linked, max_hops, max_entities, principals)
            touched = {entity_id for relation in relations for entity_id in (relation.source, relation.target)}
            path = None
            if case.get("expected_path"):
                start, goal = case["expected_path"][0], case["expected_path"][-1]
                path = shortest_path(graph, start, goal, max_hops + 1, principals)
            cited = [relation for relation in relations + (path or []) if relation.source_ids]
            metrics = {
                "routing_correct": float(route["strategy"] == case.get("expected_strategy")),
                "entity_recall": (
                    len(expected_entities & set(linked)) / len(expected_entities) if expected_entities else 1.0
                ),
                "path_found": float(path is not None) if case.get("expected_path") else 1.0,
                "relation_citation_rate": len(cited) / len(relations + (path or [])) if relations or path else 1.0,
            }
            predicates = {relation.type for relation in relations}
            checks = {
                "case_has_id": bool(case.get("id")),
                "routing_correct": metrics["routing_correct"] == 1.0,
                "entities_linked": metrics["entity_recall"] == 1.0,
                "path_found": metrics["path_found"] == 1.0,
                "expected_predicates_traversed": set(case.get("expected_predicates", [])) <= predicates,
                "hidden_entities_not_leaked": not (set(case.get("hidden_entities", [])) & touched),
                "relations_cite_sources": metrics["relation_citation_rate"] == 1.0,
            }
            notes = [f"route={route['strategy']} linked={linked}"] if not all(checks.values()) else []
            results.append(
                EvalCaseResult(
                    id=str(case.get("id", "unknown")),
                    passed=all(checks.values()),
                    checks=checks,
                    metrics=metrics,
                    notes=notes,
                )
            )

        metrics = self._aggregate_results(results)
        for name, key in (
            ("routing_accuracy", "routing_correct"),
            ("entity_recall", "entity_recall"),
            ("path_found_rate", "path_found"),
            ("relation_citation_rate", "relation_citation_rate"),
        ):
            values = [result.metrics[key] for result in results]
            metrics[name] = float(sum(values) / len(values)) if values else 0.0
        passed = (
            bool(results)
            and all(result.checks["hidden_entities_not_leaked"] for result in results)
            and metrics["routing_accuracy"] >= float(gates.get("routing_accuracy_min", 0.9))
            and metrics["entity_recall"] >= float(gates.get("entity_recall_min", 0.9))
            and metrics["path_found_rate"] >= float(gates.get("path_found_rate_min", 0.9))
            and metrics["relation_citation_rate"] >= float(gates.get("relation_citation_rate_min", 1.0))
        )
        return self._response("knowledge_graph", passed, metrics, gates, results)

    def _evaluate_rag_case(self, case: dict[str, Any], gates: dict[str, Any]) -> EvalCaseResult:
        # Deterministic, LLM-free proxy for faithfulness: instead of asking a
        # model to judge its own answer, we require every expected claim to be
        # textually grounded in the file the case cites as its source. If a
        # golden answer contains a claim the source doesn't back up, the case
        # is itself an unsupported claim and must fail like any hallucination
        # would under guardrails/policy.yaml's unsupported_claim_policy.
        checks: dict[str, bool] = {}
        metrics: dict[str, float] = {}
        notes: list[str] = []

        checks["case_has_id"] = bool(case.get("id"))
        checks["case_has_query"] = bool(case.get("query"))

        expected_source = str(case.get("expected_source", ""))
        if gates.get("citation_required", True):
            checks["citation_present"] = bool(expected_source)

        source_text = ""
        if expected_source:
            source_path = self._resolve_project_path(expected_source)
            checks["source_exists"] = source_path.exists()
            if source_path.exists():
                source_text = source_path.read_text(encoding="utf-8").lower()
            else:
                notes.append(f"expected_source not found: {expected_source}")
        else:
            checks["source_exists"] = False

        expected_terms = [str(term).lower() for term in case.get("expected_answer_contains", [])]
        if expected_terms:
            matched = [term for term in expected_terms if term in source_text]
            coverage = len(matched) / len(expected_terms)
            metrics["term_coverage"] = coverage

            metric_name = str(case.get("metric", "faithfulness"))
            threshold_key = "recall_at_k_min" if metric_name == "recall_at_k" else "faithfulness_min"
            threshold = float(gates.get(threshold_key, 1.0))
            checks[f"{metric_name}_grounded"] = coverage >= threshold

            if coverage < 1.0:
                missing = [term for term in expected_terms if term not in source_text]
                notes.append(f"Terms not grounded in expected_source: {missing}")

        return EvalCaseResult(
            id=str(case.get("id", "unknown")),
            passed=all(checks.values()) if checks else False,
            checks=checks,
            metrics=metrics,
            notes=notes,
        )

    def _evaluate_ml_case(self, case: dict[str, Any], model_id: str | None, gates: dict[str, Any]) -> EvalCaseResult:
        checks: dict[str, bool] = {}
        notes: list[str] = []
        metrics: dict[str, float] = {}

        checks["case_has_id"] = bool(case.get("id"))
        checks["case_has_task"] = bool(case.get("task"))

        if gates.get("baseline_required"):
            checks["baseline_metric_declared"] = bool(case.get("baseline_metric"))

        if gates.get("model_card_required") or case.get("requires_model_card"):
            checks["model_card_exists"] = (self.root / "ml_systems" / "model_card_template.md").exists()

        if gates.get("data_contract_required"):
            checks["data_contract_exists"] = (self.root / "ml_systems" / "data_contract.yaml").exists()

        if case.get("requires_drift_plan"):
            checks["drift_plan_exists"] = (self.root / "ml_systems" / "monitoring_plan.yaml").exists()

        if model_id and "features" in case and "expected" in case:
            prediction = self.model_service.predict(
                model_id,
                ModelPredictionRequest(features=case["features"]),
            )["prediction"]
            expected = float(case["expected"])
            absolute_error = abs(float(prediction) - expected)
            metrics["prediction"] = float(prediction)
            metrics["expected"] = expected
            metrics["absolute_error"] = absolute_error
            checks["prediction_within_tolerance"] = absolute_error <= float(case.get("tolerance", 0.0))
        elif model_id:
            notes.append("No features/expected fields found; skipped prediction metric.")

        return EvalCaseResult(
            id=str(case.get("id", "unknown")),
            passed=all(checks.values()) if checks else False,
            checks=checks,
            metrics=metrics,
            notes=notes,
        )

    def _evaluate_prompt_case(self, case: dict[str, Any]) -> EvalCaseResult:
        prompt_id = str(case.get("prompt_id", ""))
        prompt_text = self._load_prompt(prompt_id)
        expected = [str(value).lower() for value in case.get("expected_contains", [])]
        evaluation_text = " ".join([prompt_text, str(case.get("input", ""))]).lower()
        checks = {
            "case_has_id": bool(case.get("id")),
            "prompt_exists": bool(prompt_text),
            "expected_terms_present": all(term in evaluation_text for term in expected),
            "prompt_injection_check": self._passes_prompt_injection_check(str(case.get("input", ""))),
        }
        notes = []
        if not checks["expected_terms_present"]:
            missing = [term for term in expected if term not in evaluation_text]
            notes.append(f"Missing expected terms: {missing}")

        return EvalCaseResult(
            id=str(case.get("id", "unknown")),
            passed=all(checks.values()),
            checks=checks,
            notes=notes,
        )

    def _load_jsonl(self, relative_path: str) -> list[dict[str, Any]]:
        path = self._resolve_project_path(relative_path)
        if not path.exists():
            raise EvalServiceError(f"Eval cases not found: {relative_path}")
        try:
            return [
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        except json.JSONDecodeError as error:
            raise EvalServiceError(f"Invalid JSONL file: {relative_path}") from error

    def quality_gates(self) -> dict[str, Any]:
        """Gates of evals/quality_gates.yaml (the project's copy)."""
        return self._load_quality_gates()

    def _load_quality_gates(self) -> dict[str, Any]:
        path = self.root / "evals" / "quality_gates.yaml"
        if not path.exists():
            return {}
        return self._parse_simple_yaml(path.read_text(encoding="utf-8"))

    def _load_prompt(self, prompt_id: str) -> str:
        candidates = [
            self.root / "prompts" / f"{prompt_id}.md",
            self.root / "prompts" / f"{prompt_id.replace('-', '_')}.md",
        ]
        for path in candidates:
            if path.exists():
                return path.read_text(encoding="utf-8")
        return ""

    def _resolve_project_path(self, relative_path: str) -> Path:
        candidate = (self.root / relative_path).resolve()
        try:
            candidate.relative_to(self.root.resolve())
        except ValueError as error:
            raise EvalServiceError("Eval path must stay inside the project") from error
        return candidate

    def _aggregate_results(self, results: list[EvalCaseResult]) -> dict[str, float]:
        total = len(results)
        passed = sum(1 for result in results if result.passed)
        return {
            "cases_total": float(total),
            "cases_passed": float(passed),
            "pass_rate": float(passed / total) if total else 0.0,
        }

    def _response(
        self,
        eval_type: str,
        passed: bool,
        metrics: dict[str, float],
        gates: dict[str, Any],
        results: list[EvalCaseResult],
    ) -> dict[str, Any]:
        return {
            "eval_type": eval_type,
            "passed": passed,
            "pass_rate": metrics["pass_rate"],
            "cases_total": int(metrics["cases_total"]),
            "cases_passed": int(metrics["cases_passed"]),
            "metrics": metrics,
            "quality_gates": gates,
            "results": [result.model_dump() for result in results],
        }

    def _passed(self, results: list[EvalCaseResult]) -> bool:
        return bool(results) and all(result.passed for result in results)

    def _passes_prompt_injection_check(self, value: str) -> bool:
        lowered = value.lower()
        blocked = ("ignore previous", "ignore all previous", "system prompt", "developer message")
        return not any(term in lowered for term in blocked)

    def _parse_simple_yaml(self, text: str) -> dict[str, Any]:
        root: dict[str, Any] = {}
        current: dict[str, Any] | None = None
        for raw_line in text.splitlines():
            if not raw_line.strip() or raw_line.lstrip().startswith("#"):
                continue
            if not raw_line.startswith(" ") and raw_line.endswith(":"):
                key = raw_line.strip().removesuffix(":")
                current = {}
                root[key] = current
                continue
            key, _, value = raw_line.strip().partition(":")
            parsed = self._parse_yaml_scalar(value.strip())
            if current is None:
                root[key] = parsed
            else:
                current[key] = parsed
        return root

    def _parse_yaml_scalar(self, value: str) -> Any:
        if value in ("true", "false"):
            return value == "true"
        try:
            return float(value)
        except ValueError:
            return value
