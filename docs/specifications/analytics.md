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
python scripts/synapse_analytics.py dashboard
python scripts/synapse_analytics.py powerbi
python scripts/run_evals.py analytics
```

## Integracao

- Analisador: secao `analytics` no ADR (arquetipo, decisoes pendentes: definicao
  e dono dos KPIs, metas, publico e frequencia, HTML/Power BI).
- Harness: componente `analytics`; CI/CD: gates `data_quality`, `data_layers`,
  `analytics`; QA: criterio "KPIs corretos e graficos honestos" (`eval:analytics`).
- Atualidade: dados curados mais antigos que `freshness_max_days` falham o gate.
- Definicoes e metas de KPI sao confirmadas com o dono do negocio no chat.
