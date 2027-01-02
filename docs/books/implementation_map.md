# Book-Inspired Implementation Map

This project does not copy book content. It translates broad engineering
lessons into executable project contracts.

<!-- book-registry:start -->
## Registro De Livros

Gerado de `config/book_registry.json` por `scripts/sync_book_registry.py`; edite o registro, nao esta tabela.

| Livro | Autores | Dominios | Universos | Aplicado em |
|-------|---------|----------|-----------|-------------|
| *AI Engineering* | Chip Huyen | ia, evaluation | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `evals/quality_gates.yaml`, `playbooks/ai_engineering.md`, `config/fine_tuning_policy.json`, `config/rag_scalability_policy.json`, `scripts/synapse_lib/knowledge_base/service.py`, `scripts/synapse_lib/agent_readiness.py` |
| *Designing Machine Learning Systems* | Chip Huyen | ml | ml, hybrid, complete | `ml_systems/data_contract.yaml`, `ml_systems/monitoring_plan.yaml`, `scripts/synapse_lib/drift.py`, `scripts/synapse_lib/qa/ml_qa.py`, `scripts/synapse_lib/data_layers/store.py`, `ml_systems/model_card_template.md`, `playbooks/ml_systems.md` |
| *Foundations of Machine Learning - Lecture Notes* | user-provided local PDF | ml, statistics | ml, hybrid, complete | `config/ml_foundations_policy.json`, `docs/specifications/ml_foundations.md` |
| *Mathematics for Machine Learning* | Marc Peter Deisenroth, A. Aldo Faisal and Cheng Soon Ong | ml, statistics | ml, ia, chatbolt, hybrid, complete | `playbooks/math_for_ml.md`, `notebooks/foundations/foundations_lab.ipynb`, `scripts/treat_dataset.py`, `config/data_treatment_policy.json` |
| *Prompt Engineering for LLMs* | John Berryman and Albert Ziegler | ia | ia, chatbolt, hybrid, complete | `playbooks/prompt_engineering.md`, `prompts/README.md`, `evals/prompt_cases.jsonl` |
| *LLM Engineer's Handbook* | Paul Iusztin and Maxime Labonne | ia | ia, chatbolt, hybrid, complete | `config/rag_scalability_policy.json`, `config/fine_tuning_policy.json`, `playbooks/llm_engineering.md`, `config/rag_policy.json`, `scripts/synapse_lib/knowledge_base/service.py`, `scripts/synapse_rag.py` |
| *Build a Large Language Model (From Scratch)* | Sebastian Raschka | ia | ia, chatbolt, hybrid, complete | `notebooks/foundations/foundations_lab.ipynb`, `config/fine_tuning_policy.json` |
| *Building LLMs for Production* | Louis-Francois Bouchard and Louie Peters | ia | ia, chatbolt, hybrid, complete | `playbooks/production_llms.md`, `llm_ops/release_checklist.md`, `guardrails/policy.yaml`, `config/harness_engineering_policy.json`, `scripts/synapse_lib/knowledge_base/documents.py` |
| *Introduction to Algorithms* | Thomas H. Cormen, Charles E. Leiserson, Ronald L. Rivest and Clifford Stein | algorithms | ml, ia, chatbolt, hybrid, complete | `scripts/synapse_lib/rag_retrieval.py`, `scripts/synapse_lib/rag_scalability.py`, `scripts/synapse_lib/knowledge_graph.py`, `config/workflows/synapse/new-ai-project.json` |
| *Artificial Intelligence* | Patrick Henry Winston | agents | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `config/agentic_architectural_patterns.json`, `config/business_transformation.json`, `config/knowledge_graph_policy.json` |
| *The Society of Mind* | Marvin Minsky | agents | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `config/roles.json`, `config/agentic_architectural_patterns.json` |
| *The Emotion Machine* | Marvin Minsky | agents | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `scripts/synapse_lib/business_transformation.py`, `config/harness_engineering_policy.json` |
| *Cybernetics: Or Control and Communication in the Animal and the Machine* | Norbert Wiener | agents | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `config/harness_engineering_policy.json`, `config/agent_improvement_loop.json` |
| *AI Agents in Action* | Micheal Lanham | agents | ia, chatbolt, hybrid, complete | `config/agent_blueprint_contract.json`, `scripts/synapse_lib/solution_agents.py`, `scripts/synapse_lib/agent_readiness.py` |
| *AI Agents and Applications* | Roberto Infante | agents | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `config/workflows/synapse/business-transformation.json`, `config/workflows/synapse/agent-build.json` |
| *Building Applications with AI Agents* | Michael Albada | agents | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `config/harness_engineering_policy.json`, `scripts/synapse_lib/harness_service.py`, `scripts/synapse_lib/agent_harness.py`, `config/agent_blueprint_contract.json`, `scripts/synapse_lib/agent_readiness.py`, `scripts/synapse_agents.py` |
| *Agentic Architectural Patterns for Building Multi-Agent Systems* | Ali Arsanjani | agents | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `config/agentic_architectural_patterns.json`, `docs/architecture/agentic-architectural-patterns.md`, `scripts/synapse_lib/crews/ai.py` |
| *Agentic Artificial Intelligence* | Pascal Bornet and Jochen Wirtz | business, agents | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `config/business_transformation.json`, `scripts/synapse_lib/business_transformation.py` |
| *Competing in the Age of AI* | Marco Iansiti and Karim R. Lakhani | business | ml, ia, chatbolt, hybrid, complete | `config/business_transformation.json`, `docs/AGENTIC_AI_TRANSFORMATION.md` |
| *All-In on AI* | Thomas H. Davenport and Nitin Mittal | business | ml, ia, chatbolt, hybrid, complete | `config/business_transformation.json`, `evals/business_transformation_cases.jsonl` |
| *Agentic Coding with Claude Code* | Eden Marco | agents | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `CLAUDE.md`, `AGENTS.md`, `playbooks/agentic_coding.md` |
| *Speech and Language Processing* | Daniel Jurafsky and James H. Martin | voice | hybrid, complete | `docs/specifications/voice_agentic_coding.md`, `config/voice_agent_quality_gates.json`, `evals/voice_agent_cases.jsonl` |
| *Designing Voice User Interfaces* | Cathy Pearl | voice | hybrid, complete | `docs/specifications/voice_agentic_coding.md`, `config/voice_agent_quality_gates.json` |
| *Effective Conversational AI* | Freed, Jacobs and Rozsa (as recorded in voice_agentic_coding.md) | voice, ia, chatbot | chatbolt, hybrid, complete | `docs/specifications/voice_agentic_coding.md`, `evals/agentic_coding_cases.jsonl`, `config/chatbot_policy.json`, `scripts/synapse_lib/chatbot/engine.py`, `scripts/synapse_lib/chatbot/service.py`, `docs/specifications/chatbot_workflow.md` |
| *Exploratory Data Analysis* | John W. Tukey | statistics, data_analysis, evaluation | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `scripts/synapse_lib/data_quality/profiler.py`, `config/data_quality_policy.json`, `scripts/synapse_lib/analytics/kpis.py` |
| *Practical Statistics for Data Scientists* | Peter Bruce, Andrew Bruce and Peter Gedeck | statistics, data_analysis | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `scripts/synapse_lib/data_quality/profiler.py`, `docs/specifications/data_quality.md` |
| *Python for Data Analysis* | Wes McKinney | data_analysis | ml, ia, chatbolt, hybrid, analytics, data_engineering, complete | `scripts/synapse_lib/data_quality/report.py`, `scripts/synapse_data.py`, `scripts/synapse_lib/data_layers/clean.py`, `scripts/synapse_lib/analytics/kpis.py` |
| *Fundamentals of Data Visualization* | Claus O. Wilke | data_visualization | analytics, complete | `scripts/synapse_lib/analytics/design.py`, `scripts/synapse_lib/analytics/dashboard.py`, `config/analytics_policy.json` |
| *Storytelling with Data* | Cole Nussbaumer Knaflic | data_visualization, business | analytics, complete | `scripts/synapse_lib/analytics/design.py`, `templates/analytics/dashboard.example.json`, `config/analytics_policy.json` |
| *Data Mining and Machine Learning: Fundamental Concepts and Algorithms* | Mohammed J. Zaki and Wagner Meira Jr. | ml, data_mining, statistics | ml, hybrid, complete | `config/ml_policy.json`, `scripts/synapse_lib/ml_workflow/unsupervised.py`, `scripts/synapse_lib/ml_workflow/unsupervised_project.py` |
| *Data Mining: Concepts and Techniques* | Jiawei Han, Micheline Kamber and Jian Pei | ml, data_mining, data_analysis | ml, hybrid, complete, analytics | `config/ml_policy.json`, `scripts/synapse_lib/ml_workflow/unsupervised.py`, `scripts/synapse_lib/ml_workflow/unsupervised_project.py`, `docs/specifications/ml_workflow.md`, `config/solution_recommendation_policy.json`, `scripts/synapse_lib/recommendation/advisor.py`, `scripts/synapse_lib/ml_workflow/association.py`, `scripts/synapse_lib/ml_workflow/association_project.py` |
| *Data Mining: The Textbook* | Charu C. Aggarwal | ml, data_mining | ml, hybrid, complete | `config/ml_policy.json`, `scripts/synapse_lib/ml_workflow/unsupervised.py`, `docs/specifications/ml_workflow.md` |
| *Data Clustering: Algorithms and Applications* | Charu C. Aggarwal and Chandan K. Reddy | ml, data_mining, clustering | ml, hybrid, complete | `config/ml_policy.json`, `scripts/synapse_lib/ml_workflow/unsupervised.py` |
| *Handbook of Cluster Analysis* | Christian Hennig, Marina Meila, Fionn Murtagh and Roberto Rocci (eds.) | ml, clustering, statistics, evaluation | ml, hybrid, complete | `config/ml_policy.json`, `scripts/synapse_lib/ml_workflow/unsupervised.py`, `scripts/synapse_lib/ml_workflow/unsupervised_project.py` |

