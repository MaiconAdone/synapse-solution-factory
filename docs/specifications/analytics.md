# Analise e Visualizacao (universo `analytics`)

Fonte unica: `config/analytics_policy.json`. Universo registrado em
`config/universes.json` (capacidade `analytics`). Base: Tukey (EDA), McKinney
(Python for Data Analysis), Bruce/Bruce/Gedeck (Practical Statistics), Wilke
(Fundamentals of Data Visualization) e Knaflic (Storytelling with Data).

## Fluxo

1. Fonte somente leitura (`scripts/synapse_data.py`) -> QA de dados -> camadas
   `datasets/raw` -> `clean` -> `curated`.
2. `analytics/kpis.json`: KPIs sobre datasets curados (sum, count,
   count_distinct, avg, min, max; filtros `=`, `!=`, `>`, `>=`, `<`, `<=`, `in`).
   Cada KPI e calculado em Python e recalculado em SQL (SQLite em memoria);
   se divergirem, o KPI sai como NAO reconciliado e o gate falha.
3. `analytics/dashboard.json`: KPIs exibidos e graficos (bar, column, line, kpi).
4. Saidas em `artifacts/analytics/`: `dashboard.html` (autocontido, sem script
   nem internet, claro/escuro, `aria-label` por grafico, versao do dataset em
   cada numero) e `powerbi/` (dados, `model.json`, `measures.dax`,
   `expected_kpis.json`, README para reconciliar o relatorio no Power BI Desktop).

## Resumo por mes (fatos muito grandes)

Em `dw_<fato>_resumo` cada linha vale por muitos registros. Contagem e media levam `weight` na medida
(a coluna com o numero de registros): `{"agg": "avg", "column": "valor", "weight": "registros"}`. Sem ele,
`validate` recusa o KPI e diz qual coluna usar; minimo, maximo e valores distintos de uma medida nao
existem no resumo. O rascunho, o painel, o chatbot e as medidas DAX do kit ja usam o peso.

## Regras de design (lint)

Titulo com a mensagem (minimo 4 palavras), barras a partir de zero, barras
ordenadas (ou ordem natural declarada), no maximo 12 categorias, pizza com ate
5 fatias, sem 3D/radar/gauge, sem eixo duplo, uma cor de destaque, rotulos
diretos e unidade declarada. Violacoes aparecem no dashboard e falham o
`validate`.

## Comandos

```powershell
python scripts/synapse_analytics.py init
python scripts/synapse_analytics.py kpis
python scripts/synapse_analytics.py validate
python scripts/synapse_analytics.py confirm --approver "<dono do negocio>"
python scripts/synapse_analytics.py dashboard
python scripts/synapse_analytics.py powerbi
python scripts/run_evals.py analytics
```

## Rascunho a partir dos dados

O projeto nasce com um exemplo generico. Enquanto ninguem o edita, `init` troca o
exemplo por KPIs e graficos das colunas reais de `datasets/curated`
(`scripts/synapse_lib/analytics/drafts.py`, regras em `analytics_policy.json#draft`):

- total e media dos valores, numero de registros, entidades distintas e colunas
  de sim ou nao; linha dos ultimos 12 meses e barras por categoria.
- Em dados de venda (`draft.business_names`), os nomes sugeridos sao de negocio: "Vendas", "Unidades
  vendidas", "Numero de pedidos". Compras, devolucoes, descontos e custos nunca viram "Vendas". Sao
  sugestoes: o dono do negocio confirma.
- O nome da coluna decide entre soma (`valor`, `quantidade`) e media (`preco`,
  `taxa`); sem indicio, usa media. Cada KPI traz o motivo em `why`.
- Datasets com os mesmos registros entram uma vez so; o que ficou de fora sai com
  o motivo. Colunas mascaradas e marcas do tratamento nao entram.
- Metas ficam vazias e arquivos editados nunca sao alterados. O dono do negocio
  confirma definicoes, titulos e metas.

Se um KPI ou grafico pede dataset ou coluna que nao existe, o `validate` diz qual e
grava em `problems`; a tripulacao mostra isso no relatorio. Nos graficos,
`x_grain: "month"` agrupa datas por mes e `last_n` mantem so os ultimos periodos.

## Perguntas sobre os numeros

`scripts/synapse_lib/analytics/approved_numbers.py` responde perguntas com os KPIs, graficos e a
previsao aprovados (chatbot e ferramenta `approved_number`; ver `chatbot_workflow.md`). As
perguntas de referencia estao em `evals/number_questions.jsonl`: o eval `analytics` falha se um
numero sair errado ou se uma pergunta que devia ser recusada for respondida. As conversas
(continuacao e comparacao de dois meses, `number_dialog.py`) estao em `evals/number_conversations.jsonl`;
o grupo `holdout` foi escrito antes do codigo e medido uma vez antes de qualquer ajuste: 84 de 89
perguntas certas e nenhum numero errado. As 5 falhas foram corrigidas, entao hoje ele serve de regressao.

## Integracao

- Segmentos, anomalias e regras de associacao do ML (`scripts/synapse_lib/analytics/ml_segments.py`):
  quando `synapse_ml.py export` grava `<dataset>_segments` ou
  `<dataset>_anomalies` ou `<dataset>_rules` (linhagem `ml_clustering`,
  `ml_anomaly`, `ml_association`), os KPIs (numero de segmentos, registros
  anomalos, taxa de anomalias, regras e maior lift) e os graficos
  entram como rascunho em `analytics/kpis.json` e `dashboard.json`, tambem no
  `init`. Entrar KPI novo muda o hash: o dono do negocio aprova de novo.

- Analisador: secao `analytics` no ADR (arquetipo, decisoes pendentes: definicao
  e dono dos KPIs, metas, publico e frequencia, HTML/Power BI).
- Harness: componente `analytics`; CI/CD: gates `data_quality`, `data_layers`,
  `analytics`; QA: criterio "KPIs corretos e graficos honestos" (`eval:analytics`).
- Atualidade: dados curados mais antigos que `freshness_max_days` falham o gate.
- Definicoes e metas de KPI sao confirmadas com o dono do negocio no chat.
- `validate` grava `artifacts/analytics/validation.json` (so agregados e nomes:
  valores dos KPIs, reconciliacao, graficos, problemas de design, atualidade e o
  hash das definicoes). `confirm --approver` registra a aprovacao do dono do
  negocio em `analytics/approval.json`; exige `validate` passando e fica presa ao
  hash de `kpis.json` + `dashboard.json`: qualquer edicao depois volta a rascunho.
- Tripulacao de Analise e Visualizacao (Fase 10, roda a partir do Synapse, nao vem no projeto):
  curador, analista de KPIs, engenheiro de metricas, designer de visualizacao,
  aprovacao do dono do negocio, construtor do painel, especialista Power BI e revisor.
