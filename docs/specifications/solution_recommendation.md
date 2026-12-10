# Recomendacao de Solucao pelos Dados (Fase 6)

Fonte unica: `config/solution_recommendation_policy.json`.

## Entrada

O relatorio do QA de dados (`artifacts/data_quality/<fonte>/<execucao>/quality_report.json`),
que guarda apenas estatisticas de coluna, nunca valores de linha.

## Sinais por tabela

- Prontidao: fracao das colunas nao sensiveis sem problema `critical` ou `high`.
- Volume: linhas da tabela.
- Historico: maior janela entre a primeira e a ultima data de uma coluna de data.
- Rotulos: colunas com poucas classes (ate `label_max_classes`), classe dominante
  abaixo de `label_max_top_share` e linhas suficientes por classe; nomes como
  status, resultado, churn ou fraude sobem na lista.
- Texto livre: colunas de texto com tamanho medio acima de `free_text_min_avg_length`.

## Escada

analise -> ML -> chatbot -> IA (RAG/agentes) -> hibrido. O problema descrito pelo
usuario indica o degrau necessario; os sinais dizem se os dados sustentam esse
degrau. Sem sustentacao, a recomendacao desce para o degrau mais alto suportado e
o status vira `insufficient_data`. Com prontidao abaixo do minimo ou problemas
bloqueantes, o status vira `needs_data_work` (arrumar os dados primeiro). Degraus
acima do recomendado que os dados sustentam aparecem como `opportunities`.

## Uso

```powershell
python scripts/synapse_data.py quality --source <id>
python scripts/synapse_data.py recommend --source <id> --problem "prever inadimplencia"
python scripts/analyze_business_solution.py --project-name x --universe ML --data-quality-report <quality_report.json>
python scripts/run_evals.py recommendation
```

A recomendacao e consultiva: o universo e confirmado pelo usuario no chat.