## Implementacao Propria (Fora Dos Livros)

Decisoes de engenharia do Synapse e praticas de mercado que nao vem dos livros acima.
Os livros dao os principios; estes numeros, regras e mecanismos sao ajustaveis.

| Id | Decisao | Base | Aplicado em |
|----|---------|------|-------------|
| `project-factory` | Dialog-first project factory with four universes, briefing gate, rollback and per-universe artifact alignment | Synapse engineering decision | `scripts/create_ai_project.ps1`, `scripts/project_factory/ProjectFactory.Common.ps1`, `scripts/diagnose_project.ps1` |
| `business-solution-analyzer` | Keyword-scored archetypes, effective universe with confirmation, ADR in JSON and Markdown | Synapse engineering decision | `scripts/synapse_lib/business_solution_analyzer.py`, `config/business_solution_catalog.json`, `scripts/analyze_business_solution.py` |
| `technology-selection` | Scenario-based framework and technology catalog with templates vs scaffold targets | market practice (framework landscape) | `config/ai_framework_selection.json`, `scripts/synapse_lib/ai_framework_selector.py`, `templates/README.md` |
| `statistical-data-treatment` | Deterministic treatment (missing, duplicates, IQR and z-score outlier flags, rare categories) with thresholds in policy | standard applied statistics | `scripts/treat_dataset.py`, `config/data_treatment_policy.json`, `prompts/master_data_treatment.md` |
| `local-model-baselines` | Local regression/classification/forecasting baselines with a JSON model registry | Synapse engineering decision | `scripts/synapse_lib/model_service.py`, `artifacts/models` |
| `deterministic-evals` | LLM-free eval suites: prompt contracts, faithfulness by grounding in the cited source, hybrid retrieval recall/MRR/nDCG | Synapse engineering decision | `scripts/synapse_lib/eval_service.py`, `scripts/run_evals.py`, `evals/quality_gates.yaml` |
| `context-filter-and-radar` | Context filter before LLM calls and market radar for tooling signals | Synapse engineering decision | `scripts/context_filter.py`, `config/context_policy.json`, `scripts/market_radar.py` |
| `peer-messaging` | Local SQLite MCP mailbox shared by Codex, Claude Code and humans | Synapse engineering decision | `scripts/synapse_peers_mcp.py`, `scripts/synapse_lib/peer_messaging_service.py`, `docs/architecture/peer-messaging.md` |
| `roles-and-cost-profiles` | Single assistant per task, workflow roles, request profiles with model tier and token budget | Synapse engineering decision | `config/roles.json`, `config/cost_optimization_policy.json` |
| `scalable-rag-mechanics` | Scale tiers, vector DB catalog, HNSW/IVF parameters, reciprocal rank fusion (k=60, information-retrieval literature), hashing embedder, blue/green index versions | market practice and IR literature | `config/rag_scalability_policy.json`, `scripts/synapse_lib/vector_store.py`, `scripts/synapse_lib/rag_retrieval.py`, `templates/rag/vector_db_adapter.py` |
| `fine-tuning-thresholds` | Pilot/production minimums (50/500), 5% gain over baseline on the same eval set, no regression, budget, named approver, shadow/canary and rollback enforced by the release gate, human score 0.8, leakage-free hash split | Synapse engineering decision | `config/fine_tuning_policy.json`, `scripts/synapse_lib/fine_tuning_service.py`, `scripts/prepare_fine_tuning_dataset.py`, `scripts/synapse_lib/fine_tuning_release.py`, `evals/fine_tuning_cases.jsonl` |
| `harness-engineering` | Harness components per universe, loop limits enforced by an executable runtime guard (tool registry, idempotency, simulation/approval gates, redacted traces), pass@k/pass^k reliability metrics over repeated tool-workflow trials, governance migrated from the former trust framework | market practice for coding agents | `config/harness_engineering_policy.json`, `scripts/synapse_lib/harness_service.py`, `scripts/audit_harness.py`, `scripts/synapse_lib/agent_harness.py`, `config/tool_registry.json` |
| `solution-agents` | Runtime agent blueprints derived from the ADR, owner roles, tools never invented, approval for external actions | Synapse engineering decision | `scripts/synapse_lib/solution_agents.py`, `scripts/scaffold_solution_agents.py`, `config/workflows/synapse/agent-build.json` |
| `business-transformation-engine` | 14-stage state machine, explicit risk thresholds (100k/1M, regulated = CRITICAL, missing factor = HIGH), prioritization weights | Synapse engineering decision | `scripts/synapse_lib/business_transformation.py`, `scripts/run_business_transformation.py`, `templates/business/transformation_brief.json` |
| `mechanical-enforcement` | Phantom-reference guard, stdlib-only analyzer and engines, validator that blocks swarm/fleet regressions | Synapse engineering decision | `tests/test_ai_engineering_extensions.py`, `scripts/validate_enterprise_stack.ps1`, `scripts/synapse_lib/text_utils.py` |
| `knowledge-graph-strategy` | RAG by default; knowledge graph or GraphRAG only with >= 2 graph signal groups or an explicit request, per-question routing, 2-hop/25-entity expansion fused with RRF, auto-merge >= 0.9, relations with provenance | Synapse engineering decision (market practice: GraphRAG, KAG, property graphs) | `config/knowledge_graph_policy.json`, `scripts/synapse_lib/knowledge_strategy.py`, `scripts/synapse_lib/knowledge_graph.py`, `templates/knowledge_graph/graph_schema.yaml`, `evals/graph_cases.jsonl` |
| `mcp-tool-gateway` | Solution tools reach agents only through an MCP gateway over the tool registry and runtime guard: real dry-run simulation, out-of-band human approval (never an MCP tool), idempotent replay, handler-backed tools only | Synapse engineering decision (Model Context Protocol as the standard tool boundary) | `scripts/synapse_lib/mcp_gateway.py`, `templates/mcp/server.py`, `templates/mcp/mcp.example.json` |
| `llm-gateway-runtime` | Single LLM gateway: task->tier->profile->model routing (Haiku 4.5 / Sonnet 5 / Opus 5.5), stable-first prompt caching layout, budget trimming, secrets/PII blocking, deterministic output guardrails, usage/cache traces, improvement loop with quarantined failures and human promotion; measured-results gates for voice and agentic coding | Synapse engineering decision (Anthropic prompt caching and model tiers; guardrails/policy.yaml) | `scripts/synapse_lib/llm_gateway.py`, `scripts/synapse_lib/guardrails_runtime.py`, `scripts/synapse_lib/improvement_loop.py`, `scripts/synapse_lib/measured_evals.py`, `templates/agents/langgraph_state_machine.py`, `templates/backend/fastapi_service.py` |
| `local-cicd` | CI/CD with no cloud or containers: harness audit, tests, eval gates by universe, SHA-256 versioned build, dev/staging/prod folders with pointer, no-regression shadow check, named prod approver, smoke checks with automatic rollback, pre-push hook by default, PSI drift (0.2 drift / 0.1 warning) opening retraining requests, known-vulnerability check of the libraries (pip-audit) in the CI and again before prod | Synapse engineering decision (continuous delivery practice; PSI as industry drift metric) | `config/cicd_policy.json`, `scripts/synapse_lib/cicd.py`, `scripts/synapse_lib/dependency_audit.py`, `scripts/synapse_lib/drift.py`, `scripts/synapse_ci.py` |
| `universe-registry` | Single universe registry with ids, aliases and capability flags; Python modules, tests and the PowerShell factory resolve universes from it instead of hardcoded lists | Synapse engineering decision (single source of truth before adding new universes) | `config/universes.json`, `scripts/synapse_lib/universes.py`, `scripts/project_factory/ProjectFactory.Common.ps1`, `tests/test_universes.py` |
| `read-only-data-connectors` | Read-only connectors for SQL Server, PostgreSQL, Oracle and MySQL: SQL guard, read-only sessions with rollback, read-only login, env-only credentials, table allowlist, masked rows, audit without values; agents limited to catalog tools and named queries | Synapse engineering decision (least privilege and LGPD for company data) | `config/data_sources_policy.json`, `scripts/synapse_lib/connectors/connector.py`, `scripts/synapse_lib/connectors/guard.py`, `scripts/synapse_data.py` |
| `data-quality-diagnosis` | Read-only data QA per table across seven dimensions with SQL aggregates plus a capped masked sample, a transparent penalty score (25/10/4/1), actions in the data treatment vocabulary, value-free reports and a planted-defect eval gate (recall 1.0, zero false alarms on clean data) | Synapse engineering decision (data quality dimensions practice) | `config/data_quality_policy.json`, `scripts/synapse_lib/data_quality/evaluation.py`, `evals/data_quality_cases.jsonl` |
| `qa-layer` | QA/QC/Testing on the existing gates: plan and Given/When/Then criteria drafted from the ADR and confirmed by a person, traceability to CI evidence, append-only defects with lifecycle, UAT by risk before prod, ML QA eval with planted defects, ruff/mypy/coverage ratchet gates and local latency p95 | Synapse engineering decision (quality assurance practice) | `config/qa_policy.json`, `scripts/synapse_lib/qa/workspace.py`, `scripts/synapse_lib/qa/plan.py`, `scripts/synapse_qa.py`, `ruff.toml` |
| `versioned-data-layers` | Raw/clean/curated layers as content-addressed files in the project (SHA-256, 12-char version), lineage to the connector source, structural cleaning mapped to data quality checks, curated layer delegated to the existing treatment engine, curated data in release bundles and as drift reference | Synapse engineering decision (medallion-style layering and data versioning practice) | `config/data_layers_policy.json`, `scripts/synapse_lib/data_layers/curate.py`, `scripts/synapse_lib/data_layers/evaluation.py`, `datasets/README.md` |
| `data-driven-solution-recommendation` | The solution universe is recommended from the data quality profile (readiness, volume, history, label candidates, free text) climbing the ladder analytics -> ML -> chatbot/AI -> hybrid only as far as the data and the problem require; advisory, confirmed in chat | Synapse engineering decision (simplest solution first; data readiness before modeling) | `config/solution_recommendation_policy.json`, `scripts/synapse_lib/recommendation/advisor.py`, `scripts/synapse_lib/recommendation/evaluation.py` |
| `continuous-data-operations` | Data QA runs on every load, in CI/CD and on a schedule; each run is compared with the previous statistics snapshot (no row values), regressions raise alerts, serious alerts become quarantined improvement-loop cases and drift pairs are checked; schedules are printed, never created | Synapse engineering decision (data observability and SRE practice) | `config/operations_policy.json`, `scripts/synapse_lib/operations/monitor.py`, `scripts/synapse_ops.py` |
| `agentic-data-engineering` | Agents advise the architecture from the data QA, design Medallion layers with a star-schema gold, build in dev on the approved target behind a DDL guard, validate with 12 deterministic gates (reconciliation, quarantine, idempotency, replay), stop on hard limits or a global halt and promote only with approval (named approver for production); the LLM only explains and reviews | Synapse engineering decision (dimensional modeling and medallion practice; agentic pattern: AI suggests, code validates, limits contain, paper before live) | `config/data_engineering_policy.json`, `scripts/synapse_lib/data_engineering/build.py`, `scripts/synapse_lib/data_engineering/gates.py`, `scripts/synapse_de.py` |
| `data-vault-snowflake-marts` | Phase 8b extends the gold and silver tiers without new gates: snowflake hierarchies are detected as functional dependencies in dev silver and confirmed in chat, SCD type 2 dimensions are insert-only versions (no UPDATE reaches the target), data marts are views over gold, and a Data Vault 2.0 layer (hubs, links, satellites) is insert-only with SHA-256 hash keys computed in Python so PostgreSQL, SQL Server, MySQL and SQLite store the same keys | Synapse engineering decision (Data Vault 2.0 and dimensional modeling practice, implemented without a reference book in the registry; the user chose SHA-256 over MD5 and marts as views) | `config/data_engineering_policy.json`, `scripts/synapse_lib/data_engineering/modeling.py`, `scripts/synapse_lib/data_engineering/gold.py`, `scripts/synapse_lib/data_engineering/vault.py`, `scripts/synapse_lib/data_engineering/dialects.py` |
| `local-lakehouse-delta-duckdb` | Phase 8c builds the lake and the lakehouse locally without Spark or Java: every layer is a Delta table (delta-rs) in a folder outside the repository, DuckDB runs the same guarded SQL over pyarrow datasets, bronze is the raw zone partitioned by load date, a path guard confines writes, vacuum needs an approver and 30 days of retention, file folders (CSV, Excel, JSON, Parquet) are read-only sources, and a doctor command gives the install references of each target before building at a client | Synapse engineering decision (lakehouse and Delta Lake practice implemented with open-source local libraries; decisions confirmed by the user in chat) | `config/data_engineering_policy.json`, `scripts/synapse_lib/data_engineering/lake.py`, `scripts/synapse_lib/data_engineering/doctor.py`, `scripts/synapse_lib/connectors/engines.py`, `requirements-lake.txt` |
| `incremental-cdc-by-query` | Phase 8d loads incrementally without native CDC (which needs more than read access): watermark reads with a lookback window and backfill slices, CDC by query comparing key and row hashes, soft deletes kept in silver and gold, upserts as delete + insert by key (the Delta merge in the lakehouse) with no UPDATE through the DDL guard, stable SCD 1 keys, watermark reset with approval, and a local micro-batch loop in dev and staging validated by the 12 gates per cycle | Synapse engineering decision (decisions confirmed by the user in chat) | `config/data_engineering_policy.json`, `scripts/synapse_lib/data_engineering/incremental.py`, `scripts/synapse_lib/data_engineering/build.py`, `scripts/synapse_lib/data_engineering/stream.py` |
| `solution-modules-composition` | Phase 9a turns universes into presets of solution modules along the mid-size company journey (data engineering, analytics and visualization, ML, AI with RAG and agents, chatbot); a client takes every module or any subset, any non-preset set becomes the custom universe wired into every universe-keyed policy of the generated project, and code decides by capability instead of universe name | Synapse engineering decision (decisions confirmed by the user in chat) | `config/universes.json`, `scripts/synapse_lib/universes.py`, `scripts/synapse_lib/module_wiring.py`, `scripts/project_factory/ProjectFactory.Common.ps1`, `scripts/synapse_lib/business_solution_analyzer.py` |
| `agent-crews-per-module` | Phase 10 replaces 'one assistant per task' with one coordinator per task that delegates to the specialists of the module crew, within a budget (tool runs, LLM calls, tokens, minutes) and with a redacted audit trail; specialists run only the fixed tools listed for them, read/draft/dev builds run alone, confirmations, promotions, watermark resets and resumes stop for a person, and the same policy generates the Claude Code subagents. Data engineering (pilot), analytics, ML and AI (RAG and agents) are active; each crew stops for its owner (KPIs and dashboard, evaluated model, knowledge index, tool inventory), every approval tied to a hash of what was approved, and the AI crew reads chunking, retrieval and gates from the book-based policies; chatbot follows | Synapse engineering decision (decisions confirmed by the user in chat) | `config/crews_policy.json`, `scripts/synapse_lib/crews/coordinator.py`, `scripts/synapse_lib/crews/data_engineering.py`, `scripts/synapse_lib/crews/analytics.py`, `scripts/synapse_lib/crews/ml.py`, `scripts/synapse_lib/crews/ai.py`, `scripts/synapse_lib/crews/claude_agents.py`, `scripts/synapse_crew.py` |
| `ml-holdout-workflow` | Predictive ML runs as init -> train -> confirm -> card -> monitor on the curated layer: a draft spec keeps ids, time and sensitive columns out of the features (sensitive ones only measure fairness), candidates must beat a simple baseline on a holdout by 5% and pass ML QA, and the model owner approves before the model is registered; the approval is tied to the spec hash and the dataset version | Synapse engineering decision | `config/ml_policy.json`, `scripts/synapse_lib/ml_workflow/service.py`, `scripts/synapse_lib/model_service.py`, `scripts/synapse_ml.py` |
| `chatbot-routing-numbers` | Chatbot numbers decided with the user on 2026-12-15 from the Effective Conversational AI criteria: routing accuracy >= 0.90, mandatory hand-off (human request, sensitive topic, personal data, injection) with recall 1.0, citation in every answer, two consecutive failures hand off, 30-minute session with the last 10 exchanges, at least 20 reference conversations with pass^k from agent_harness and p95 <= 3 s; the clarify threshold is calibrated per embedder and containment is a measured baseline whose target belongs to the business owner | User decision on book-based criteria (the book gives no numbers) | `config/chatbot_policy.json`, `evals/quality_gates.yaml`, `scripts/synapse_lib/chatbot/service.py`, `scripts/synapse_lib/crews/chatbot.py` |
| `rag-architecture-ladder` | The nine RAG architectures (naive, hybrid, reranking, HyDE, GraphRAG, agentic, Self-RAG, corrective, multimodal) are a ladder over the book-based hybrid retrieval: evaluate recommends the next step from measurements (reranking when low confidence > 20% or MRR below the gate; corrective when empty > 10% or low confidence > 30%; HyDE when recall stays below the gate with corrective; Self-RAG when generated answers lack measured faithfulness; agentic when > 20% of the questions need several sources; GraphRAG by knowledge_strategy) and the person confirms before it is switched on; multimodal was deferred on 2026-12-15 and built on 2026-12-31 | User decision on a reference list of RAG architectures (thresholds proposed by the Synapse; the books give none) | `config/rag_policy.json`, `scripts/synapse_lib/knowledge_base/strategies.py`, `scripts/synapse_lib/knowledge_base/service.py`, `scripts/synapse_lib/business_solution_analyzer.py`, `scripts/synapse_lib/chatbot/engine.py` |
| `rag-multimodal-local-reading` | Images, scanned PDFs and audio become text on this computer (rapidocr, pypdfium2, faster-whisper small) and enter the index only after reading checks: OCR confidence >= 0.97, uncovered ink <= 5% and equal numbers in a second enlarged reading; speech confidence >= 0.70 and no-speech <= 0.60; anything else waits for a person. Describing a picture with the model sends it unmasked, so it is off by default and needs a named approver and a later review. Numbers calibrated on 144 generated pages (2026-12-31) | User decision in chat on 2026-12-31; own measurement (the books give no numbers) | `config/rag_policy.json`, `scripts/synapse_lib/knowledge_base/media.py`, `scripts/synapse_lib/knowledge_base/service.py`, `scripts/synapse_lib/llm_gateway.py`, `scripts/synapse_rag.py` |
| `unsupervised-gate-numbers` | Numbers proposed by the Synapse and confirmed by the user on 2026-12-18 (the books give the criteria, not fixed values): segment >= 5% of rows and >= 30 rows, at most 10 segments, noise <= 10%, silhouette gain >= 0.10 over column-permuted data, Cramer's V > 0.3 between a sensitive column and the segments is a high issue, profile threshold 0.5 standardized mean difference; anomaly default contamination 2%, precision at k >= 0.5, recall >= 0.7, top-k bootstrap overlap >= 0.7, owner review of the top 20 with >= 50% real. Silhouette 0.25 (Kaufman and Rousseeuw) and Jaccard 0.75 (Hennig) come from the literature. | user decision in chat after the Synapse proposal; literature for silhouette and Jaccard | `config/ml_policy.json` |
| `anomaly-simplest-wins` | The robust z-score baseline is also an anomaly candidate and wins ties; the 5% gain gate applies only when a heavier model is chosen, so simple extreme values never force Isolation Forest, LOF or Mahalanobis. | own decision, in the spirit of the solution ladder (never a heavier solution than the data needs) | `config/ml_policy.json`, `scripts/synapse_lib/ml_workflow/unsupervised.py` |
| `association-holdout` | Association rules are mined on 75% of the transactions and kept only when confidence and lift also hold on the other 25% with a Fisher exact test (p <= 0.05 divided by the rules tested; without it, 8 of 12 random samples of 800 baskets passed), and there must be more rules than in shuffled baskets; one item in the consequent; longer rules that add no confidence are dropped. Technical limits: 200 transactions, 10 transactions per rule, 100 rules kept, health-related items excluded by default. Approved rules are re-measured on new data instead of PSI, which raises false drift with many items. Support 1%, confidence 0.5, lift 1.2 and 4 items were confirmed by the user on 2026-12-18. | own decision, to avoid presenting sample coincidences as patterns | `config/ml_policy.json`, `scripts/synapse_lib/ml_workflow/association.py`, `scripts/synapse_lib/ml_workflow/association_project.py` |
| `answer-faithfulness-judge` | Faithfulness of generated answers measured with the real model: the product's own answerer replies to the golden questions and a judge on another model splits each answer into claims and quotes the supporting passage; the quote is verified in code, the judge must first pass corpus-built controls, API errors are reported apart, the paid run needs a named approver, and generated-answer chatbots cannot be confirmed without it. Faithfulness 0.90 was confirmed by the user on 2026-12-15; answered rate 0.80, 10% errors, 3 control questions and the 12000-token rag_grounded profile (so all 6 passages reach the model) are the Synapse's proposal. | Synapse engineering decision (model-graded evaluation with deterministic checks) | `config/rag_policy.json`, `config/cost_optimization_policy.json`, `evals/quality_gates.yaml`, `scripts/synapse_lib/knowledge_base/answer_eval.py`, `scripts/synapse_rag.py`, `scripts/synapse_lib/chatbot/service.py` |
| `rehearsal-safeguards` | Safeguards from the general rehearsal of 2026-12-31 with an invented company. Full loads enforce one unique key per table: the first row stays, identical repeats go to quarantine, a null key or the same key with other content fails the gate and blocks staging until the data owner decides. Tables the fact points to (cliente_id -> clientes.id or clientes.cliente_id) become dimensions. With the offline embedder the chatbot answers only when at least one important word of the question is in the retrieved passages. Periods are never grouped as rare categories, nor columns where grouping would erase more than half of the rows (0.5 is the Synapse's proposal). Treatment flags never enter segmentation. The first KPIs and charts are drafted from the real curated columns, never from the generic example; names decide between sum and average and the business owner confirms (word lists and limits are the Synapse's proposal). | own decision, from defects observed in the rehearsal; correction approved by the user on 2026-12-31 | `scripts/synapse_lib/data_engineering/design.py`, `scripts/synapse_lib/data_engineering/build.py`, `scripts/synapse_lib/data_engineering/gates.py`, `scripts/synapse_lib/data_quality/profiler.py`, `scripts/synapse_lib/chatbot/engine.py`, `scripts/treat_dataset.py`, `config/chatbot_policy.json`, `config/data_treatment_policy.json`, `config/ml_policy.json`, `scripts/synapse_lib/analytics/drafts.py` |
| `structural-profile` | The agents profile the client database (read only) to find keys, grain, relationships, cardinality and dependencies. Names suggest and values decide: a relationship needs at least 95% of its values in the parent, composite keys are counted on the whole table, and matches only by value are never used. Everything stays a proposal until the data owner declares it. Rates and limits are the Synapse's proposal. | own decision; profiling of the client database requested by the user on 2026-12-31 | `scripts/synapse_lib/data_quality/structure.py`, `scripts/synapse_lib/data_engineering/design.py`, `scripts/synapse_lib/crews/data_engineering.py`, `config/data_quality_policy.json` |
| `source-structure-watch` | Chained invalidation in data engineering: the advice and the model keep the structure of the source they were based on and every newer profile is compared with it. What the model uses and no longer exists stops confirm, build, serve, stream and promotion; a new column or another type expires the confirmation. Names and types only. | own decision; idea of evidence that invalidates its dependents seen in the plan graph of an open-source agent project, without using its code | `scripts/synapse_lib/data_engineering/structure_watch.py`, `scripts/synapse_lib/crews/data_engineering.py`, `config/data_engineering_policy.json` |
| `tool-output-guard` | Tool output is data, never an order: one exit point cleans it, scans manipulation signals in Portuguese and English, cuts it to 12,000 characters without writing it to disk and labels it. After a high-risk output, tools with side effects wait for a person until the end of the run. Signals and limits are the Synapse's proposal. | own decision; market practice against indirect prompt injection | `scripts/synapse_lib/tool_output.py`, `scripts/synapse_lib/agent_harness.py`, `scripts/synapse_lib/mcp_gateway.py`, `config/harness_engineering_policy.json` |
| `header-detail-fact` | With a header and its detail (order and items), the fact stays at the detail and reaches the header's dimensions and date through the header; header totals stay in silver so they are not counted once per item. The header needs one row per key. | own decision to find the header from the structural profile; found in the SQL Server rehearsal of 2026-12-31 | `scripts/synapse_lib/data_engineering/design.py`, `scripts/synapse_lib/data_engineering/gold.py`, `scripts/synapse_lib/data_engineering/modeling.py` |
| `serve-gold-to-kpis` | The approved gold layer feeds KPIs, charts and models through one flat curated dataset without statistical treatment. Rows and totals must match the warehouse or the dataset is not released; above the row limit, the latest whole months are served and the period is reported, and the KPIs read a summary of the whole history per month and category. | own decision; gap found in the SQL Server rehearsal of 2026-12-31 | `scripts/synapse_lib/data_engineering/serving.py`, `scripts/synapse_lib/data_engineering/month_summary.py`, `scripts/synapse_de.py`, `scripts/synapse_lib/crews/data_engineering.py`, `config/crews_policy.json` |
| `customer-summary-for-segmentation` | Customer segmentation runs on one row per customer built from the approved gold (total bought, orders, average per order, days since the last purchase until the last recorded sale), reconciled with the warehouse. Column names are compared word by word for sensitive data, and numeric codes never enter a model as quantities. | own decision confirmed by the user; gap found in the SQL Server rehearsal of 2026-12-31 | `scripts/synapse_lib/data_engineering/customer_summary.py`, `scripts/synapse_lib/column_names.py`, `config/data_engineering_policy.json`, `config/ml_policy.json` |
| `sales-forecast` | Sales forecast on whole months (whole weeks under 24 months of history) reconciled with the warehouse, 3 months or 12 weeks ahead, company total. Exponential smoothing and calendar regression on numpy are tested at several moments of the past and must beat, by 5% of the mean absolute error, the better of repeating the last value and the same period of the previous year. They are tested at 12 moments, one per month (weekly: 8 moments, 4 weeks apart), and must also win in 60% of them. The range comes from those errors. | own decision confirmed by the user on 2026-12-31; no book in the registry covers forecasting | `scripts/synapse_lib/data_engineering/period_summary.py`, `scripts/synapse_lib/ml_workflow/forecasting.py`, `scripts/synapse_lib/ml_workflow/forecasting_project.py`, `config/ml_policy.json`, `config/data_engineering_policy.json` |
| `forecast-follow-up` | Every approved sales forecast is kept and compared with each closed period. Alert when sales leave the range in 2 periods in a row or when the average error passes the limit set by the owner; an expired forecast stays on the dashboard with a warning. The daily routine prepares the next forecast and stops at the owner's approval. | own decision confirmed by the user on 2026-12-31; no book in the registry covers forecasting | `scripts/synapse_lib/ml_workflow/forecast_tracking.py`, `scripts/synapse_lib/operations/forecast_followup.py`, `scripts/synapse_lib/analytics/ml_segments.py`, `config/ml_policy.json`, `config/operations_policy.json` |
| `approved-numbers` | The chatbot and the agents answer questions about numbers only with the KPIs, charts and forecast the business owner approved. Internal people only and off by default; local rules, no model and no free query; a word the reader does not understand blocks the answer, so a detail the dashboard lacks never gets the total; every value is recomputed with SQL and carries version, date and warnings. | own decision confirmed by the user on 2026-12-31; refusing what is not understood was measured on 156 invented questions | `scripts/synapse_lib/analytics/approved_numbers.py`, `scripts/synapse_lib/analytics/mcp_handlers.py`, `scripts/synapse_lib/analytics/numbers_evaluation.py`, `scripts/synapse_lib/chatbot/engine.py`, `scripts/synapse_lib/chatbot/service.py`, `config/analytics_policy.json`, `config/chatbot_policy.json` |
| `number-dialog` | The conversation about the approved numbers reuses only what the last number was about (never its value) and asks when in doubt; only two months the dashboard shows are compared, without a percentage while a month is incomplete and without giving causes; one specific value (a channel) is never dropped to answer about a month. | own decision confirmed by the user on 2027-01-01; on 50 conversations written before the code and measured once, 84 of 89 questions were read right and no wrong number was given | `scripts/synapse_lib/analytics/number_dialog.py`, `scripts/synapse_lib/analytics/numbers_evaluation.py`, `scripts/synapse_lib/chatbot/engine.py`, `scripts/synapse_lib/chatbot/service.py`, `config/analytics_policy.json`, `evals/number_conversations.jsonl` |
| `guided-journey` | The chatbot crew asks owner, scope, audience and who may see numbers before it evaluates; a failed evaluation names the question and the reason and suggests a minimum confidence only when off-topic questions stay refused, applied only by the service owner; the ML crew publishes the approved output to the curated layer; KPI drafts of sales data get business names the business owner confirms. | own decision confirmed by the user on 2027-01-01, after two rehearsals stopped at the chatbot evaluation until a person edited the spec | `scripts/synapse_lib/chatbot/calibration.py`, `scripts/synapse_lib/chatbot/service.py`, `scripts/synapse_lib/crews/chatbot.py`, `scripts/synapse_lib/crews/coordinator.py`, `scripts/synapse_lib/analytics/drafts.py`, `config/chatbot_policy.json`, `config/analytics_policy.json` |
| `demonstration` | A fictional distributor goes through the whole journey with one command, on invented data in the test database, and its numbers are compared with the generated data; it removes only its own marked schemas and approves with a demo label. The offline answer quotes the section of the document that speaks of the question. | own decision confirmed by the user on 2027-01-01: there is no real project yet and the Synapse needs something to show | `config/demo_policy.json`, `scripts/synapse_demo.py`, `scripts/synapse_kickoff.py`, `scripts/synapse_lib/demo/journey.py`, `scripts/synapse_lib/demo/data.py`, `scripts/synapse_lib/chatbot/engine.py`, `scripts/synapse_lib/rag_retrieval.py` |
<!-- book-registry:end -->

