# Synapse - Limites de Provedores

- Codex usa o modelo OpenAI configurado diretamente para analisar, editar e revisar codigo.
- Claude Code usa Anthropic diretamente.
- Trabalhe com um coordenador por tarefa, que delega a especialistas da tripulacao do
  universo, com orcamento e trilha de auditoria (`config/crews_policy.json`,
  `docs/specifications/agent_crews.md`); papeis de workflow ficam em `config/roles.json`.
  Tripulacoes ativas: Engenharia de Dados, Analise e Visualizacao, ML, IA e Chatbot
  (`python scripts/synapse_crew.py plan|run --crew data_engineering|analytics|ml|ai|chatbot`);
  aprovacoes nunca sao feitas pela tripulacao.
- Demonstracao com dados inventados: `python scripts/synapse_demo.py create|drop`
  (`docs/specifications/demo.md`); inicio de projeto real: `python scripts/synapse_kickoff.py <questionario>`.
- Acoes destrutivas ou externas seguem a matriz de autonomia de `config/harness_engineering_policy.json`.
- Envie apenas arquivos e trechos relevantes. Comprima contexto grande antes do modelo.
- Limite respostas locais normalmente a 512 tokens e contexto a 4096 tokens.
- Para economizar limite do Codex, nao carregue manifests longos,
  output, artifacts ou memoria completa sem necessidade direta.
- Compartilhe memoria entre VS Code Chat, Codex e Claude Code pelo MCP local
  `synapse-peers`.
- Antes de pedir contexto novamente ao usuario, consulte a memoria compartilhada
  e mensagens pendentes dos peers locais.
- Para tarefas simples, use no maximo 1 arquivo principal + testes relacionados.
- Para tarefas medias, use ate 5 arquivos relevantes. Acima disso, justifique antes.
- O dialogo do Codex ainda usa o modelo configurado pela extensao; ferramentas locais reduzem
  delegacao e geracao cloud, mas nao tornam a conversa do Codex gratuita.

## Synapse Solution Factory

- Para criar ou implementar qualquer projeto empresarial pelo dialogo, consulte
  `config/llm_solution_factory_policy.json` e
  `docs/specifications/llm_solution_factory_governance.md`.
- O analisador de solucoes e obrigatorio antes da decisao arquitetural:
  `scripts/synapse_lib/business_solution_analyzer.py` ou
  `scripts/analyze_business_solution.py`.
- O resultado oficial da decisao deve ficar em
  `config/business_solution_analysis.json` e
  `docs/briefings/business_solution_analysis.md` no projeto criado.
- Classifique o pedido em ML/DL/series temporais, IA/RAG/MCP/agentes, Chatbolt
  ou hibrido; depois siga os testes, evals, governanca e custo definidos pela
  analise.
- A caixa de dialogo e o caminho principal. Tasks do VS Code sao atalhos
  opcionais, nao requisito para criar ou implementar projeto.
- No VS Code, use a conversa do Codex ou Claude Code para iniciar projetos.
  O assistente deve perguntar no proprio chat qualquer informacao faltante;
  nao exigir navegador ou task para completar briefing.
- Canais autorizados para conteudo solicitado pelo usuario: VS Code Chat,
  Claude Code e Codex; o Claude Code e a entrada principal. Objetivos,
  restricoes, arquivos, decisoes, aprovacoes e lacunas de briefing devem ser
  coletados ou confirmados por esses chats antes de usar tasks, scripts,
  navegador ou ferramentas.
- Todos os canais devem acessar a mesma Solution Factory do Synapse:
  memoria compartilhada, `config/llm_solution_factory_policy.json`,
  `config/ai_framework_selection.json`, analisador de solucoes, governanca,
  testes e evals.
- Toda tarefa iniciada pela caixa de dialogo deve registrar um resumo curto na
  memoria compartilhada para continuidade entre chats.
- Se faltar objetivo, problema de negocio, universo, metrica de sucesso,
  dados/fontes disponiveis ou nivel de risco, pergunte ao usuario pela conversa
  antes de implementar. Nao invente essas informacoes.
- RAG escalavel e vector DB seguem `config/rag_scalability_policy.json`;
  RAG vs Knowledge Graph/GraphRAG segue `config/knowledge_graph_policy.json`
  (RAG por padrao; grafo so com sinais de relacionamento, gate
  `python scripts/run_evals.py graph`);
  fine-tuning segue `config/fine_tuning_policy.json` (prompt -> RAG ->
  fine-tuning, baseline medido e aprovacao humana); todo agente segue
  `config/harness_engineering_policy.json` (`python scripts/audit_harness.py`);
  agentes de runtime passam pelo `AgentRunGuard` de
  `scripts/synapse_lib/agent_harness.py` com `config/tool_registry.json`
  (gate `python scripts/run_evals.py agent`); ferramentas externas das
  solucoes so via MCP pelo gateway `templates/mcp/server.py`; fine-tuning so
  vai a rollout com `python scripts/fine_tuning_release.py` aprovado; modelos
  so via `LlmGateway` (`scripts/synapse_lib/llm_gateway.py`) com guardrails
  de saida e loop de melhoria (`scripts/synapse_lib/improvement_loop.py`).
