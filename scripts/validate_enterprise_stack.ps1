$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Errors = New-Object System.Collections.Generic.List[string]

function Require-Path {
    param([string]$Path)
    if (!(Test-Path $Path)) {
        $Errors.Add("Arquivo ou pasta ausente: $Path")
    }
}

Require-Path ".mcp.json"
Require-Path "config\runtime_manifest.json"
Require-Path "config\ai_ml_enterprise_spec.json"
Require-Path "config\ai_framework_selection.json"
Require-Path "config\cost_optimization_policy.json"
Require-Path "config\model_providers.json"
Require-Path "config\universes.json"
Require-Path "scripts\synapse_lib\universes.py"
Require-Path "config\data_sources_policy.json"
Require-Path "scripts\synapse_lib\connectors\connector.py"
Require-Path "scripts\synapse_data.py"
Require-Path "templates\data_access\data_sources.example.json"
Require-Path "docs\specifications\data_access.md"
Require-Path "config\data_quality_policy.json"
Require-Path "scripts\synapse_lib\data_quality\profiler.py"
Require-Path "scripts\synapse_lib\data_quality\structure.py"
Require-Path "evals\data_quality_cases.jsonl"
Require-Path "docs\specifications\data_quality.md"
Require-Path "config\qa_policy.json"
Require-Path "scripts\synapse_lib\qa\workspace.py"
Require-Path "scripts\synapse_qa.py"
Require-Path "evals\ml_qa_cases.jsonl"
Require-Path "docs\specifications\qa.md"
Require-Path "ruff.toml"
Require-Path "config\data_layers_policy.json"
Require-Path "scripts\synapse_lib\data_layers\store.py"
Require-Path "evals\data_layers_cases.jsonl"
Require-Path "docs\specifications\data_layers.md"
Require-Path "config\analytics_policy.json"
Require-Path "scripts\synapse_lib\analytics\service.py"
Require-Path "scripts\synapse_analytics.py"
Require-Path "templates\analytics\kpis.example.json"
Require-Path "evals\analytics_cases.jsonl"
Require-Path "docs\specifications\analytics.md"
Require-Path "config\ml_policy.json"
Require-Path "scripts\synapse_lib\ml_workflow\service.py"
Require-Path "scripts\synapse_lib\ml_workflow\unsupervised.py"
Require-Path "scripts\synapse_lib\ml_workflow\unsupervised_project.py"
Require-Path "scripts\synapse_lib\ml_workflow\association.py"
Require-Path "scripts\synapse_lib\ml_workflow\association_project.py"
Require-Path "scripts\synapse_lib\analytics\ml_segments.py"
Require-Path "scripts\synapse_lib\analytics\drafts.py"
Require-Path "scripts\synapse_lib\analytics\approved_numbers.py"
Require-Path "evals\number_questions.jsonl"
Require-Path "scripts\synapse_lib\analytics\number_dialog.py"
Require-Path "evals\number_conversations.jsonl"
Require-Path "scripts\synapse_ml.py"
Require-Path "docs\specifications\ml_workflow.md"
Require-Path "config\rag_policy.json"
Require-Path "scripts\synapse_lib\knowledge_base\service.py"
Require-Path "scripts\synapse_rag.py"
Require-Path "scripts\synapse_lib\knowledge_base\strategies.py"
Require-Path "scripts\synapse_lib\knowledge_base\answer_eval.py"
Require-Path "requirements-llm.txt"
Require-Path "scripts\synapse_lib\knowledge_base\media.py"
Require-Path "requirements-multimodal.txt"
Require-Path "scripts\synapse_lib\agent_readiness.py"
Require-Path "scripts\synapse_agents.py"
Require-Path "docs\specifications\rag_knowledge_base.md"
Require-Path "config\chatbot_policy.json"
Require-Path "scripts\synapse_lib\chatbot\engine.py"
Require-Path "scripts\synapse_lib\chatbot\calibration.py"
Require-Path "scripts\synapse_chatbot.py"
Require-Path "docs\specifications\chatbot_workflow.md"
Require-Path "scripts\synapse_lib\crews\chatbot.py"
Require-Path "config\solution_recommendation_policy.json"
Require-Path "scripts\synapse_lib\recommendation\advisor.py"
Require-Path "evals\recommendation_cases.jsonl"
Require-Path "docs\specifications\solution_recommendation.md"
Require-Path "config\operations_policy.json"
Require-Path "scripts\synapse_lib\operations\monitor.py"
Require-Path "scripts\synapse_ops.py"
Require-Path "templates\operations\operations.example.json"
Require-Path "evals\operations_cases.jsonl"
Require-Path "docs\specifications\operations.md"
Require-Path "config\data_engineering_policy.json"
Require-Path "scripts\synapse_lib\data_engineering\build.py"
Require-Path "scripts\synapse_lib\data_engineering\gates.py"
Require-Path "scripts\synapse_lib\data_engineering\guard.py"
Require-Path "scripts\synapse_lib\data_engineering\dialects.py"
Require-Path "scripts\synapse_lib\data_engineering\gold.py"
Require-Path "scripts\synapse_lib\data_engineering\serving.py"
Require-Path "scripts\synapse_lib\data_engineering\customer_summary.py"
Require-Path "scripts\synapse_lib\column_names.py"
Require-Path "scripts\synapse_lib\data_engineering\period_summary.py"
Require-Path "scripts\synapse_lib\data_engineering\month_summary.py"
Require-Path "scripts\synapse_lib\ml_workflow\forecasting.py"
Require-Path "scripts\synapse_lib\ml_workflow\forecasting_project.py"
Require-Path "scripts\synapse_lib\ml_workflow\forecast_tracking.py"
Require-Path "scripts\synapse_lib\operations\forecast_followup.py"
Require-Path "scripts\synapse_lib\data_engineering\vault.py"
Require-Path "scripts\synapse_lib\data_engineering\modeling.py"
Require-Path "scripts\synapse_lib\data_engineering\lake.py"
Require-Path "scripts\synapse_lib\data_engineering\doctor.py"
Require-Path "scripts\synapse_lib\data_engineering\incremental.py"
Require-Path "scripts\synapse_lib\data_engineering\stream.py"
Require-Path "evals\incremental_cases.jsonl"
Require-Path "scripts\synapse_lib\module_wiring.py"
Require-Path "docs\specifications\solution_modules.md"
Require-Path "tests\test_solution_modules.py"
Require-Path "config\demo_policy.json"
Require-Path "docs\specifications\demo.md"
Require-Path "scripts\synapse_demo.py"
Require-Path "scripts\synapse_kickoff.py"
Require-Path "scripts\synapse_lib\demo\journey.py"
Require-Path "templates\business\kickoff_questionnaire.md"
Require-Path "tests\test_demo.py"
Require-Path "config\crews_policy.json"
Require-Path "docs\specifications\agent_crews.md"
Require-Path "scripts\synapse_crew.py"
Require-Path "scripts\synapse_lib\crews\coordinator.py"
Require-Path "scripts\synapse_lib\crews\data_engineering.py"
Require-Path "scripts\synapse_lib\crews\analytics.py"
Require-Path "scripts\synapse_lib\crews\ml.py"
Require-Path "scripts\synapse_lib\crews\ai.py"
Require-Path "scripts\synapse_lib\crews\claude_agents.py"
Require-Path "tests\test_agent_crews.py"
Require-Path "requirements-lake.txt"
Require-Path "evals\lakehouse_cases.jsonl"
Require-Path "scripts\synapse_de.py"
Require-Path "templates\data_engineering\data_targets.example.json"
Require-Path "templates\data_engineering\data_model.example.json"
Require-Path "evals\data_engineering_cases.jsonl"
Require-Path "docs\specifications\agentic_data_engineering.md"
Require-Path "datasets\README.md"
Require-Path "config\context_policy.json"
Require-Path "config\roles.json"
Require-Path "config\agent_blueprint_contract.json"
Require-Path "config\agent_improvement_loop.json"
Require-Path "docs\radar\README.md"
Require-Path "docs\architecture\continual-learning.md"
Require-Path "rag\README.md"
Require-Path "vector_db\README.md"
Require-Path "playbooks\README.md"
Require-Path "prompts\README.md"
Require-Path "evals\quality_gates.yaml"
Require-Path "llm_ops\observability.yaml"
Require-Path "ml_systems\data_contract.yaml"
Require-Path "rag_pipelines\pipeline.yaml"
Require-Path "guardrails\policy.yaml"
Require-Path "docs\books\implementation_map.md"
Require-Path "scripts\diagnose_project.ps1"
Require-Path "scripts\context_filter.py"
Require-Path "scripts\market_radar.py"
Require-Path "scripts\synapse_lib\business_solution_analyzer.py"
Require-Path "scripts\synapse_lib\eval_service.py"
Require-Path "scripts\synapse_lib\peer_messaging_service.py"
Require-Path ".codex\config.toml"
Require-Path "scripts\codex_data_treatment_dialog.ps1"
Require-Path "scripts\import_project_file.ps1"
Require-Path "scripts\treat_dataset.py"
Require-Path "prompts\master_data_treatment.md"
Require-Path "prompts\codex_data_treatment_dialog.md"
Require-Path "config\data_treatment_policy.json"
Require-Path "config\workflows\synapse\new-ai-project.json"
Require-Path "config\workflows\synapse\rag-build.json"
Require-Path "config\workflows\synapse\ml-release.json"
Require-Path "config\rag_scalability_policy.json"
Require-Path "config\knowledge_graph_policy.json"
Require-Path "config\fine_tuning_policy.json"
Require-Path "config\harness_engineering_policy.json"
Require-Path "docs\specifications\scalable_rag_vector_db.md"
Require-Path "docs\specifications\knowledge_graph_graphrag.md"
Require-Path "docs\specifications\fine_tuning.md"
Require-Path "docs\specifications\harness_engineering.md"
Require-Path "scripts\synapse_lib\vector_store.py"
Require-Path "scripts\synapse_lib\rag_retrieval.py"
Require-Path "scripts\synapse_lib\rag_scalability.py"
Require-Path "scripts\synapse_lib\knowledge_strategy.py"
Require-Path "scripts\synapse_lib\knowledge_graph.py"
Require-Path "evals\graph_cases.jsonl"
Require-Path "templates\knowledge_graph\graph_schema.yaml"
Require-Path "scripts\synapse_lib\fine_tuning_service.py"
Require-Path "scripts\synapse_lib\fine_tuning_release.py"
Require-Path "scripts\synapse_lib\mcp_gateway.py"
Require-Path "scripts\synapse_lib\llm_gateway.py"
Require-Path "scripts\synapse_lib\guardrails_runtime.py"
Require-Path "scripts\synapse_lib\improvement_loop.py"
Require-Path "scripts\synapse_lib\measured_evals.py"
Require-Path "config\cicd_policy.json"
Require-Path "scripts\synapse_lib\cicd.py"
Require-Path "scripts\synapse_lib\dependency_audit.py"
Require-Path "scripts\synapse_lib\drift.py"
Require-Path "scripts\synapse_ci.py"
Require-Path "docs\specifications\cicd_local.md"
Require-Path "templates\agents\langgraph_state_machine.py"
Require-Path "templates\backend\fastapi_service.py"
Require-Path "templates\mcp\server.py"
Require-Path "evals\fine_tuning_cases.jsonl"
Require-Path "scripts\synapse_lib\harness_service.py"
Require-Path "scripts\synapse_lib\agent_harness.py"
Require-Path "scripts\synapse_lib\tool_output.py"
Require-Path "scripts\synapse_lib\data_engineering\structure_watch.py"
Require-Path "config\tool_registry.json"
Require-Path "evals\retrieval_cases.jsonl"
Require-Path "evals\tool_workflow_cases.jsonl"
Require-Path "templates\rag\rag_pipeline.py"
Require-Path "templates\rag\vector_db_adapter.py"
Require-Path "config\workflows\synapse\agent-build.json"
Require-Path "config\solution_agents.json"
Require-Path "scripts\synapse_lib\solution_agents.py"
Require-Path "scripts\scaffold_solution_agents.py"
Require-Path "scripts\synapse_lib\business_transformation.py"
Require-Path "scripts\run_business_transformation.py"
Require-Path "evals\business_transformation_cases.jsonl"
Require-Path "templates\business\transformation_brief.json"
Require-Path "config\book_registry.json"
Require-Path "scripts\sync_book_registry.py"
Require-Path "config\agentic_architectural_patterns.json"
Require-Path "config\business_solution_catalog.json"
Require-Path "config\business_transformation.json"
Require-Path "config\llm_solution_factory_policy.json"
Require-Path "config\ml_foundations_policy.json"
Require-Path "config\voice_agent_quality_gates.json"
Require-Path "scripts\analyze_business_solution.py"
Require-Path "scripts\audit_harness.py"
Require-Path "scripts\prepare_fine_tuning_dataset.py"
Require-Path "scripts\run_evals.py"
Require-Path "scripts\synapse_peers_mcp.py"
Require-Path "scripts\synapse_lib\model_service.py"
Require-Path "scripts\synapse_lib\ai_framework_selector.py"
Require-Path "scripts\synapse_lib\text_utils.py"