## AI Engineering

- Evals before optimization.
- Versioned prompts, tools, data, and configs.
- Quality, cost, latency, and safety gates.
- Feedback loops that turn user outcomes, eval failures, incidents, and human
  review into backlog items before model or agent scaling.

Conceptual references without copied text:

- *AI Engineering*, by Chip Huyen: product metrics, eval systems, model
  routing, cost, latency, and feedback loops.
- Modern AI engineering work by Sebastian Raschka and others: model limits,
  embeddings, evaluation intuition, and reproducible experiments.

SYNAPSE application:

- Use Codex/OpenAI or Claude Code/Anthropic directly for triage and review.
- Require human approval for destructive or external actions, by risk.
- Promote prompts, models, agents, or datasets only after eval evidence exists.

## Prompt Engineering

Conceptual reference without copied text: *Prompt Engineering for LLMs*, by
John Berryman and Albert Ziegler.

- Prompt registry.
- Output contracts.
- Regression cases.
- Injection-aware boundaries.

## LLM Engineering

- RAG-ready architecture.
- Model routing.
- Observability.
- Guardrails and adapters.
- Tool boundaries with explicit permissions, idempotency, audit records, and
  rollback or compensation notes when actions can affect external systems.

## Building LLMs From Scratch

- Foundations notebooks for tokenization, embeddings, attention concepts, and
evaluation math.