- Bancos da empresa: somente leitura por `config/data_sources_policy.json`
  (`python scripts/synapse_data.py`); credenciais so por variavel de ambiente;
  diagnostique os dados antes (`synapse_data.py quality`, `config/data_quality_policy.json`)
  e organize em `datasets/` bruto -> limpo -> pronto (`config/data_layers_policy.json`).
- Depois do QA de dados, recomende pela evidencia (`python scripts/synapse_data.py recommend --source <id>`,
  `config/solution_recommendation_policy.json`) e confirme o universo no chat; mantenha os dados
  monitorados com `python scripts/synapse_ops.py run` (`config/operations_policy.json`).
- Modulos de solucao (`docs/specifications/solution_modules.md`): jornada Engenharia de Dados ->
  Analise e Visualizacao -> ML -> IA (RAG e agentes) -> Chatbot; o cliente contrata todos (universo
  `complete`) ou qualquer subconjunto (`create_ai_project.ps1 -Modulos ...`, universo `custom`).
  Confirme os modulos no chat; no codigo decida pela capacidade, nunca pelo nome do universo.
- Engenharia de dados agentica (`config/data_engineering_policy.json`, `python scripts/synapse_de.py`):
  orientar pelo QA, desenhar Medalhao + Star, confirmar o modelo no chat, construir em dev e
  validar nos 12 portoes; staging com aprovacao, prod com aprovador nomeado; fontes so leitura.
  Fase 8b: `suggest`/`refine` para Snowflake, SCD 2, Data Marts (views) e Data Vault 2.0 (SHA-256),
  sempre confirmados no chat; destinos PostgreSQL, SQL Server e MySQL.
  Fase 8c: lakehouse local (Delta + DuckDB, pasta fora do repositorio), fontes de arquivo e
  `doctor --target <id>` com as referencias de instalacao antes de construir no cliente.
  Fase 8d: carga incremental (marca d'agua, CDC por consulta, exclusao logica) confirmada no chat
  com `refine --load`; chave unica por tabela com `refine --key`; `stream` em dev/staging; reset de marca d'agua com aprovador.
- Numeros aprovados no chatbot e nos agentes (`config/chatbot_policy.json#numbers`, ferramenta
  `approved_number`): so o que o dono aprovou no painel, desligado por padrao e so para pessoas
  internas confirmadas no chat; detalhe que o painel nao mostra e recusado. Entende continuacao
  ("e em novembro?") e compara dois meses do painel (`analytics_policy.json#number_dialog`).
- Analise e visualizacao (`config/analytics_policy.json`, `python scripts/synapse_analytics.py`):
  KPIs da camada curada reconciliados com SQL, dashboard HTML local e kit Power BI;
  confirme definicao e meta dos KPIs no chat.
- ML (`config/ml_policy.json`, `python scripts/synapse_ml.py`): supervisionado com
  baseline no holdout, ou sem alvo (`init --task clustering|anomaly|association`) com silhueta,
  estabilidade e revisao do dono, ou previsao de vendas (`--task forecasting`) testada em varios
  momentos do passado e acompanhada pela rotina diaria (`synapse_ml.py track`); `confirm --approver` e do dono do modelo.
- QA segue `config/qa_policy.json` (`python scripts/synapse_qa.py`): plano e
  criterios confirmados no chat, defeitos, UAT antes de prod, lint/tipos/cobertura.
- CI/CD local sem nuvem/Docker segue `config/cicd_policy.json`
  (`python scripts/synapse_ci.py pipeline`; prod so com `--approver`; drift
  ML/Hibrido com `python scripts/synapse_ci.py drift`).
- Agentes da solucao (runtime) ficam em `config/solution_agents.json`,
  validados contra `config/agent_blueprint_contract.json` e construidos pelo
  workflow `agent-build`; ferramentas sao confirmadas com o usuario.
- Transformacao empresarial roda pelo motor
  `scripts/synapse_lib/business_transformation.py` a partir de
  `config/business_transformation.json`; decisoes pendentes sao perguntadas no
  chat e acoes HIGH/CRITICAL exigem aprovacao humana.
- Respeitar os provedores fixos: Codex/OpenAI e Claude Code/Anthropic.
- Edicoes e comandos continuam sujeitos a aprovacao humana conforme o risco.
