# Modulos de Solucao (Fase 9a)

O Synapse e um acelerador para empresas de medio porte. A jornada tipica vai da
engenharia de dados ate a IA conversacional, e cada cliente contrata todos os
modulos ou so parte deles.

## Modulos

| Ordem | Modulo | Id | Capacidades | Evals |
|------:|--------|----|-------------|-------|
| 1 | Engenharia de Dados | `data_engineering` | `data_engineering` | `data_engineering`, `lakehouse`, `incremental` |
| 2 | Analise e Visualizacao | `analytics` | `analytics` | `analytics` |
| 3 | ML | `ml` | `ml` | `ml`, `ml_qa` |
| 4 | IA (RAG e agentes) | `ai` | `ai`, `rag`, `agents` | `rag`, `retrieval`, `graph`, `agent`, `fine_tuning` |
| 5 | Chatbot | `chatbot` | `ai`, `rag`, `chatbot` | `rag`, `retrieval`, `graph`, `agent`, `fine_tuning` |

Base de todo projeto, qualquer que seja a escolha: acesso somente leitura aos
bancos, QA de dados, camadas de dados, recomendacao pelos dados, operacao
continua e QA (evals `data_quality`, `data_layers`, `recommendation`,
`operations`).

A fonte unica e `config/universes.json` (`modules`, `base` e o campo `modules`
de cada universo).

## Universos sao atalhos

Cada universo e um conjunto pronto de modulos:

| Universo | Modulos |
|----------|---------|
| `ml` | Engenharia de Dados + ML |
| `ia` | Engenharia de Dados + IA |
| `hybrid` | Engenharia de Dados + ML + IA |
| `chatbolt` | Engenharia de Dados + Chatbot |
| `analytics` | Engenharia de Dados + Analise e Visualizacao |
| `data_engineering` | Engenharia de Dados |
| `complete` | todos os modulos (jornada completa) |

Qualquer outra combinacao vira o universo `custom`.

## Como compor

```powershell
.\scripts\create_ai_project.ps1 -NomeProjeto cliente_x -Modulos data_engineering,analytics,chatbot `
  -ProjectGoal "..." -BusinessProblem "..." -SuccessMetric "..." -AvailableSources "..." -RiskLevel medio
```

- `-Modulos` aceita ids ou rotulos e prevalece sobre `-TipoProjeto`.
- Se a escolha bate com um atalho, o projeto recebe o id do atalho.
- Senao, a fabrica registra `custom` no `config/universes.json` do projeto e
  `scripts/synapse_lib/module_wiring.py` o liga em toda politica que lista
  universos: evals e smoke do CI/CD (calculados pelo catalogo de modulos),
  componentes do harness, papeis, regras de arquitetura, livros, RAG, grafo,
  fine-tuning e ML foundations.
- Assim CI/CD, harness e QA do projeto funcionam sem caso especial.
- O analisador aceita `--modules` e grava `modules` e `module_labels` no ADR.
  Para `custom`, ele aplica a mesma ligacao so em memoria, sem tocar nos
  arquivos do Synapse.

## Regras

- O codigo decide pela capacidade (`ml`, `ai`, `rag`, `agents`, `chatbot`,
  `analytics`, `data_engineering`), nunca pelo nome do universo.
- As ferramentas dos modulos ficam disponiveis em todo projeto. O que muda com
  os modulos sao os evals, o smoke, os componentes do harness, os testes de
  contrato e o plano de QA.
- O smoke de Engenharia de Dados so roda quando ela e o unico modulo.
- Drift so vale com o modulo ML.
- Atalho novo exige: entrada em `config/universes.json` e
  `module_wiring.apply` no Synapse. O teste `test_solution_modules.py` do
  Synapse verifica se todo atalho ja esta ligado.

## Verificacao

- `test_solution_modules.py` (no Synapse): catalogo, atalhos, ligacao,
  analisador e paridade Python x PowerShell.
- A fabrica gera e valida (diagnostico + CI) projetos de cada atalho e de uma
  combinacao `custom`.