Conceptual reference without copied text:

- Modern foundation texts such as Sebastian Raschka's work on building LLMs:
  practical intuition for tokenization, embeddings, attention, training limits,
  and evaluation.

## Production LLMs

Conceptual reference without copied text: *Building LLMs for Production*, by
Louis-Francois Bouchard and Louie Peters.

- Runtime fallbacks.
- Release checklists.
- Safety policies.
- Trace requirements.

## Designing ML Systems

Conceptual reference without copied text: *Designing Machine Learning
Systems*, by Chip Huyen.

- Data contracts.
- Model cards.
- Monitoring and drift plans.
- Release workflows.

## Foundations of Machine Learning

- Map experience, task, and performance measure before choosing a model.
- Name the hypothesis space, assumptions, and bias/variance tradeoff.
- State probabilistic assumptions, calibration needs, estimation objective,
  validation strategy, regularization, and feature transformations.

Conceptual reference without copied text:

- User-provided local PDF, *Foundations of Machine Learning - Lecture Notes*:
  classical ML concepts such as hypothesis spaces, decision trees,
  probabilistic modeling, estimation, regularization, kernels, SVMs, and
  feature selection.

SYNAPSE application:

- Use `config/ml_foundations_policy.json` and
  `docs/specifications/ml_foundations.md` for ML and hybrid projects.
