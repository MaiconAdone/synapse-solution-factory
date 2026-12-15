# Fluxo de ML Preditivo

Fonte unica: `config/ml_policy.json`. CLI: `python scripts/synapse_ml.py`.
O projeto herda o fluxo; o modelo so treina na camada curada (`datasets/curated`).

## Etapas

1. `init --dataset <curado> --label <alvo>`: rascunho `ml/model_spec.json` com tipo
   de problema (classificacao binaria, regressao ou previsao de serie), features
   numericas, metrica principal, candidatos e divisao treino/teste. Ids, coluna de
   tempo e colunas sensiveis ficam fora das features; as sensiveis so medem justica.
   Confirme no chat a decisao apoiada, a metrica de sucesso, o dono e o risco de
   vazamento (feature conhecida so depois do evento).
2. `train`: baseline (classe majoritaria, media do treino ou ultimo valor) e
   candidatos treinados no treino e medidos no holdout (divisao aleatoria por hash
   do id com semente, ou temporal). O melhor pela metrica principal precisa ganhar
   pelo menos 5% do baseline e passar o QA de ML (`config/qa_policy.json#ml_qa`:
   vazamento de divisao e de alvo, segmentos, justica, calibracao, robustez e
   reprodutibilidade). Evidencia em `artifacts/ml/evaluation.json` (metricas e nomes
   de colunas, sem linhas). Sai com codigo 1 quando reprova.
3. `confirm --approver "<dono do modelo>"`: exige avaliacao aprovada, registra o
   modelo em `artifacts/models` (metricas do holdout, aprovador, versao do dataset)
   e grava `ml/approval.json`. A aprovacao fica presa ao hash da especificacao e a
   versao do dataset curado: mudou, volta a rascunho.
4. `card`: model card em `artifacts/ml/model_card.md`.
5. `monitor`: referencia de drift do treino em `artifacts/ml/reference.jsonl` e o
   comando `synapse_ci.py drift`; drift abre pedido de retreino pendente de aprovacao.

## Integracao

- Algoritmos do `ModelService` (`scripts/synapse_lib/model_service.py`): `fit`
  treina sem registrar, `predict_artifact` preve de um artefato, `register` grava.
- Promocao por `synapse_ci.py pipeline` (prod com aprovador nomeado).
- Tripulacao de ML (Fase 10, roda a partir do Synapse, nao vem no projeto):
  curador, enquadrador do problema, auditor de features, treinador, validador,
  aprovacao do dono do modelo, documentador e monitor de drift.
