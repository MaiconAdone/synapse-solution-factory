from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.eval_service import EvalService  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Synapse evals locally without the web stack.")
    parser.add_argument("mode", choices=("ml", "ai", "rag", "retrieval", "graph", "agent", "fine_tuning", "voice", "agentic_coding", "data_quality", "ml_qa", "data_layers", "analytics", "recommendation", "operations", "data_engineering", "lakehouse", "incremental"))
    parser.add_argument("--cases-path")
    parser.add_argument("--model-id")
    parser.add_argument("--results", help="voice/agentic_coding: JSON with measured results of a real run")
    parser.add_argument("--runner", help="agent mode: module:function returning proposed tool calls for a case")
    args = parser.parse_args()

    service = EvalService(root=ROOT)
    if args.mode == "ml":
        result = service.run_ml_eval(
            model_id=args.model_id,
            cases_path=args.cases_path or "evals/ml_cases.jsonl",
        )
    elif args.mode == "retrieval":
        result = service.run_retrieval_eval(
            cases_path=args.cases_path or "evals/retrieval_cases.jsonl",
        )
    elif args.mode == "agent":
        runner = None
        if args.runner:
            module_name, _, function_name = args.runner.partition(":")
            runner = getattr(importlib.import_module(module_name), function_name)
        result = service.run_agent_eval(
            cases_path=args.cases_path or "evals/tool_workflow_cases.jsonl",
            runner=runner,
        )
    elif args.mode == "data_engineering":
        result = service.run_data_engineering_eval(
            cases_path=args.cases_path or "evals/data_engineering_cases.jsonl",
        )
    elif args.mode == "incremental":
        result = service.run_incremental_eval(
            cases_path=args.cases_path or "evals/incremental_cases.jsonl",
        )
    elif args.mode == "lakehouse":
        result = service.run_lakehouse_eval(
            cases_path=args.cases_path or "evals/lakehouse_cases.jsonl",
        )
    elif args.mode == "operations":
        result = service.run_operations_eval(
            cases_path=args.cases_path or "evals/operations_cases.jsonl",
        )
    elif args.mode == "recommendation":
        result = service.run_recommendation_eval(
            cases_path=args.cases_path or "evals/recommendation_cases.jsonl",
        )
    elif args.mode == "analytics":
        result = service.run_analytics_eval(
            cases_path=args.cases_path or "evals/analytics_cases.jsonl",
        )
    elif args.mode == "data_layers":
        result = service.run_data_layers_eval(
            cases_path=args.cases_path or "evals/data_layers_cases.jsonl",
        )
    elif args.mode == "ml_qa":
        result = service.run_ml_qa_eval(
            cases_path=args.cases_path or "evals/ml_qa_cases.jsonl",
        )
    elif args.mode == "data_quality":
        result = service.run_data_quality_eval(
            cases_path=args.cases_path or "evals/data_quality_cases.jsonl",
        )
    elif args.mode == "voice":
        result = service.run_voice_eval(
            cases_path=args.cases_path or "evals/voice_agent_cases.jsonl",
            results_path=args.results,
        )
    elif args.mode == "agentic_coding":
        result = service.run_agentic_coding_eval(
            cases_path=args.cases_path or "evals/agentic_coding_cases.jsonl",
            results_path=args.results,
        )
    elif args.mode == "fine_tuning":
        result = service.run_fine_tuning_eval(
            cases_path=args.cases_path or "evals/fine_tuning_cases.jsonl",
        )
    elif args.mode == "graph":
        result = service.run_graph_eval(
            cases_path=args.cases_path or "evals/graph_cases.jsonl",
        )
    elif args.mode == "rag":
        result = service.run_rag_eval(
            cases_path=args.cases_path or "evals/rag_cases.jsonl",
        )
    else:
        result = service.run_ai_eval(
            cases_path=args.cases_path or "evals/prompt_cases.jsonl",
        )

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