- Keep existing baselines, but record missing foundational candidates such as
  naive Bayes, decision tree, kNN, kernel density, and SVM when useful.
- Require the foundations gates in generated `business_solution_analysis`
  before model training or release.

## Mathematics for ML

Conceptual reference without copied text: *Mathematics for Machine Learning*,
by Marc Peter Deisenroth, A. Aldo Faisal and Cheng Soon Ong. Statistics used by
Synapse (sampling, confidence intervals, hypothesis checks, outlier rules in
`scripts/treat_dataset.py`) is grounded here and in the Foundations of ML notes.

- Similarity, probability, optimization, metrics, and confidence intervals as
engineering practices.

## Algorithms and Systems Foundations

- Workflow graphs, queues, caches, priority ordering, search, deduplication,
  and complexity budgets should use explicit data structures and measured
  tradeoffs.
- Routing decisions should prefer simple deterministic algorithms before adding
  probabilistic or multiagent reasoning.

Conceptual reference without copied text:

- *Introduction to Algorithms* (CLRS): correctness, complexity, graph
  algorithms, dynamic programming, scheduling, and data structure tradeoffs.

SYNAPSE application:

- Use deterministic workflow state around LLM calls.
- Measure cost, latency, and memory impact before adding new routing layers.
- Prefer small, testable algorithms for project factory, RAG, memory, and workflow
  scheduling concerns.

