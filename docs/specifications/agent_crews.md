# Tripulacoes de agentes (Fase 10)

Cada modulo da jornada ganha uma **tripulacao**: um coordenador por tarefa que
delega a especialistas, com orcamento e trilha de auditoria. O objetivo e
facilitar a execucao dos projetos de cada universo pelo Claude Code. Fonte unica: `config/crews_policy.json`.

Ordem: Engenharia de Dados (ativa, piloto) -> Analise e Visualizacao (ativa)
-> ML (ativa) -> IA (RAG e agentes, ativa) -> Chatbot (ativa).

## Regras

- **Um coordenador por tarefa.** Ele le o estado do projeto, delega uma etapa
  por vez ao especialista e entrega um relatorio. Nao ha swarm nem agentes
  rodando sozinhos fora de um pedido.
- **Ferramentas listadas.** Cada especialista so roda os comandos da politica
  (argv fixo de scripts do Synapse, sem shell). A validacao recusa comando livre,
  ferramenta desconhecida e dependencia fora de ordem.
- **Autonomia.** Rodam sozinhos: leitura, rascunho e build em dev. Param e
  mostram o comando para uma pessoa: confirmar modelo, promover, resetar marca
  d'agua, retomar depois de halt e vacuum. Prod continua exigindo o aprovador
  nomeado. A tripulacao nunca aprova por ninguem.
- **Orcamento.** Limite de execucoes de ferramenta, chamadas e tokens de LLM e
  minutos por execucao; acabou o orcamento, a etapa fica "sem orcamento".
- **Halt.** Com `artifacts/data_engineering/HALT` ativo nenhuma ferramenta roda.
- **Auditoria.** Cada execucao grava `artifacts/crews/<run_id>/trace.jsonl`
  (redigido), `report.md` e uma linha em `artifacts/crews/runs.jsonl`.
- **LLM opcional.** Com o SDK `anthropic` e `ANTHROPIC_API_KEY`, cada
  especialista escreve um resumo curto pelo `LlmGateway` (Haiku para tarefas
  simples, Sonnet para modelagem e revisao), so com estatisticas e nomes. Sem
  chave, tudo roda e os resumos sao pulados.
- **Onde roda.** A tripulacao fica no Synapse e executa cada ferramenta dentro
  da pasta do projeto (`--workdir`), com os scripts e configs daquele projeto.
  Os projetos gerados nao carregam a tripulacao.

## Tripulacao de Engenharia de Dados