python -m compileall scripts tests | Out-Host
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Falha na compilacao Python")
}

python -c "import json; from pathlib import Path; m=json.loads(Path('config/runtime_manifest.json').read_text(encoding='utf-8-sig')); assert 'swarm' not in m and 'agentic_mesh' not in m and 'generated_project_swarm_strategy' not in m; g=m['agent_governance']; assert g['enabled'] is True; assert g['governance_policy_file']=='config/harness_engineering_policy.json'; assert g['roles_file']=='config/roles.json'; assert g['agent_blueprint_contract_file']=='config/agent_blueprint_contract.json'; assert g['improvement_loop_file']=='config/agent_improvement_loop.json'; assert m['cost_optimization']['enabled'] is True; assert m['cost_optimization']['policy_file']=='config/cost_optimization_policy.json'; assert m['memory']['enabled'] is True; assert m['memory']['runtime_file']=='memory/project_memory.runtime.json'; assert 'required_agents' not in m['validation'] and 'specialist_agents' not in m['validation']; assert len(m['validation']['required_practice_paths'])>=14; c=m['continual_learning']; assert c['enabled'] is True; assert c['automatic_weight_updates'] is False; assert c['promotion_requires_evals_and_human_approval'] is True; print('runtime_manifest_ok')" | Out-Host
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Falha no contrato do runtime manifest")
}