## Agentic Coding

- Codex + Claude Code control plane.
- Explicit workflow roles.
- Persistent memory.
- Workflow validation.
- Single-assistant execution; workflow steps name the role that owns them.

Conceptual references without copied text:

- *Artificial Intelligence*, by Patrick Winston: problem representation, search,
  planning, explanation, and decomposing complex work.
- *The Society of Mind*, by Marvin Minsky: many small specialized processes,
  conflict resolution, and synthesis through an orchestrator.
- *AI Agents in Action*, by Micheal Lanham: practical agent roles, tools,
  planning, execution, and traceability.
- *Agentic Architectural Patterns for Building Multi-Agent Systems*, by
  Dr. Ali Arsanjani: architecture patterns for orchestrators, specialist
  agents, agent-to-agent handoffs, lifecycle observability, governance and
  enterprise multi-agent system boundaries.

SYNAPSE application:

- Model agent roles as contracts: goal, tools, memory, permissions, evals, and
  stop conditions.
- Treat multiagent collaboration as a routing choice, not as the default answer.
- Keep large catalogs out of prompts; follow workflow roles instead.
- Use `config/agentic_architectural_patterns.json` as the reusable pattern
  catalog for orchestrator-specialist routing, critic gates, A2A messages,
  tool gateways, model routers, shared memory retrieval and lifecycle callbacks.

