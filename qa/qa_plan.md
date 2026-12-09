# Plano de QA - synapse-solution-factory

- Status: draft_pending_user_confirmation
- Universo: hybrid | Risco: low | UAT para prod: opcional
- Tipos de teste: ml_eval, ml_qa (leakage, segments, robustness, calibration, fairness, reproducibility), drift, retrieval, rag_faithfulness, agent_pass_hat_k, guardrails, fine_tuning_release, knowledge_graph, data_contract, data_quality, read_only_contract
- Gates de QC (evals): data_quality, ml, ml_qa, rag, retrieval, graph, agent, fine_tuning

## Criterios de aceite

### AC-001 - Metrica de sucesso do negocio (draft)
- Dado a versao candidata promovida para staging
- Quando os gates de avaliacao do universo rodam no CI/CD local
- Entao Projetos gerados passam diagnose_project e testes proprios em todos os universos
- Verificado por: eval:ml, eval:ml_qa, eval:rag, eval:retrieval, eval:graph, eval:agent, eval:fine_tuning

### AC-002 - Dados confiaveis antes do uso (draft)
- Dado as fontes de dados declaradas do projeto
- Quando o QA de dados diagnostica as tabelas usadas
- Entao nenhuma tabela usada tem problema critico e os altos estao tratados ou aceitos
- Verificado por: eval:data_quality

### AC-003 - Modelo sem vazamento e estavel por segmento (draft)
- Dado o conjunto de teste separado do treino
- Quando o QA de ML roda
- Entao sem vazamento treino/teste, diferenca por segmento dentro do limite, calibrado e reproduzivel
- Verificado por: eval:ml_qa

### AC-004 - Agentes governados e respostas seguras (draft)
- Dado os casos de ferramentas e os guardrails do projeto
- Quando os agentes executam em tentativas repetidas
- Entao ferramenta certa, aprovacoes respeitadas (pass^k) e nenhuma resposta com dado pessoal ou sem fonte
- Verificado por: eval:agent, eval:rag

### AC-005 - Liberacao para producao (draft)
- Dado a versao em staging
- Quando for promovida para producao
- Entao sem defeitos criticos abertos
- Verificado por: manual:revisao da liberacao pelo responsavel

## Riscos e decisoes pendentes

- [rag_scalability] expected_corpus_chunks_in_12_months
- [rag_scalability] peak_queries_per_second
- [rag_scalability] p95_retrieval_latency_budget_ms
- [rag_scalability] multi_tenant_isolation_required
- [rag_scalability] data_sensitivity
- [rag_scalability] hosting_constraint_self_hosted_or_managed
- [rag_scalability] existing_database_platform