python -c "from pathlib import Path; import json; m=json.loads(Path('config/runtime_manifest.json').read_text(encoding='utf-8-sig')); missing=[p for p in m['validation']['required_practice_paths'] if not Path(p).exists()]; assert not missing, missing; print('practice_paths_ok')" | Out-Host
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Falha na validacao dos artefatos inspirados nos livros")
}

python -c "import json; from pathlib import Path; spec=json.loads(Path('config/ai_ml_enterprise_spec.json').read_text(encoding='utf-8-sig')); e=spec['execution_policy']; assert e['data_treatment_required_for_all_universes'] is True; assert e['cost_aware_orchestration_required'] is True; assert not [k for k in e if 'agent_count' in k or 'swarm' in k or 'ruflo' in k], e; assert spec['multi_agent_systems']['default']=='single_agent_first'; assert spec['sdd']['required_outputs']; assert 'multi_query_retrieval' in spec['rag_advanced']['strategies']; assert 'drift_monitoring' in spec['ml_systems']['required_design_fields']; assert 'autogen' in spec['ai_framework_selection']['required_frameworks']; print('enterprise_ai_ml_spec_ok')" | Out-Host
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Falha no contrato enterprise IA/ML")
}

python -c "from scripts.synapse_lib.ai_framework_selector import AiFrameworkSelector; s=AiFrameworkSelector(); ids=[f['id'] for f in s.list_frameworks()]; required=['langgraph','llamaindex','haystack','openai-agents-sdk','pydantic-ai','crewai','autogen','microsoft-agent-framework-semantic-kernel','dify','flowise','ragflow','r2r','mcp-sdks','swarms']; assert ids==required, ids; r=s.select('criar agentes com RAG, MCP, documentos e tool calling', 'hybrid'); assert r['active'] is True; assert 'mcp-sdks' in r['recommended_framework_ids']; assert r['rag_blueprint']['candidate_frameworks']; print('ai_framework_selection_ok')" | Out-Host
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Falha no contrato de selecao de frameworks IA")
}

