import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from scripts.synapse_lib.ai_framework_selector import AiFrameworkSelector
from scripts.synapse_lib.fine_tuning_service import AdaptationAdvisor
from scripts.synapse_lib.knowledge_strategy import KnowledgeGraphRequirements, KnowledgeStrategyPlanner
from scripts.synapse_lib.rag_scalability import RagScalabilityPlanner, RagScaleRequirements
from scripts.synapse_lib import module_wiring
from scripts.synapse_lib import universes as universe_registry

AI_TEMPLATE_PREFIXES = ("templates/rag/", "templates/fine_tuning/", "templates/knowledge_graph/", "templates/mcp/", "templates/agents/")


class BusinessSolutionAnalyzer:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or Path(__file__).resolve().parents[2]
        self.catalog_path = self.root / "config" / "business_solution_catalog.json"
        if not self.catalog_path.exists():
            self.root = Path(__file__).resolve().parents[2]
            self.catalog_path = self.root / "config" / "business_solution_catalog.json"
        self.catalog = json.loads(self.catalog_path.read_text(encoding="utf-8-sig"))
        self.ml_foundations_path = self.root / "config" / "ml_foundations_policy.json"
        self.ml_foundations_policy = self._load_ml_foundations_policy()
        self.technology_selector = AiFrameworkSelector()
        self._custom: dict[str, Any] | None = None
        self.harness_policy = self._load_optional_json("config/harness_engineering_policy.json")
        self.runtime_manifest = self._load_optional_json("config/runtime_manifest.json")
        self.transformation_contract = self._load_optional_json("config/business_transformation.json")

    def analyze(
        self,
        *,
        project_goal: str | None,
        business_problem: str | None,
        requested_universe: str,
        solution_focus: str | None = None,
        success_metric_or_acceptance_criteria: str | None = None,
        available_data_or_knowledge_sources: str | None = None,
        risk_level: str | None = None,
        data_quality_report: str | None = None,
        modules: str | list[str] | None = None,
    ) -> dict[str, Any]:
        text = self._normalize(
            " ".join(
                [
                    project_goal or "",
                    business_problem or "",
                    solution_focus or "",
                    success_metric_or_acceptance_criteria or "",
                    available_data_or_knowledge_sources or "",
                    risk_level or "",
                ]
            )
        )
        self._last_text = text
        ml_match = self._best_match(text, self.catalog["ml_archetypes"])
        ai_match = self._ai_archetype_match(text)
        domain_match = self._best_match(text, self.catalog["domains"])
        # Modules (config/universes.json) pick a preset or a custom composition.
        composition = universe_registry.compose(modules, self.root) if modules else None
        self._custom = composition if composition and composition["universe"] == universe_registry.CUSTOM else None
        if composition:
            requested = composition["universe"]
        else:
            requested = self._normalize_universe(requested_universe or solution_focus or "hybrid")
            composition = universe_registry.compose(universe_registry.universe_modules(requested, self.root), self.root)
        recommended = self._recommend_universe(requested, ml_match, ai_match)
        if recommended != requested and self._covers(requested, recommended):
            recommended = requested
        # The universe the user chose is the one the factory generates, so every
        # artifact, test, eval and role below follows it. A different
        # recommendation is advisory and must be confirmed in the chat.
        effective = requested
        stack = self._solution_stack(effective, ml_match, ai_match)
        technology_selection = self.technology_selector.select(text, universe=self._as_preset(effective))
        technology_layer = technology_selection.get("technology_layer", {})
        if not self._has(effective, "ai"):
            technology_layer = self._strip_ai_templates(technology_layer)

        has_business_problem = bool((business_problem or "").strip())
        data_driven = self._data_driven_recommendation(data_quality_report, " ".join([project_goal or "", business_problem or ""]), effective)
        confirmation = (
            ""
            if recommended == effective
            else f"Analyzer suggests '{recommended}' but the project is built as '{effective}'; confirm the universe with the user in chat."
        )
        if data_driven.get("universe_confirmation"):
            confirmation = " ".join(item for item in (confirmation, data_driven["universe_confirmation"]) if item)
        return {
            "schema": "synapse-business-solution-analysis.v1",
            "status": "analyzed" if has_business_problem else "pending_business_problem",
            "requested_universe": requested,
            "recommended_universe": recommended,
            "effective_universe": effective,
            "modules": composition["modules"],
            "module_labels": composition["labels"],
            "universe_confirmation": confirmation,
            "data_driven_recommendation": data_driven,
            "operations": self._operations(),
            "data_architecture": self._data_architecture(),
            "dialog_context": {
                "project_goal": project_goal or "",
                "business_problem": business_problem or "",
                "success_metric_or_acceptance_criteria": success_metric_or_acceptance_criteria or "",
                "available_data_or_knowledge_sources": available_data_or_knowledge_sources or "",
                "risk_level": risk_level or "",
            },
            "domain": {
                "id": domain_match["item"].get("id", "general_enterprise"),
                "score": domain_match["score"],
            },
            "ml_archetype": self._public_match(ml_match),
            "ai_archetype": self._public_match(ai_match),
            "solution_stack": stack,
            "technology_layer": technology_layer,
            "ml_foundations": self._ml_foundations(effective, ml_match),
            "architecture_blueprint": technology_selection.get("architecture_blueprint", {}),
            "pipeline_blueprints": technology_selection.get("pipeline_blueprints", []),
            "solution_templates": self._templates_for_universe(effective, technology_selection.get("solution_templates", [])),
            "solution_scaffold_targets": technology_selection.get("solution_scaffold_targets", []),
            "rag_scalability": self._rag_scalability(effective, text),
            "knowledge_strategy": self._knowledge_strategy(effective, text),
            "rag_architecture": self._rag_architecture(effective, text),
            "chatbot_channels": self._chatbot_channels(effective, text),
            "ml_task": self._ml_task(effective, text, data_driven),
            "model_adaptation": self._model_adaptation(effective, text),
            "harness_engineering": self._harness_engineering(effective),
            "cicd": self._cicd(effective),
            "data_access": self._data_access(text),
            "qa": self._qa(effective, risk_level),
            "analytics": self._analytics(effective, text),
            "solution_agents": self._solution_agents(effective, stack),
            "business_transformation": self._business_transformation(text),
            "architecture_decision": self._architecture_decision(effective, stack),
            "data_strategy": self._data_strategy(effective, ml_match),
            "test_strategy": self._test_strategy(effective),
            "eval_strategy": self._eval_strategy(effective, ml_match, ai_match),
            "execution_strategy": self._execution_strategy(effective, text),
            "book_alignment": self._book_alignment(effective, ml_match, ai_match),
            "required_artifacts": self._required_artifacts(effective, ml_match, ai_match),
        }

    def to_markdown(self, analysis: dict[str, Any]) -> str:
        stack = ", ".join(analysis["solution_stack"])
        technologies = ", ".join(analysis.get("technology_layer", {}).get("recommended_technology_ids", []))
        ml_foundations = analysis.get("ml_foundations", {})
        foundation_gates = "\n".join(
            f"- {gate['id']}: {', '.join(gate['required_outputs'])}"
            for gate in ml_foundations.get("required_reasoning_gates", [])
        )
        algorithm_guidance = ml_foundations.get("algorithm_guidance", {})
        missing_candidates = ", ".join(algorithm_guidance.get("missing_candidates_to_consider", []))
        pipelines = "\n".join(
            f"- {pipeline['id']}: {', '.join(pipeline['stages'])}"
            for pipeline in analysis.get("pipeline_blueprints", [])
        )
        templates = "\n".join(f"- {item}" for item in analysis.get("solution_templates", []))
        required = "\n".join(f"- {item}" for item in analysis["required_artifacts"])
        tests = "\n".join(f"- {item}" for item in analysis["test_strategy"])
        evals = "\n".join(f"- {item}" for item in analysis["eval_strategy"])
        books = "\n".join(f"- {item}" for item in analysis["book_alignment"])
        scaffold = "\n".join(f"- {item}" for item in analysis.get("solution_scaffold_targets", [])) or "- none"
        rag_scale = analysis.get("rag_scalability", {})
        rag_plan = rag_scale.get("plan", {})
        adaptation = analysis.get("model_adaptation", {})
        knowledge = analysis.get("knowledge_strategy", {})
        knowledge_plan = knowledge.get("plan", {})
        harness = analysis.get("harness_engineering", {})
        return "\n".join(
            [
                "# Business Solution Analysis",
                "",
                f"- Requested universe: {analysis['requested_universe']}",
                f"- Recommended universe: {analysis['recommended_universe']}",
                f"- Effective universe (generated): {analysis.get('effective_universe', analysis['requested_universe'])}",
                f"- Universe confirmation: {analysis.get('universe_confirmation') or 'not needed'}",
                f"- Domain: {analysis['domain']['id']} (score {analysis['domain']['score']})",
                f"- ML archetype: {analysis['ml_archetype']['id']} (score {analysis['ml_archetype']['score']})",
                f"- AI archetype: {analysis['ai_archetype']['id']} (score {analysis['ai_archetype']['score']})",
                f"- Solution stack: {stack}",
                f"- Technology layer: {technologies}",
                "",
                "## Architecture Decision",
                "",
                analysis["architecture_decision"],
                "",
                "## Technology Layer",
                "",
                "### Pipelines",
                "",
                pipelines,
                "",
                "### Templates",
                "",
                templates,
                "",
                "### Scaffold Targets",
                "",
                scaffold,
                "",
                "## Scalable RAG and Vector DB",
                "",
                f"- Active: {rag_scale.get('active', False)}",
                f"- Policy: {rag_scale.get('policy_path', '')}",
                f"- Tier: {rag_plan.get('tier', 'n/a')} ({rag_plan.get('status', 'n/a')})",
                f"- Vector store candidates: {', '.join(rag_plan.get('vector_store_candidates', []))}",
                f"- Pending user decisions: {', '.join(rag_plan.get('pending_user_decisions', [])) or 'none'}",
                "",
                "## Knowledge Strategy (RAG vs Knowledge Graph)",
                "",
                f"- Active: {knowledge.get('active', False)}",
                f"- Policy: {knowledge.get('policy_path', '')}",
                f"- Strategy: {knowledge_plan.get('strategy', 'n/a')} ({knowledge_plan.get('status', 'n/a')})",
                f"- Graph store candidates: {', '.join(knowledge_plan.get('graph_store_candidates', [])) or 'none'}",
                f"- Pending user decisions: {', '.join(knowledge_plan.get('pending_user_decisions', [])) or 'none'}",
                f"- Reasons: {'; '.join(knowledge_plan.get('reasons', [])) or knowledge.get('reason', '')}",
                "",
                "## Model Adaptation (Fine-Tuning)",
                "",
                f"- Active: {adaptation.get('active', False)}",
                f"- Recommended stage: {adaptation.get('recommended_stage', 'n/a')}",
                f"- Fine-tuning blockers: {', '.join(adaptation.get('fine_tuning_blockers', [])) or 'none'}",
                f"- Release gate: {adaptation.get('release_gate_command', 'n/a')}",
                f"- Reason: {adaptation.get('reason', '')}",
                "",
                "## Solution Agents",
                "",
                f"- Active: {analysis.get('solution_agents', {}).get('active', False)}",
                f"- Architecture: {analysis.get('solution_agents', {}).get('architecture', 'n/a')}",
                f"- Blueprints: {analysis.get('solution_agents', {}).get('blueprints_path', '')}",
                "",
                "## Business Transformation",
                "",
                f"- Active: {analysis.get('business_transformation', {}).get('active', False)}",
                f"- Signals: {', '.join(analysis.get('business_transformation', {}).get('signals', [])) or 'none'}",
                f"- Workflow: {analysis.get('business_transformation', {}).get('workflow', '')}",
                "",
                "## Harness Engineering",
                "",
                f"- Policy: {harness.get('policy_path', '')}",
                f"- Components: {', '.join(harness.get('components', []))}",
                f"- Audit: {harness.get('audit_command', '')}",
                f"- Runtime guard: {harness.get('runtime_guard', 'n/a (no runtime agents)')}",
                f"- Agent eval: {harness.get('agent_eval_command', 'n/a')}",
                f"- MCP gateway: {harness.get('mcp_gateway', 'n/a')}",
                f"- LLM gateway: {harness.get('llm_gateway', 'n/a (no runtime LLM calls)')}",
                f"- Improvement loop: {harness.get('improvement_loop', '')}",
                "",
                "## Data Access (read-only)",
                "",
                f"- Mode: {analysis.get('data_access', {}).get('mode', 'n/a')}",
                f"- Engines mentioned: {', '.join(analysis.get('data_access', {}).get('engines_mentioned', [])) or 'none'}",
                f"- Pending user decisions: {', '.join(analysis.get('data_access', {}).get('pending_user_decisions', [])) or 'none'}",
                "",
                "## Data-driven recommendation",
                "",
                f"- Recommended universe: {analysis.get('data_driven_recommendation', {}).get('recommended_universe', 'n/a (no data profile)')}",
                f"- Status: {analysis.get('data_driven_recommendation', {}).get('status', 'n/a')}",
                "",
                "## ML task",
                "",
                f"- Task: {analysis.get('ml_task', {}).get('task', 'n/a (no ML capability)')}",
                f"- Init: {analysis.get('ml_task', {}).get('init_command', 'n/a')}",
                f"- Segments/anomalies feed analytics: {analysis.get('ml_task', {}).get('export_to_analytics', False)}",
                "",
                "## Analytics",
                "",
                f"- Active: {analysis.get('analytics', {}).get('active', False)}",
                f"- Archetype: {analysis.get('analytics', {}).get('archetype', 'n/a')}",
                f"- Pending user decisions: {', '.join(analysis.get('analytics', {}).get('pending_user_decisions', [])) or 'none'}",
                "",
                "## QA",
                "",
                f"- Risk: {analysis.get('qa', {}).get('risk_level', 'n/a')}",
                f"- UAT required for prod: {analysis.get('qa', {}).get('uat_required_for_prod', 'n/a')}",
                f"- Plan: {analysis.get('qa', {}).get('plan', 'n/a')}",
                "",
                "## CI/CD Local",
                "",
                f"- Stages: {', '.join(analysis.get('cicd', {}).get('stages', []))}",
                f"- Eval gates: {', '.join(analysis.get('cicd', {}).get('eval_gates', []))}",
                f"- Environments: {' -> '.join(analysis.get('cicd', {}).get('environments', []))}",
                f"- Prod approvers: {', '.join(analysis.get('cicd', {}).get('prod_approvers', []))}",
                f"- Drift monitoring: {analysis.get('cicd', {}).get('drift_active', False)}",
                "",
                "## ML Foundations",
                "",
                f"- Active: {ml_foundations.get('active', False)}",
                f"- Policy: {ml_foundations.get('policy_path', '')}",
                f"- Algorithm candidates to consider: {missing_candidates}",
                "",
                foundation_gates,
                "",
                "## Required Artifacts",
                "",
                required,
                "",
                "## Tests",
                "",
                tests,
                "",
                "## Evals",
                "",
                evals,
                "",
                "## Book Alignment",
                "",
                books,
                "",
            ]
        )

    def _best_match(self, text: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        best = {"item": {}, "score": 0, "matched_keywords": []}
        for item in items:
            matched = [keyword for keyword in item.get("keywords", []) if self._keyword_matches(text, keyword)]
            score = len(matched)
            if score > best["score"]:
                best = {"item": item, "score": score, "matched_keywords": matched}
        return best

    def _ai_archetype_match(self, text: str) -> dict[str, Any]:
        archetypes = self.catalog["ai_archetypes"]
        best = self._best_match(text, archetypes)
        matches = {item.get("id"): self._best_match(text, [item]) for item in archetypes}
        score = {archetype_id: match["score"] for archetype_id, match in matches.items()}
        composite = matches.get("chatbot_rag_agent")
        if not composite or best["item"].get("id") in {"chatbot_rag_agent", "voice_coding_agent"}:
            return best
        # A conversation that also executes actions, or a tie with the composite
        # archetype, is chatbot + RAG + agent rather than a plain chatbot or agent.
        conversational_action = score.get("chatbot", 0) > 0 and score.get("agent", 0) > 0
        tie = score.get("chatbot_rag_agent", 0) > 0 and score["chatbot_rag_agent"] >= best["score"]
        if conversational_action or tie:
            keywords = list(
                dict.fromkeys(
                    keyword
                    for archetype_id in ("chatbot_rag_agent", "chatbot", "agent", "rag")
                    for keyword in matches.get(archetype_id, {"matched_keywords": []})["matched_keywords"]
                )
            )
            return {"item": composite["item"], "score": len(keywords), "matched_keywords": keywords}
        return best

    def _public_match(self, match: dict[str, Any]) -> dict[str, Any]:
        item = match["item"]
        return {
            "id": item.get("id", "unknown"),
            "label": item.get("label", "Unknown"),
            "score": match["score"],
            "matched_keywords": match["matched_keywords"],
            "techniques": item.get("techniques", []),
            "metrics": item.get("metrics", []),
        }

    def _load_ml_foundations_policy(self) -> dict[str, Any]:
        if not self.ml_foundations_path.exists():
            return {}
        return json.loads(self.ml_foundations_path.read_text(encoding="utf-8-sig"))

    def _ml_foundations(self, universe: str, ml_match: dict[str, Any]) -> dict[str, Any]:
        active = self._has(universe, "ml") and bool(self.ml_foundations_policy)
        ml_id = ml_match["item"].get("id", "classification_scoring")
        guidance = self.ml_foundations_policy.get("algorithm_guidance", {}).get(ml_id, {})
        return {
            "active": active,
            "policy_path": "config/ml_foundations_policy.json" if active else "",
            "spec_path": "docs/specifications/ml_foundations.md" if active else "",
            "reason": (
                "Use foundational ML gates before model selection, training, evaluation, or release."
                if active
                else "Not required for non-ML universe."
            ),
            "required_reasoning_gates": self.ml_foundations_policy.get("required_reasoning_gates", []) if active else [],
            "algorithm_guidance": guidance if active else {},
            "required_artifacts": self.ml_foundations_policy.get("required_artifacts", []) if active else [],
        }

    def _recommend_universe(self, requested: str, ml_match: dict[str, Any], ai_match: dict[str, Any]) -> str:
        ml_score = ml_match["score"]
        ai_score = ai_match["score"]
        if requested == "hybrid":
            return "hybrid"
        if requested in universe_registry.universe_ids(self.root) and max(ml_score, ai_score) == 0:
            # Strong analysis/visualization signals with no ML/AI need point to the simplest solution.
            analytics = self._best_match(self._last_text, self.catalog.get("analytics_archetypes", []))
            return "analytics" if not self._has(requested, "analytics") and analytics["score"] >= 2 else requested
        if ml_score > 0 and ai_score > 0:
            return "hybrid"
        if ml_score > ai_score:
            return "ml"
        if ai_score > ml_score:
            return "chatbolt" if ai_match["item"].get("id") in {"chatbot", "chatbot_rag_agent"} else "ia"
        return requested

    def _solution_stack(self, universe: str, ml_match: dict[str, Any], ai_match: dict[str, Any]) -> list[str]:
        stack = ["data_treatment", "tests", "evals", "governance"]
        if self._has(universe, "data_engineering"):
            stack.extend(["data_quality", "data_layers", "medallion_star_schema", "incremental_loads"])
        if self._has(universe, "analytics"):
            stack.extend(["data_quality", "data_layers", "kpis", "dashboards", "powerbi_kit"])
        if self._has(universe, "ml"):
            stack.extend(["mlops", *ml_match["item"].get("techniques", [])])
        if self._has(universe, "ai"):
            ai_id = ai_match["item"].get("id")
            if self._has(universe, "chatbot") or ai_id in {"chatbot", "chatbot_rag_agent"}:
                stack.append("chatbot")
            if self._has(universe, "agents") or ai_id in {"rag", "chatbot_rag_agent"}:
                stack.append("rag")
            if self._has(universe, "agents") or ai_id in {"agent", "chatbot_rag_agent"}:
                stack.append("agents")
            stack.extend(["guardrails", "token_cost_control", "local_llm_routing"])
        return list(dict.fromkeys(stack))

    def _architecture_decision(self, universe: str, stack: list[str]) -> str:
        if universe in {"complete", universe_registry.CUSTOM}:
            labels = self._custom["labels"] if self._custom else [item["label"] for item in universe_registry.modules(self.root)]
            return "Create a composed project along the journey (" + " -> ".join(labels) + "): every module shares read-only data access, data quality, data contracts, tests, evals, governance and cost policy."
        if universe == "data_engineering":
            return "Create a data engineering project: read-only sources, data quality, Medallion + Star Schema (Snowflake, SCD 2, Data Marts, Data Vault 2.0 on demand), local lakehouse and incremental loads validated by 12 gates."
        if self._has(universe, "analytics"):
            return "Create an analysis and visualization project: read-only data access, data quality, curated layers, KPIs reconciled against SQL and dashboards (local HTML and Power BI kit) that follow data visualization rules."
        if universe == "ml":
            return "Create an MLOps project focused on structured data, baseline modeling, experiment tracking, model card, monitoring, and deterministic release tests."
        if self._has(universe, "chatbot"):
            return "Create a conversational AI project with chatbot UX, RAG grounding when knowledge is needed, guardrails, handoff policy, and conversation evals."
        if universe == "ia":
            return "Create an AI project with RAG and/or governed agents, tool boundaries, MCP-ready integration, cost controls, and prompt/RAG/tool evals."
        return "Create a hybrid project combining MLOps with RAG/agents so predictive intelligence and task execution share data contracts, tests, evals, and governance."

    def _data_strategy(self, universe: str, ml_match: dict[str, Any]) -> dict[str, Any]:
        return {
            "data_contract_required": True,
            "baseline_required": self._has(universe, "ml"),
            "monitoring_required": True,
            "primary_metrics": ml_match["item"].get("metrics", []) if self._has(universe, "ml") else ["groundedness", "task_success_rate", "cost_per_task"],
        }

    def _test_strategy(self, universe: str) -> list[str]:
        tests = [
            "tests/test_project_contract.py",
            "tests/test_evals_contract.py",
            "tests/test_data_contract.py",
            "tests/test_harness_contract.py",
        ]
        if self._has(universe, "ml"):
            tests.append("tests/test_ml_contract.py")
        if self._has(universe, "ai"):
            tests.append("tests/test_ai_contract.py")
        if self._has(universe, "chatbot"):
            tests.append("tests/test_chatbot_contract.py")
        if self._has(universe, "analytics"):
            tests.append("tests/test_analytics_contract.py")
        return tests

    def _eval_strategy(self, universe: str, ml_match: dict[str, Any], ai_match: dict[str, Any]) -> list[str]:
        evals = ["evals/project_cases.jsonl", "evals/quality_gates.yaml"]
        if self._has(universe, "analytics"):
            evals.append("evals/analytics_cases.jsonl using KPI reconciliation, chart consistency and design rules")
        if self._has(universe, "ml"):
            evals.append(f"evals/ml_cases.jsonl using {', '.join(ml_match['item'].get('metrics', []))}")
        if self._has(universe, "ai"):
            evals.extend(
                [
                    "evals/prompt_cases.jsonl",
                    "evals/rag_cases.jsonl",
                    "evals/retrieval_cases.jsonl using recall_at_k, mrr, ndcg_at_k",
                    "evals/tool_workflow_cases.jsonl using pass^k over repeated trials",
                ]
            )
        if self._has(universe, "chatbot"):
            evals.append("evals/chatbot_cases.jsonl")
        return evals

    def _execution_strategy(self, universe: str, text: str = "") -> dict[str, Any]:
        roles = self._load_optional_json("config/roles.json")
        involved = list(roles.get("by_universe", {}).get(universe, []))
        if self._business_transformation(text)["active"]:
            involved.extend(roles.get("business_transformation_roles", []))
        return {
            "default": "single_assistant_first",
            "rule": roles.get("execution_rule", ""),
            "roles_file": "config/roles.json",
            "roles": list(dict.fromkeys(involved)),
        }

    def _business_transformation(self, text: str) -> dict[str, Any]:
        signals = [
            signal
            for signal in self.transformation_contract.get("activation_signals", [])
            if self._keyword_matches(text, signal)
        ]
        return {
            "active": bool(signals),
            "signals": signals,
            "contract": "config/business_transformation.json",
            "workflow": "config/workflows/synapse/business-transformation.json",
            "brief_template": "templates/business/transformation_brief.json",
            "run_command": "python scripts/run_business_transformation.py --brief <brief.json>",
            "rule": "Collect owner, process map, KPI baselines/targets, opportunity scores and risk factors from the user; execution stays simulated until MCP tools are authorized.",
        }

    def _strip_ai_templates(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {key: self._strip_ai_templates(item) for key, item in value.items()}
        if isinstance(value, list):
            return [
                self._strip_ai_templates(item)
                for item in value
                if not (isinstance(item, str) and item.startswith(AI_TEMPLATE_PREFIXES))
            ]
        return value

    def _templates_for_universe(self, universe: str, templates: list[str]) -> list[str]:
        # RAG, knowledge graph and fine-tuning templates are removed from ML projects by the factory.
        if self._has(universe, "ai"):
            return templates
        return [item for item in templates if not item.startswith(AI_TEMPLATE_PREFIXES)]

    def _solution_agents(self, universe: str, stack: list[str]) -> dict[str, Any]:
        if not self._has(universe, "ai"):
            return {"active": False, "reason": "ML universe ships models, not runtime agents."}
        multiagent = "rag" in stack and "agents" in stack
        return {
            "active": True,
            "architecture": "orchestrator_with_specialists" if multiagent else "single_agent",
            "reason": (
                "RAG plus tool execution: orchestrator delegates to a knowledge retriever and an approval-gated action executor."
                if multiagent
                else "Single agent first; escalate only when another domain, RAG or MCP is required."
            ),
            "blueprints_path": "config/solution_agents.json",
            "contract": "config/agent_blueprint_contract.json",
            "workflow": "config/workflows/synapse/agent-build.json",
            "scaffold_command": "python scripts/scaffold_solution_agents.py --project-root .",
        }

    def _rag_scalability(self, universe: str, text: str) -> dict[str, Any]:
        if not self._has(universe, "ai"):
            return {"active": False, "reason": "No retrieval layer in the ML universe."}
        # Only explicit mentions are used; everything else stays a pending user decision.
        requirements = RagScaleRequirements(
            existing_database=self._first_signal(
                text,
                {"postgresql": "postgres", "postgres": "postgres", "opensearch": "opensearch", "elasticsearch": "elasticsearch"},
            ),
            multi_tenant=True
            if self._first_signal(text, {"multi-tenant": 1, "multi tenant": 1, "multitenant": 1, "multiempresa": 1})
            else None,
            hosting=self._first_signal(
                text,
                {"self-hosted": "self_hosted", "on-premise": "self_hosted", "on premise": "self_hosted", "gerenciado": "managed"},
            ),
            data_sensitivity=self._first_signal(
                text,
                {
                    "restrito": "restricted",
                    "restritos": "restricted",
                    "restricted": "restricted",
                    "confidencial": "confidential",
                    "confidenciais": "confidential",
                    "confidential": "confidential",
                    "dados sensiveis": "confidential",
                    "lgpd": "confidential",
                },
            ),
        )
        return {
            "active": True,
            "policy_path": "config/rag_scalability_policy.json",
            "spec_path": "docs/specifications/scalable_rag_vector_db.md",
            "plan": RagScalabilityPlanner(root=self.root).plan(requirements),
            "rule": "Ask the user every pending decision before choosing the production vector store.",
        }

    def _knowledge_strategy(self, universe: str, text: str) -> dict[str, Any]:
        if not self._has(universe, "ai"):
            return {"active": False, "reason": "No retrieval or knowledge graph layer in the ML universe."}
        # RAG stays the default; a graph is planned only on explicit relationship/entity signals.
        requirements = KnowledgeGraphRequirements(
            existing_database=self._first_signal(text, {"postgresql": "postgres", "postgres": "postgres"}),
            hosting=self._first_signal(
                text,
                {"self-hosted": "self_hosted", "on-premise": "self_hosted", "on premise": "self_hosted", "gerenciado": "managed"},
            ),
            data_sensitivity=self._first_signal(
                text,
                {"restrito": "restricted", "restricted": "restricted", "confidencial": "confidential", "lgpd": "confidential"},
            ),
        )
        return {
            "active": True,
            "policy_path": "config/knowledge_graph_policy.json",
            "spec_path": "docs/specifications/knowledge_graph_graphrag.md",
            "plan": KnowledgeStrategyPlanner(root=self.root).plan(text, requirements),
            "eval_command": "python scripts/run_evals.py graph",
            "rule": "Confirm the strategy in chat; when a graph is planned, ask every pending decision before choosing the graph store.",
        }

    def _rag_architecture(self, universe: str, text: str) -> dict[str, Any]:
        if not self._has(universe, "ai"):
            return {"active": False, "reason": "No retrieval layer in this universe."}
        policy_path = self.root / "config" / "rag_policy.json"
        if not policy_path.exists():
            return {"active": False, "reason": "config/rag_policy.json not found."}
        catalog = json.loads(policy_path.read_text(encoding="utf-8-sig"))["architectures"]
        cues = {
            "agentic": ["varias fontes", "multiplas fontes", "cruzar", "comparar", "multi-etapa", "varios passos", "multiple sources"],
            "hyde": ["sinonimo", "jargao", "linguagem do cliente", "vocabulario", "synonym"],
            "self_rag": ["juridic", "regulatori", "compliance", "saude", "contrato", "auditoria", "legal"],
            "multimodal": ["imagem", "imagens", "foto", "audio", "video", "escaneado", "digitalizado", "scanned"],
        }
        candidates = [
            {"architecture": name, "label": catalog[name]["label"], "signals": found,
             "status": "deferred" if catalog[name]["status"] == "deferred" else "confirm after the evaluation"}
            for name, words in cues.items()
            if (found := [word for word in words if word in text])
        ]
        return {
            "active": True,
            "policy_path": "config/rag_policy.json#architectures",
            "start": ["hybrid", "reranking (auto: only below the confidence threshold)"],
            "ladder": catalog["ladder"],
            "candidates_from_brief": candidates,
            "rule": "Start with hybrid retrieval; each next architecture is recommended by synapse_rag.py evaluate and switched on in rag/rag_spec.json only after the person confirms; GraphRAG follows knowledge_strategy; multimodal reads images, scanned PDFs and audio on this computer (requirements-multimodal.txt), video is out.",
        }

    def _chatbot_channels(self, universe: str, text: str) -> dict[str, Any]:
        """Channel and hand-off options for this company: suggested from the brief, chosen by the user."""
        if not self._has(universe, "chatbot"):
            return {"active": False, "reason": "No chatbot in this universe."}
        channels = self._load_optional_json("config/chatbot_policy.json").get("channels", {})
        if "options" not in channels:
            return {"active": False, "reason": "config/chatbot_policy.json#channels.options not found."}
        words = set(re.findall(r"[\w-]+", text))
        options = []
        for name, option in channels["options"].items():
            signals = [hint for hint in option["hints"] if (hint in text if " " in hint else any(w == hint or w == hint + "s" for w in words))]
            options.append({"channel": name, "label": option["label"], "fits": option["fits"], "signals": signals})
        options.sort(key=lambda o: -len(o["signals"]))
        numbers = self._has(universe, "analytics")
        return {
            "active": True,
            "approved_numbers": {"available": numbers, "enabled": False,
                                 "rule": "the chatbot can answer with the numbers approved in the dashboard, follow up on the last one and compare two months, only for the internal people the user names (chatbot_policy.json#numbers)"
                                 if numbers else "needs the analytics module"},
            "policy_path": "config/chatbot_policy.json#channels",
            "suggested": [o["channel"] for o in options if o["signals"]],
            "options": options,
            "handoff_options": channels["handoff_options"],
            "until_decided": f"{channels['current']} test chat and local hand-off queue",
            "pending_user_decisions": ["choose_chatbot_channel", "choose_handoff_destination", *(["choose_who_may_ask_for_numbers"] if numbers else [])],
            "rule": channels["rule"],
        }

    def _ml_task(self, universe: str, text: str, data_driven: dict[str, Any]) -> dict[str, Any]:
        """Supervised, clustering, anomaly, association or forecasting: from the brief cues and, when present, the data profile.

        The ML crew reads this to frame the problem without --label/--task; the user confirms in chat.
        """
        if not self._has(universe, "ml"):
            return {"active": False, "reason": "No ML capability in this universe."}
        recommendation = self._load_optional_json("config/solution_recommendation_policy.json")
        ml_policy = self._load_optional_json("config/ml_policy.json")
        if not recommendation or not ml_policy or "unsupervised" not in ml_policy:
            return {"active": False, "reason": "config/ml_policy.json#unsupervised not found."}
        from scripts.synapse_lib.recommendation.advisor import forecasting_wanted, unsupervised_tasks  # noqa: PLC0415

        tasks = unsupervised_tasks(text, recommendation)
        evidence = (data_driven.get("ladder") or [{}])
        ml_rung = next((rung for rung in evidence if rung.get("universe") == "ml"), {}).get("evidence", {})
        labels = [item.get("column") for item in ml_rung.get("label_candidates", []) if item.get("column")]
        supervised_cues = [w for w in recommendation["problem_hints"]["ml"] if w in text and not any(w in hints for hints in recommendation["unsupervised_hints"].values())]
        if forecasting_wanted(text, recommendation) and "forecasting" in ml_policy:
            tasks.append("forecasting")
        if tasks:
            task = tasks[0]
        elif supervised_cues or labels:
            task = "supervised"
        else:
            task = "to_confirm"
        unsupervised = ml_policy["unsupervised"]
        commands = {
            "supervised": "python scripts/synapse_ml.py init --dataset <curado> --label <coluna alvo>",
            "clustering": "python scripts/synapse_ml.py init --dataset <curado> --task clustering",
            "anomaly": "python scripts/synapse_ml.py init --dataset <curado> --task anomaly [--label <incidentes>]",
            "forecasting": "python scripts/synapse_ml.py init --dataset <vendas por periodo> --task forecasting",
            "association": "python scripts/synapse_ml.py init --dataset <curado> --task association [--transaction <coluna> --item <coluna>]",
        }
        decisions = ["confirm_ml_task", "confirm_curated_dataset"]
        if task in ("supervised", "to_confirm"):
            decisions.append("confirm_target_column")
        if task == "anomaly":
            decisions += ["confirm_contamination", "confirm_incident_column_if_any"]
        if task == "forecasting":
            decisions += ["confirm_forecast_horizon", "confirm_acceptable_error"]
        if task == "clustering":
            decisions.append("name_segments_after_train")
        if task == "association":
            decisions += ["confirm_transaction_and_item_columns", "confirm_sensitive_items_excluded", "choose_useful_rules_after_train"]
        return {
            "active": True,
            "task": task,
            "tasks_from_brief": tasks,
            "supervised_signals": supervised_cues,
            "label_candidates_from_data": labels[:5],
            "init_command": commands.get(task, commands["supervised"] + "  |  " + commands["clustering"]),
            "gates": f"config/ml_policy.json#unsupervised.{task}.gates" if task in unsupervised["tasks"] else "config/ml_policy.json#gates",
            "export_to_analytics": (task in unsupervised["tasks"] or task == "forecasting") and self._has(universe, "analytics"),
            "deferred": unsupervised.get("deferred", {}),
            "pending_user_decisions": decisions,
            "rule": "The ML crew frames the problem with this task when no --label/--task is given; the user confirms the task, the dataset and (supervised) the target in chat.",
        }

    def _model_adaptation(self, universe: str, text: str) -> dict[str, Any]:
        if not self._has(universe, "ai"):
            return {
                "active": False,
                "recommended_stage": "not_applicable",
                "reason": "Classical ML training is governed by config/ml_foundations_policy.json." if self._has(universe, "ml") else "No model training or adaptation in this universe.",
            }
        advice = AdaptationAdvisor().recommend(text, self._as_preset(universe))
        advice["policy_path"] = "config/fine_tuning_policy.json"
        advice["spec_path"] = "docs/specifications/fine_tuning.md"
        advice["release_gate_command"] = "python scripts/fine_tuning_release.py --candidate <release_candidate.json>"
        return advice

    def _harness_engineering(self, universe: str) -> dict[str, Any]:
        components = [
            component["id"]
            for component in self._policy("config/harness_engineering_policy.json", self.harness_policy).get("components", [])
            if universe in component.get("applies_to", [])
        ]
        eval_harness = self.harness_policy.get("eval_harness", {})
        runtime = {}
        if self._has(universe, "ai"):
            runtime = {
                "runtime_guard": "scripts/synapse_lib/agent_harness.py",
                "tool_registry": "config/tool_registry.json",
                "agent_eval_command": "python scripts/run_evals.py agent",
                "mcp_gateway": "templates/mcp/server.py",
                "llm_gateway": "scripts/synapse_lib/llm_gateway.py",
                "output_guardrails": "scripts/synapse_lib/guardrails_runtime.py",
            }
        return {
            "active": bool(self.harness_policy),
            "policy_path": "config/harness_engineering_policy.json",
            "spec_path": "docs/specifications/harness_engineering.md",
            "components": components,
            "trials_per_agent_case": eval_harness.get("trials_per_agent_case", 3),
            "reliability_gate_pass_hat_k_min": eval_harness.get("reliability_gate_pass_hat_k_min", 0.8),
            "audit_command": "python scripts/audit_harness.py",
            "improvement_loop": "scripts/synapse_lib/improvement_loop.py",
            **runtime,
        }

    def _data_architecture(self) -> dict[str, Any]:
        policy = self._load_optional_json("config/data_engineering_policy.json")
        if not policy:
            return {"active": False, "reason": "config/data_engineering_policy.json not found"}
        return {
            "active": True,
            "phase": policy["phase"],
            "policy_path": "config/data_engineering_policy.json",
            "spec_path": policy["spec_path"],
            "flow": "data QA -> advise -> design (draft) -> build dev -> suggest/refine (snowflake, SCD 2, marts, vault) -> confirm in chat -> plan -> build dev + 12 gates -> promote staging (approval) -> prod (named approver)",
            "patterns_now": sorted(name for name, spec in policy["patterns"].items() if spec["phase"] <= policy["phase"]),
            "build_engines": policy["build_engines"],
            "commands": ["python scripts/synapse_de.py advise --source <id>", "python scripts/synapse_de.py design --project <p> --source <id> --target <t>"],
            "pending_user_decisions": ["confirm_pattern", "confirm_platform", "target_database_and_writer_login", "confirm_grain_and_dimensions", "confirm_pruning",
                                       "confirm_hierarchies_and_scd2", "confirm_marts", "confirm_vault", "lake_folder_and_retention", "incremental_load_per_table", "load_window"],
            "before_building": "python scripts/synapse_de.py doctor --target <id> (install references of the target; lake: pip install -r requirements-lake.txt)",
            "rule": policy["rule"],
        }

    def _operations(self) -> dict[str, Any]:
        policy = self._load_optional_json("config/operations_policy.json")
        if not policy:
            return {"active": False, "reason": "config/operations_policy.json not found"}
        return {
            "active": True,
            "policy_path": "config/operations_policy.json",
            "spec_path": "docs/specifications/operations.md",
            "triggers": sorted(policy["triggers"]),
            "commands": ["python scripts/synapse_ops.py init", "python scripts/synapse_ops.py run", "python scripts/synapse_ops.py schedule"],
            "pending_user_decisions": ["monitored_sources", "schedule_frequency", "drift_pairs", "alert_owner"],
            "rule": policy["rule"],
        }

    def _data_driven_recommendation(self, report_path: str | None, problem: str, universe: str) -> dict[str, Any]:
        policy = self._load_optional_json("config/solution_recommendation_policy.json")
        if not policy:
            return {"active": False, "reason": "config/solution_recommendation_policy.json not found"}
        if not report_path:
            return {
                "active": False,
                "reason": "no data profile yet; after read-only access, run data QA and recommend",
                "commands": ["python scripts/synapse_data.py quality --source <id>", "python scripts/synapse_data.py recommend --source <id> --problem \"...\""],
                "policy_path": "config/solution_recommendation_policy.json",
            }
        from scripts.synapse_lib.recommendation import recommend, report_signals  # noqa: PLC0415

        path = (self.root / report_path).resolve()
        report = json.loads(path.read_text(encoding="utf-8"))
        result = recommend(report_signals(report, policy), policy, problem.strip() or None, self._as_preset(universe))
        result["active"] = True
        result["data_quality_report"] = report_path
        result["policy_path"] = "config/solution_recommendation_policy.json"
        return result

    def _analytics(self, universe: str, text: str) -> dict[str, Any]:
        policy = self._load_optional_json("config/analytics_policy.json")
        match = self._best_match(text, self.catalog.get("analytics_archetypes", []))
        active = self._has(universe, "analytics")
        if not policy or (not active and match["score"] == 0):
            return {"active": False, "reason": "no analysis/visualization capability or signals"}
        return {
            "active": active,
            "optional_in_this_universe": not active,
            "archetype": match["item"].get("id", "kpi_dashboard"),
            "matched_keywords": match["matched_keywords"],
            "policy_path": "config/analytics_policy.json",
            "spec_path": "docs/specifications/analytics.md",
            "outputs": ["artifacts/analytics/dashboard.html", "artifacts/analytics/powerbi/"],
            "pending_user_decisions": ["kpi_definitions_and_owner", "kpi_targets", "audience_and_refresh_frequency", "dashboard_or_powerbi_or_both"],
            "commands": [
                "python scripts/synapse_analytics.py init",
                "python scripts/synapse_analytics.py kpis",
                "python scripts/synapse_analytics.py dashboard",
                "python scripts/synapse_analytics.py powerbi",
            ],
            "rule": "KPIs read only curated data and are reconciled with SQL; confirm KPI definitions and targets with the business owner.",
        }

    def _qa(self, universe: str, risk_level: str | None) -> dict[str, Any]:
        policy = self._load_optional_json("config/qa_policy.json")
        if not policy:
            return {"active": False, "reason": "config/qa_policy.json not found"}
        from scripts.synapse_lib.qa.plan import normalize_risk, uat_required  # noqa: PLC0415

        risk = normalize_risk(risk_level, policy)
        return {
            "active": True,
            "policy_path": "config/qa_policy.json",
            "spec_path": "docs/specifications/qa.md",
            "risk_level": risk,
            "uat_required_for_prod": uat_required(risk, policy),
            "plan": "qa/qa_plan.md",
            "commands": {
                "plan": "python scripts/synapse_qa.py plan",
                "approve": "python scripts/synapse_qa.py plan --approve --approver <nome>",
                "trace": "python scripts/synapse_qa.py trace",
                "uat": "python scripts/synapse_qa.py uat --version <v> --approver <nome> --decision accepted",
                "report": "python scripts/synapse_qa.py report",
            },
            "rule": "Confirm the drafted acceptance criteria with the user in chat; prod needs no open critical defects and UAT when the risk requires it.",
        }

    def _data_access(self, text: str) -> dict[str, Any]:
        policy = self._load_optional_json("config/data_sources_policy.json")
        if not policy:
            return {"active": False, "reason": "config/data_sources_policy.json not found"}
        signals = {"sql server": "sqlserver", "sqlserver": "sqlserver", "postgresql": "postgresql", "postgres": "postgresql", "oracle": "oracle", "mysql": "mysql", "firebird": "firebird", "interbase": "firebird"}
        engines = sorted({engine for keyword, engine in signals.items() if self._keyword_matches(text, keyword)})
        return {
            "active": True,
            "mode": policy["access_mode"],
            "policy_path": "config/data_sources_policy.json",
            "spec_path": "docs/specifications/data_access.md",
            "sources_file": policy["sources_file"],
            "engines_mentioned": engines,
            "supported_engines": sorted(name for name in policy["engines"] if name != "sqlite"),
            "pending_user_decisions": [
                "data_sources_and_engines",
                "allowed_tables",
                "credential_environment_variable_names",
                "read_replica_or_warehouse_available",
            ],
            "quality_policy_path": "config/data_quality_policy.json",
            "discovery_command": "python scripts/synapse_data.py discover --source <id>",
            "quality_command": "python scripts/synapse_data.py quality --source <id>",
            "layers_policy_path": "config/data_layers_policy.json",
            "layer_commands": [
                "python scripts/synapse_data.py extract --source <id> --table <tabela> --dataset <nome>",
                "python scripts/synapse_data.py clean --dataset <nome>",
                "python scripts/synapse_data.py curate --dataset <nome>",
            ],
            "rule": "Read-only only: ask the user for sources, allowlisted tables and credential variable names; never store credentials. Diagnose data quality before choosing the solution.",
        }

    def _cicd(self, universe: str) -> dict[str, Any]:
        policy = self._load_optional_json("config/cicd_policy.json")
        if not policy:
            return {"active": False, "reason": "config/cicd_policy.json not found"}
        return {
            "active": True,
            "policy_path": "config/cicd_policy.json",
            "spec_path": "docs/specifications/cicd_local.md",
            "stages": [stage["id"] for stage in policy["stages"]],
            "eval_gates": policy["evals_by_universe"].get(universe, []),
            "environments": policy["environments"],
            "prod_approvers": policy["approvers"]["prod"],
            "drift_active": universe in policy["drift"]["applies_to_universes"],
            "drift_psi_threshold": policy["drift"]["psi_threshold"],
            "commands": {
                "pipeline": "python scripts/synapse_ci.py pipeline",
                "prod": "python scripts/synapse_ci.py promote --env prod --approver <aprovador>",
                "rollback": "python scripts/synapse_ci.py rollback --env <env> --reason <texto> --actor <nome>",
                "drift": policy["drift"]["command"],
            },
        }

    def _first_signal(self, text: str, mapping: dict[str, Any]) -> Any:
        for keyword, value in mapping.items():
            if self._keyword_matches(text, keyword):
                return value
        return None

    def _load_optional_json(self, relative_path: str) -> dict[str, Any]:
        path = self.root / relative_path
        if not path.exists():
            return {}
        return self._policy(relative_path, json.loads(path.read_text(encoding="utf-8-sig")))

    def _policy(self, relative_path: str, data: dict[str, Any]) -> dict[str, Any]:
        """A custom composition sees every universe-keyed policy with ``custom`` wired in memory."""
        if not self._custom or not data:
            return data
        return module_wiring.wired(relative_path, data, universe_registry.CUSTOM, self._custom)

    def _capabilities(self, universe: str) -> dict[str, Any]:
        if universe == universe_registry.CUSTOM and self._custom:
            return dict(self._custom["capabilities"])
        try:
            return dict(universe_registry.get(universe, self.root)["capabilities"])
        except KeyError:
            return {}

    def _has(self, universe: str, capability: str) -> bool:
        return bool(self._capabilities(universe).get(capability))

    def _covers(self, universe: str, other: str) -> bool:
        wanted = {key for key, value in self._capabilities(other).items() if value}
        return bool(wanted) and wanted <= {key for key, value in self._capabilities(universe).items() if value}

    def _as_preset(self, universe: str) -> str:
        """Closest original preset, for catalogs keyed by the original universes."""
        if universe in module_wiring.ORIGINAL:
            return universe
        if self._has(universe, "ml") and self._has(universe, "ai"):
            return "hybrid"
        if self._has(universe, "agents"):
            return "ia"
        if self._has(universe, "chatbot"):
            return "chatbolt"
        if self._has(universe, "ml"):
            return "ml"
        return "analytics" if self._has(universe, "analytics") else universe

    def _required_artifacts(self, universe: str, ml_match: dict[str, Any], ai_match: dict[str, Any]) -> list[str]:
        artifacts = ["docs/briefings/business_solution_analysis.md", "config/business_solution_analysis.json"]
        if self._has(universe, "ai"):
            artifacts.append("config/ai_framework_selection.json")
        if self._has(universe, "ml"):
            artifacts.extend(["config/ml_foundations_policy.json", "docs/specifications/ml_foundations.md"])
            artifacts.extend(ml_match["item"].get("required_artifacts", []))
        if self._has(universe, "ai"):
            # Chatbot artifacts are generated only for the Chatbolt universe.
            artifacts.extend(
                artifact
                for artifact in ai_match["item"].get("required_artifacts", [])
                if self._has(universe, "chatbot") or "chatbot" not in artifact
            )
            artifacts.append("config/solution_agents.json")
            artifacts.extend(
                [
                    "config/rag_scalability_policy.json",
                    "docs/specifications/scalable_rag_vector_db.md",
                    "evals/retrieval_cases.jsonl",
                    "config/knowledge_graph_policy.json",
                    "docs/specifications/knowledge_graph_graphrag.md",
                    "evals/graph_cases.jsonl",
                    "config/fine_tuning_policy.json",
                    "docs/specifications/fine_tuning.md",
                    "evals/tool_workflow_cases.jsonl",
                ]
            )
        artifacts.extend(["config/harness_engineering_policy.json", "docs/specifications/harness_engineering.md"])
        artifacts.extend(self._test_strategy(universe))
        return list(dict.fromkeys(artifacts))

    def _book_alignment(self, universe: str, ml_match: dict[str, Any], ai_match: dict[str, Any]) -> list[str]:
        alignment = [
            "AI Engineering: define quality, cost, latency, safety, and evaluation gates before scaling models or agents.",
            "Designing ML Systems/MLOps: use data contracts, baselines, experiment tracking, monitoring, and drift checks.",
            "LLM engineering: version prompts and context, keep provider boundaries explicit, and monitor production outcomes.",
            "Agent architecture: use bounded tools, persistent context, human approval, tests, and rollback for coding actions.",
            "Harness engineering (Building LLMs for Production, Building Applications with AI Agents, Cybernetics): budgets, stop conditions, repeated-trial evals and feedback loops around every agent.",
        ]
        if self._has(universe, "ai"):
            alignment.extend(
                [
                    "Scalable RAG (LLM Engineer's Handbook, AI Engineering, Introduction to Algorithms): sized vector indexes, hybrid retrieval with rank fusion, versioned reindexing and retrieval gates.",
                    "Knowledge strategy (Artificial Intelligence, Introduction to Algorithms): vector RAG by default, knowledge graph or GraphRAG only for relationship and multi-hop questions, with bounded graph traversal, provenance and graph evals.",
                    "Model adaptation (AI Engineering, LLM Engineer's Handbook, Build a Large Language Model (From Scratch)): prompt first, then RAG, then parameter-efficient fine-tuning only with a measured baseline and curated data.",
                ]
            )
        if ml_match["item"].get("id") == "speech_recognition":
            alignment.extend(
                [
                    "Speech and Language Processing: evaluate ASR with word error/accuracy, domain vocabulary, and representative speech cases.",
                    "Designing Voice User Interfaces: separate wake, listening, recognition, handling, confirmation, and recovery states.",
                    "Effective Conversational AI: measure intent success and continuously improve from observed failures instead of relying on generic fallback copy.",
                ]
            )
        if ai_match["item"].get("id") == "voice_coding_agent":
            alignment.extend(
                [
                    "Agentic Coding: engineer repository context, tool permissions, reusable workflows, validation hooks, and controlled execution.",
                    "Prompt Engineering for LLMs: compile spoken intent into an explicit objective, constraints, evidence, tools, and response contract.",
                ]
            )
        return alignment

    def _normalize_universe(self, value: str) -> str:
        # Ids and aliases come from config/universes.json; unknown text falls back to the default universe.
        return universe_registry.resolve(value, self.root) or universe_registry.default_universe(self.root)

    def _keyword_matches(self, text: str, keyword: str) -> bool:
        normalized = self._normalize(keyword)
        if not normalized:
            return False
        return bool(re.search(rf"(^|\W){re.escape(normalized)}(\W|$)", text))

    def _normalize(self, value: str) -> str:
        without_accents = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
        return re.sub(r"\s+", " ", without_accents.lower()).strip()