## Cybernetic Feedback and Adaptive Control

- Every autonomous or semi-autonomous loop needs a signal, comparator,
  intervention rule, and audit record.
- Human authority increases with risk, irreversibility, external side effects,
  and weak evidence.
- Memory should improve future work only through approved feedback and evals.

Conceptual reference without copied text:

- *Cybernetics: Or Control and Communication in the Animal and the Machine*, by
  Norbert Wiener: feedback, control, communication, and stability.

SYNAPSE application:

- Use eval results, incidents, human feedback, and drift indicators as control
  signals.
- Route high-risk or low-confidence actions to approval before execution.
- Keep simulation-first behavior for business transformation and external
  actions until an integration is authorized.

## Cognitive State Signals

- Agent state should expose operational signals such as confidence, uncertainty,
  risk, urgency, blocked state, evidence strength, and required approval.
- These signals are engineering controls, not claims that the system has human
  emotions or agency.

Conceptual reference without copied text:

- *The Emotion Machine*, by Marvin Minsky: modes of thinking and cognitive
  control, translated here into measurable operational states.

SYNAPSE application:

- Represent state signals in workflows, audits, and review queues.
- Use state signals to decide whether to answer, retrieve more context, ask the
  user, escalate to a specialist, or stop for human approval.

## Agentic AI Applied to Enterprise Transformation