foreach ($WorkflowFile in Get-ChildItem config\workflows\synapse -Filter *.json) {
    python -m json.tool $WorkflowFile.FullName | Out-Null
    if ($LASTEXITCODE -ne 0) { $Errors.Add("JSON invalido: $($WorkflowFile.Name)") }
}

python -c "import json; from pathlib import Path; roles={r['id'] for r in json.loads(Path('config/roles.json').read_text(encoding='utf-8'))['roles']}; bad={w.name: [s.get('role') for s in json.loads(w.read_text(encoding='utf-8-sig'))['steps'] if s.get('role') not in roles] for w in Path('config/workflows/synapse').glob('*.json')}; bad={k: v for k, v in bad.items() if v}; assert not bad, bad; removed=['config/agent_fleets.json','config/agent_trust_framework.json','agents/definitions/enterprise_agents.yaml']; assert not [p for p in removed if Path(p).exists()], removed; print('workflow_roles_ok')" | Out-Host
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Workflows devem usar apenas papeis de config/roles.json, sem swarm/fleets/trust framework")
}
python -c "import json; from pathlib import Path; load=lambda p: json.loads(Path(p).read_text(encoding='utf-8-sig')); cost=load('config/cost_optimization_policy.json'); assert 'ruflo' not in cost and 'activation_profiles' not in cost; assert not [n for n, p in cost['request_profiles'].items() if 'active_agent_limit' in p], cost['request_profiles']; ft=load('config/fine_tuning_policy.json'); assert ft['provider_rules']['automatic_weight_updates'] is False; assert ft['release_gates']['human_approval_required'] is True; h=load('config/harness_engineering_policy.json'); assert h['eval_harness']['reliability_gate_pass_hat_k_min']>0; assert h['governance']['autonomy_matrix']['requires_human_approval']; missing=[t for tech in load('config/ai_framework_selection.json')['technology_catalog'] for t in tech.get('templates', []) if not Path(t).exists()]; assert not missing, missing; print('ai_engineering_extensions_ok')" | Out-Host
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Falha na coerencia de custo, fine-tuning, harness ou templates")
}

