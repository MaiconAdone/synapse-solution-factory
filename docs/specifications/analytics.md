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
