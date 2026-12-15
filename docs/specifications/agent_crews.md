# Tripulacoes de agentes (Fase 10)

Cada modulo da jornada ganha uma **tripulacao**: um coordenador por tarefa que
delega a especialistas, com orcamento e trilha de auditoria. O objetivo e
facilitar a execucao dos projetos de cada universo, pelo Claude Code e pelo
Synapse Studio. Fonte unica: `config/crews_policy.json`.

Ordem: Engenharia de Dados (ativa, piloto) -> Analise e Visualizacao (ativa)
-> ML -> IA (RAG e agentes) -> Chatbot (planejadas).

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
| Perfilador | perfila as fontes e mede a qualidade | `synapse_data.py quality` | leitura |
| Analista de relacionamentos | relacionamentos declarados e inferidos, orfaos, tabelas sem chave | le o relatorio de QA | leitura |
| Arquiteto de plataforma | padrao e plataforma (DW ou lakehouse) com evidencia | `synapse_de.py advise` | leitura |
| Modelador dimensional | fatos, medidas, dimensoes, grao, marts, vault | `synapse_de.py design` / `suggest` | rascunho |
| Engenheiro de carga e jobs | propostas de carga (full, marca d'agua, CDC) e comando do agendador | `synapse_de.py schedule` | leitura |
| Aprovacao do modelo | ponto de controle humano | `synapse_de.py confirm` | aprovacao |
| Construtor | build em dev pelo guard de DDL e 12 portoes | `synapse_de.py build` | build em dev |
| Revisor | portoes, rejeicoes, QA critico; prepara staging | `synapse_de.py status` / `promote` | leitura / aprovacao |

## Tripulacao de Analise e Visualizacao

| Especialista | Faz | Ferramenta | Autonomia |
|---|---|---|---|
| Curador de dados | confere a camada curada (versoes, linhas, atualidade) | `synapse_data.py datasets` | leitura |
| Analista de KPIs | rascunha `kpis.json` e `dashboard.json`; definicao, dataset e meta de cada KPI | `synapse_analytics.py init` | rascunho |
| Engenheiro de metricas | calcula e reconcilia cada KPI com SQL; atualidade | `synapse_analytics.py validate` | leitura |
| Designer de visualizacao | revisa graficos pelas regras de Wilke/Knaflic | le a validacao | leitura |
| Aprovacao dos KPIs e do painel | ponto de controle do dono do negocio | `synapse_analytics.py confirm` | aprovacao |
| Construtor do painel | painel HTML local e autocontido | `synapse_analytics.py dashboard` | rascunho |
| Especialista Power BI | kit Power BI (dados, modelo, DAX, valores esperados) | `synapse_analytics.py powerbi` | rascunho |
| Revisor | confere validacao, aprovacao e entregas; prepara o UAT | le os artefatos | leitura |

A aprovacao fica presa ao hash de `kpis.json` + `dashboard.json`: se alguem
editar um KPI ou grafico depois, a tripulacao valida de novo e volta a pedir a
aprovacao. Sem dados curados, o curador explica o caminho
`synapse_data.py extract -> clean -> curate`.

## Como usar

Pelo Claude Code: a sessao principal e o coordenador e delega aos subagentes de
`.claude/agents/crews/data_engineering/`. Os arquivos sao gerados da politica:

```powershell
python scripts/synapse_crew.py agents --sync
```

Pelo terminal (ou pelo Studio, botao "Rodar tripulacao de Engenharia de Dados"):

```powershell
python scripts/synapse_crew.py run  --crew analytics --workdir <pasta do projeto>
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
validacao de parametros e integracao com Studio, fabrica e documentos.