python scripts\scaffold_solution_agents.py --validate-only | Out-Host
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Blueprints de config/solution_agents.json violam o agent blueprint contract")
}

python scripts\run_business_transformation.py --cases evals\business_transformation_cases.jsonl | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Casos de transformacao empresarial (risco, autonomia, aprovacao) nao passaram")
}

python scripts\sync_book_registry.py --check | Out-Host
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Registro de livros fora de sincronia: rode python scripts/sync_book_registry.py")
}

python scripts\run_evals.py retrieval | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gates de retrieval hibrido (evals/retrieval_cases.jsonl) nao passaram")
}

python scripts\run_evals.py graph | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gates de knowledge graph (evals/graph_cases.jsonl) nao passaram")
}

python scripts\run_evals.py agent | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gate pass^k do harness de agentes (evals/tool_workflow_cases.jsonl) nao passou")
}

python scripts\run_evals.py fine_tuning | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gate de release de fine-tuning (evals/fine_tuning_cases.jsonl) nao passou")
}

python scripts\synapse_data.py engines | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Conectores de dados indisponiveis (scripts/synapse_data.py)")
}

python scripts\run_evals.py data_quality | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gate de QA de dados (evals/data_quality_cases.jsonl) nao passou")
}

python scripts\run_evals.py ml_qa | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gate de QA de ML (evals/ml_qa_cases.jsonl) nao passou")
}

python scripts\run_evals.py data_layers | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gate de camadas de dados (evals/data_layers_cases.jsonl) nao passou")
}

python scripts\run_evals.py recommendation | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gate de recomendacao por dados (evals/recommendation_cases.jsonl) nao passou")
}

python scripts\run_evals.py data_engineering | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gate de engenharia de dados agentica (evals/data_engineering_cases.jsonl) nao passou")
}

python scripts\run_evals.py incremental | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gate de carga incremental (evals/incremental_cases.jsonl) nao passou")
}

python scripts\run_evals.py lakehouse | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gate do lakehouse (evals/lakehouse_cases.jsonl) nao passou")
}

python scripts\run_evals.py operations | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gate de operacao continua (evals/operations_cases.jsonl) nao passou")
}

python scripts\run_evals.py analytics | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Gate de analise e visualizacao (evals/analytics_cases.jsonl) nao passou")
}

python scripts\synapse_ci.py plan | Out-Null
if ($LASTEXITCODE -ne 0) {
    $Errors.Add("Plano de CI/CD local invalido (config/cicd_policy.json)")
}

foreach ($MeasuredMode in @("voice", "agentic_coding")) {
    python scripts\run_evals.py $MeasuredMode | Out-Null
    if ($LASTEXITCODE -ne 0) {
        $Errors.Add("Contrato de eval $MeasuredMode invalido")
    }
}

if ($Errors.Count -gt 0) {
    Write-Host "Validacao falhou:" -ForegroundColor Red
    $Errors | ForEach-Object { Write-Host " - $_" -ForegroundColor Red }
    exit 1
}

Write-Host "enterprise_stack_ok" -ForegroundColor Green
