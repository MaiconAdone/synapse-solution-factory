# Operacao Continua dos Dados (Fase 7)

Fonte unica: `config/operations_policy.json`. Configuracao do projeto:
`config/operations.json` (modelo `templates/operations/operations.example.json`).

## Gatilhos

- A cada carga: `synapse_data.py extract` roda o monitor para a fonte extraida
  (desligue com `"on_load": false`).
- CI/CD: o gate `data_quality` continua; o gate `operations` prova o proprio monitor.
- Agendado: `python scripts/synapse_ops.py schedule` mostra o comando do Agendador
  de Tarefas do Windows e a linha de cron. O Synapse nunca cria a tarefa sozinho.

## O que cada execucao faz

1. Roda o QA de dados de cada fonte pelo login somente leitura e grava o relatorio
   (que tambem alimenta `synapse_data.py recommend`).
2. Guarda um snapshot so com estatisticas (linhas, chaves de problemas, taxa de
   nulos por coluna, prontidao) em `artifacts/operations/history.jsonl`.
3. Compara com a execucao anterior e gera alertas: problema novo `critical` ou
   `high`, queda ou salto de linhas, aumento de nulos, queda de prontidao, tabela
   que sumiu, fonte inacessivel e drift nos pares configurados.
4. Alertas `critical` e `high` viram casos em quarentena no loop de melhoria.
5. Escreve `artifacts/operations/status.json`; alerta `critical` sai com codigo 1.

Na primeira execucao (linha de base) so alertas `critical` sao emitidos.

## Previsao de vendas aprovada

Na execucao agendada ou manual, so quando um mes ou uma semana fechou:

1. Publica de novo o DW aprovado na camada curada (`serve`, com a conferencia de totais).
2. Compara a previsao aprovada com o que aconteceu (`config/ml_policy.json#forecasting.tracking`).
3. Alerta quando as vendas saem da faixa em 2 periodos seguidos ou quando o erro medio dos ultimos
   periodos (3 meses ou 4 semanas) passa do limite do dono (`acceptable_error` em `ml/model_spec.json`).
4. Treina a proxima previsao e para na aprovacao do dono. Se ela nao passar nos portoes, alerta.
5. Redesenha o painel ja aprovado; previsao vencida continua nele, com aviso.

Cada alerta sai uma vez por periodo. Previsto x vendido: `python scripts/synapse_ml.py track`.

## Comandos

```powershell
python scripts/synapse_ops.py init
python scripts/synapse_ops.py run
python scripts/synapse_ops.py status
python scripts/synapse_ops.py alerts --last 20
python scripts/synapse_ops.py schedule --frequency DAILY --time 06:00
python scripts/run_evals.py operations
```

O monitor so le a fonte: nunca corrige dados nem poe um modelo em uso sozinho.