The following works are conceptual references without copied text:

- *Agentic Artificial Intelligence*, by Pascal Bornet and Jochen Wirtz:
  objective-driven agents, controlled autonomy, and human-agent collaboration.
- *Competing in the Age of AI*, by Marco Iansiti and Karim R. Lakhani:
  AI as an operational layer connecting data, decisions, and scalable processes.
- *AI Agents in Action*, by Micheal Lanham:
  practical roles, explicit tools, planning, execution, and traceability.
- *AI Agents and Applications*, by Roberto Infante:
  stateful workflows, graph orchestration, and MCP integration boundaries.
- *Artificial Intelligence*, by Patrick Winston:
  representation, search, planning, and explainable decomposition.
- *Cybernetics*, by Norbert Wiener:
  governed feedback loops, stability, and human control signals.
- *The Society of Mind* and *The Emotion Machine*, by Marvin Minsky:
  specialized processes, orchestration, and operational state signals.
- *All-In on AI*, by Thomas H. Davenport and Nitin Mittal:
  transformation portfolios, adoption, operating-model change, and value.

Governance contracts:

- `config/business_transformation.json`
- `agents/definitions/business_transformation_agents.yaml`
- `config/workflows/synapse/business-transformation.json`
- `prompts/business_transformation.md`
- `docs/AGENTIC_AI_TRANSFORMATION.md`

The specification keeps deterministic workflow state around probabilistic
reasoning. High-risk stages stop for approval, tools remain simulated until
authorized, and generated projects inherit the operational contracts as
governance data without inheriting SYNAPSE's own project-factory scripts.

## Voice and Conversational Agents

Conceptual references without copied text:

- *Speech and Language Processing*, by Daniel Jurafsky and James H. Martin:
  evaluate speech recognition with word accuracy and domain vocabulary.
- *Designing Voice User Interfaces*, by Cathy Pearl: explicit wake, listen,
  recognize, confirm and recover states.
- *Effective Conversational AI*: intent success and improvement from observed
  failures; also grounds the Chatbolt conversation evals.
- *Agentic Coding with Claude Code*, by Eden Marco: persistent context, MCP,
  reusable workflows and validation hooks for coding agents.

SYNAPSE application:

- `docs/specifications/voice_agentic_coding.md`,
  `config/voice_agent_quality_gates.json` and `evals/voice_agent_cases.jsonl`.
- `CLAUDE.md`, `AGENTS.md` and `playbooks/agentic_coding.md`.

## Scalable RAG and Vector Databases

- Size retrieval before building it: corpus volume, QPS, latency budget,
  tenancy, sensitivity and hosting are user decisions, not guesses.
- Pick the index by scale (flat, HNSW, quantized HNSW, IVF-PQ/DiskANN) and
  estimate memory before choosing a vector database.
- Hybrid retrieval (BM25 + dense) fused by reciprocal rank, ACL filters before
  ranking, reranking only on low confidence.
- Version indexes per embedding model, reindex blue/green, promote only when
  retrieval gates pass.

Conceptual references without copied text:

- *LLM Engineer's Handbook*, by Paul Iusztin and Maxime Labonne: feature and
  ingestion pipelines feeding a vector database, separation of training and
  inference pipelines, RAG evaluation.
- *AI Engineering*, by Chip Huyen: retrieval as a system with its own metrics,
  context construction and cost/latency tradeoffs.
- *Introduction to Algorithms* (CLRS): graph search, clustering and complexity
  budgets behind approximate nearest neighbor indexes.

SYNAPSE application:

- `config/rag_scalability_policy.json` and
  `docs/specifications/scalable_rag_vector_db.md`.
- `scripts/synapse_lib/vector_store.py`, `rag_retrieval.py` and
  `rag_scalability.py`; `templates/rag/`.
- `python scripts/run_evals.py retrieval` gates recall@k, MRR and nDCG.

## Fine-Tuning and Model Adaptation

- Adapt in order: prompt, RAG, then fine-tuning; knowledge gaps go to RAG,
  behavior gaps go to fine-tuning.
- Prefer parameter-efficient methods (LoRA/QLoRA), preference tuning and
  distillation over full fine-tuning.
- Dataset engineering is the work: dedup, leakage-free splits, PII removal,
  human-scored examples and a data card.
- Release only against a measured baseline, with no safety regression, human
  approval and rollback to the base model.

Conceptual references without copied text:

- *AI Engineering*, by Chip Huyen: when to finetune versus prompt or retrieve,
  dataset engineering and evaluation-driven adaptation.
- *LLM Engineer's Handbook*, by Paul Iusztin and Maxime Labonne: supervised
  fine-tuning, preference alignment and parameter-efficient training.
- *Build a Large Language Model (From Scratch)*, by Sebastian Raschka:
  fine-tuning for classification and instruction following and how to evaluate it.

SYNAPSE application:

- `config/fine_tuning_policy.json` and `docs/specifications/fine_tuning.md`.
- `scripts/prepare_fine_tuning_dataset.py` prepares data without training;
  `automatic_weight_updates` stays false.

## Harness Engineering

- The harness is everything around the model: context map, tools and
  permissions, loop budgets and stop conditions, verification, traces and
  feedback.
- Prove agent behavior with repeated trials: pass@k for capability, pass^k for
  reliability.
- Enforce important rules mechanically with tests and validators, not prose.

Conceptual references without copied text:

- *Building LLMs for Production*, by Louis-Francois Bouchard and Louie Peters: reliability, monitoring,
  guardrails and fallbacks around model calls.
- *Building Applications with AI Agents*, by Michael Albada: agent evaluation
  and improvement loops.
- *Cybernetics*, by Norbert Wiener: feedback signals and control loops with
  human intervention thresholds.

SYNAPSE application:

- `config/harness_engineering_policy.json` and
  `docs/specifications/harness_engineering.md`.
- `scripts/audit_harness.py` and `scripts/synapse_lib/harness_service.py`;
  generated projects ship `tests/test_harness_contract.py`.