| Especialista | Faz | Ferramenta | Autonomia |
|---|---|---|---|
| Perfilador | perfila o banco do cliente: qualidade e estrutura | `synapse_data.py quality` | leitura |
| Analista de chaves e granularidade | o que cada linha representa: chaves simples e compostas, historico, chaves repetidas, papel da tabela, dependencias entre colunas | le o relatorio de QA | leitura |
| Analista de relacionamentos | relacionamentos conferidos nos valores, cardinalidade, orfaos, nomes que enganam | le o relatorio de QA | leitura |
| Arquiteto de plataforma | padrao e plataforma (DW ou lakehouse) com evidencia | `synapse_de.py advise` | leitura |
| Modelador dimensional | fatos, medidas, dimensoes, grao, marts, vault | `synapse_de.py design` / `suggest` | rascunho |
| Engenheiro de carga e jobs | propostas de carga (full, marca d'agua, CDC) e comando do agendador | `synapse_de.py schedule` | leitura |
| Aprovacao do modelo | ponto de controle humano | `synapse_de.py confirm` | aprovacao |
| Construtor | build em dev pelo guard de DDL e 12 portoes | `synapse_de.py build` | build em dev |
| Publicador para analise | leva a Gold aprovada para `datasets/curated` e confere com o DW | `synapse_de.py serve` | build em dev |
| Revisor | portoes, rejeicoes, QA critico; prepara staging | `synapse_de.py status` / `promote` | leitura / aprovacao |

## Tripulacao de Analise e Visualizacao

| Especialista | Faz | Ferramenta | Autonomia |
|---|---|---|---|
| Curador de dados | confere a camada curada (versoes, linhas, atualidade) | `synapse_data.py datasets` | leitura |
| Analista de KPIs | rascunha `kpis.json` e `dashboard.json`; definicao, dataset e meta de cada KPI | `synapse_analytics.py init` | rascunho |
| Engenheiro de metricas | calcula e reconcilia cada KPI com SQL; atualidade | `synapse_analytics.py validate` | leitura |
| Designer de visualizacao | revisa graficos pelas regras de Wilke/Knaflic | le a validacao | leitura |
| Aprovacao dos KPIs e do painel | ponto de controle do dono do negocio | `synapse_analytics.py confirm` | aprovacao |
| Construtor do painel | painel HTML local e autocontido; refeito, com a validacao, depois de cada carga nova | `synapse_analytics.py dashboard` | rascunho |
| Especialista Power BI | kit Power BI (dados, modelo, DAX, valores esperados) | `synapse_analytics.py powerbi` | rascunho |
| Revisor | confere validacao, aprovacao e entregas; prepara o UAT | le os artefatos | leitura |

A aprovacao fica presa ao hash de `kpis.json` + `dashboard.json`: se alguem
editar um KPI ou grafico depois, a tripulacao valida de novo e volta a pedir a
aprovacao. Sem dados curados, o curador explica o caminho
`synapse_data.py extract -> clean -> curate`.

## Tripulacao de ML

| Especialista | Faz | Ferramenta | Autonomia |
|---|---|---|---|
| Curador de dados | confere o dataset curado do modelo | `synapse_data.py datasets` | leitura |
| Enquadrador do problema | rascunha `ml/model_spec.json` (tipo, alvo, features, metrica, divisao) | `synapse_ml.py init --dataset --label` | rascunho |
| Auditor de features | ids, tempo e sensiveis fora das features; vazamento do alvo | le a especificacao | leitura |
| Treinador | baseline e candidatos no holdout | `synapse_ml.py train` | build em dev |
| Validador (QA de ML) | vazamento, segmentos, justica, calibracao, robustez, reprodutibilidade | le a avaliacao | leitura |
| Aprovacao do modelo | ponto de controle do dono do modelo; registra o modelo | `synapse_ml.py confirm` | aprovacao |
| Documentador | model card | `synapse_ml.py card` | rascunho |
| Monitor de drift | referencia de drift e comando do PSI | `synapse_ml.py monitor` | rascunho |
| Publicador do resultado | segmentos, anomalias, regras ou previsao aprovados na camada curada; rascunha os KPIs quando ha Analise (modelo com alvo nao publica tabela) | `synapse_ml.py export` | rascunho |
| Revisor | prepara sombra, promocao pelo CI/CD e UAT | le os artefatos | leitura |

Parametros: `--dataset <curado> --label <alvo>` na primeira execucao (depois a
especificacao guarda os dois). A aprovacao fica presa ao hash da especificacao e
a versao do dataset curado.

## Tripulacao de IA (RAG e agentes)

Segue os parametros dos livros base gravados em `rag_scalability_policy.json`,
`evals/quality_gates.yaml`, `agent_blueprint_contract.json` e
`harness_engineering_policy.json` (lidos em tempo de execucao).

| Especialista | Faz | Ferramenta | Autonomia |
|---|---|---|---|
| Curador do conhecimento | `knowledge/` e rascunho `rag/rag_spec.json`; documentos suportados e ignorados | `synapse_rag.py init` | rascunho |
| Arquiteto de RAG | chunking 800/120, hibrido 50+50, RRF 60, top 6, ACL antes do ranking; arquiteturas ligadas (escada de RAG); decisoes de escala | le as politicas | leitura |
| Indexador | versao do indice, PII mascarada, vetores reaproveitados | `synapse_rag.py index` | build em dev |
| Redator de perguntas | rascunho das perguntas de referencia | `synapse_rag.py questions` | rascunho |
| Avaliador de recuperacao | recall@6 >= 0,85, MRR, nDCG, precisao, acesso, latencia; recomenda o proximo degrau da escada de RAG | `synapse_rag.py evaluate` | leitura |
| Aprovacao do indice | dono do conhecimento; troca o alias | `synapse_rag.py confirm` | aprovacao |
| Arquiteto de agentes | blueprints pelo contrato (um agente primeiro) | `scaffold_solution_agents.py` | rascunho |
| Auditor de harness | contrato, harness, pass^k >= 0,80, inventario de ferramentas | `synapse_agents.py check` | leitura |
| Aprovacao das ferramentas | inventario, permissoes e matriz de aprovacao | `synapse_agents.py confirm` | aprovacao |
| Revisor | prepara eval de respostas (fidelidade >= 0,90 com citacao), MCP e promocao | le os artefatos | leitura |

## Tripulacao de Chatbot

A maioria dos chatbots precisa de RAG: a tripulacao repete os seis passos da base
de conhecimento da tripulacao de IA (mesmas ferramentas e parametros dos livros
base) e so avalia o chatbot com o indice aprovado. Numeros do chatbot em
`config/chatbot_policy.json` e `evals/quality_gates.yaml#chatbot` (criterios do
Effective Conversational AI, decididos com o usuario).

| Especialista | Faz | Ferramenta | Autonomia |
|---|---|---|---|
| Curador, arquiteto de RAG, indexador, redator de perguntas, avaliador de recuperacao | os mesmos passos da tripulacao de IA | `synapse_rag.py` | rascunho, leitura e build em dev |
| Aprovacao do indice | dono do conhecimento | `synapse_rag.py confirm` | aprovacao |
| Designer de conversa | `chatbot/chatbot_spec.json`: persona, escopo, temas fora do escopo e sensiveis; para e pergunta dono, escopo, publico e quem ve os numeros | `synapse_chatbot.py init` | rascunho |
| Redator de conversas | conversas de referencia por categoria (no minimo 20) | `synapse_chatbot.py conversations` | rascunho |
| Avaliador de conversas | roteamento >= 0,90, handoff 100%, citacao 100%, pass^k >= 0,80, p95 <= 3 s, handoff mascarado, calibracao | `synapse_chatbot.py evaluate` | leitura |
| Aprovacao do chatbot | dono do atendimento, depois do chat de teste no terminal | `synapse_chatbot.py confirm` | aprovacao |
| Revisor | UAT, contencao como linha de base, eval de respostas geradas, canal e promocao | le os artefatos | leitura |

## Como usar

Pelo Claude Code: a sessao principal e o coordenador e delega aos subagentes de
`.claude/agents/crews/data_engineering/`. Os arquivos sao gerados da politica:

```powershell
python scripts/synapse_crew.py agents --sync
```

Pelo terminal:

```powershell
python scripts/synapse_crew.py run  --crew analytics --workdir <pasta do projeto>
python scripts/synapse_crew.py run  --crew ml --workdir <pasta do projeto> --dataset clientes --label churn
python scripts/synapse_crew.py run  --crew ai --workdir <pasta do projeto>
python scripts/synapse_crew.py run  --crew chatbot --workdir <pasta do projeto>
python scripts/synapse_crew.py plan --crew data_engineering --workdir <pasta do projeto> --source <fonte> --model <modelo> --target <destino>
python scripts/synapse_crew.py run  --crew data_engineering --workdir <pasta do projeto> --source <fonte> --model <modelo> --target <destino>
```

A primeira execucao perfila, orienta, desenha o rascunho e para na aprovacao do
modelo, com as decisoes para o usuario. Depois que uma pessoa confirma, a proxima
execucao constroi em dev, roda os portoes e o revisor prepara o pedido de
promocao para staging.

## Testes

`test_agent_crews.py`: politica valida e subagentes sincronizados, recusa de
comando livre, jornada real com fonte SQLite (para na aprovacao, a pessoa
confirma, constroi em dev e passa nos portoes), simulacao, orcamento, halt,
validacao de parametros e integracao com a fabrica e os documentos.
