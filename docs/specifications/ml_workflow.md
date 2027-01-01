# Fluxo de ML (preditivo, segmentacao, anomalias e associacao)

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

## Sem alvo: segmentacao e anomalias

Conceitos de *Data Mining and Machine Learning* (Zaki, Meira), *Data Mining:
Concepts and Techniques* (Han, Kamber, Pei), *Data Mining: The Textbook*
(Aggarwal), *Data Clustering* (Aggarwal, Reddy) e *Handbook of Cluster Analysis*
(Hennig et al.). Numeros em `config/ml_policy.json#unsupervised`, confirmados com
o usuario em 2026-12-18.

- Clientes vindos do DW: a tripulacao usa `dw_<fato>_por_cliente` (uma linha por cliente) e agrupa so
  pelas quatro medidas de compra; nome, cidade e UF descrevem os grupos, mas nao os formam.
- Nomes de coluna sao comparados palavra por palavra: `idade` nao e achada em `cidade` ou `quantidade`.
  Codigos numericos (vendedor, categoria) nunca entram como medida (`config/ml_policy.json#data`).
- `init --dataset <curado> --task clustering` (ou `segmentacao`): features
  numericas padronizadas (z-score), categoricas de ate 12 niveis viram
  indicadores, PCA acima de 20 colunas (90% da variancia). Ids, tempo, colunas
  sensiveis e marcas do tratamento (`data.technical_flag_suffixes`) ficam fora.
- `train` (agrupamento): k-means, Ward (ate 10 mil linhas), HDBSCAN e mistura
  gaussiana, k de 2 a 10 pela maior silhueta (conferida com Calinski-Harabasz e
  Davies-Bouldin). Baseline: a mesma silhueta em dados embaralhados por coluna.
  Portoes: silhueta >= 0,25 (Kaufman e Rousseeuw), ganho >= 0,10 sobre o
  embaralhado, estabilidade de Hennig (20 bootstraps de 80%, Jaccard medio)
  >= 0,75 em todo segmento, segmento >= 5% e >= 30 linhas, ruido <= 10%, ate 10
  segmentos. QA: coluna sensivel que explica os segmentos (V de Cramer > 0,3)
  reprova; cada segmento ganha perfil (diferenca padronizada de medias >= 0,5).
- `init --task anomaly [--label <incidente>] [--contamination 0.02]`: z-score
  robusto (baseline, vence empate: o mais simples ganha), Isolation Forest, LOF e
  Mahalanobis robusto. Com incidentes conhecidos: precisao no topo >= 0,5, recall
  >= 0,7 e ganho >= 5% quando o escolhido nao e o baseline. Sem rotulo: o topo se
  repete >= 70% entre bootstraps e o dono revisa as 20 primeiras anomalias
  (`artifacts/ml/anomaly_review.json`, so ids e scores), com >= 50% reais.
- `confirm`: alem da avaliacao aprovada, exige a parte do dono: nome e acao de
  cada segmento em `segment_names` ou a revisao em `owner_review` (esses campos
  nao mudam o hash da especificacao). Os numeros dos segmentos valem so para um
  treino: se o resultado mudar, o `train` limpa essa parte, guarda os nomes antigos
  em `segment_names_previous` para consulta e o dono preenche de novo.
- `monitor`: a referencia de drift inclui o segmento (categoria) ou o score de
  anomalia, medidos pelo mesmo PSI.
- `export`: depois da aprovacao, grava `<dataset>_segments` ou
  `<dataset>_anomalies` na camada curada, com linhagem, para KPIs por segmento.

### Regras de associacao (itens que aparecem juntos)

Suporte, confianca e lift como em Han, Kamber e Pei; Apriori proprio, sem
biblioteca nova (`scripts/synapse_lib/ml_workflow/association.py`).

- Dados: uma linha por item da transacao. `init --task association` detecta as
  colunas (`solution_recommendation_policy.json#basket_column_hints`); na duvida,
  pede `--transaction` e `--item`. Itens sensiveis (saude, gravidez...) vao para
  `excluded_items`, que o dono confirma.
- `train`: suporte >= 1%, confianca >= 0,5, lift >= 1,2, ate 4 itens, um item no
  consequente (numeros confirmados pelo usuario). A regra e minerada em 75% das
  transacoes e so fica se confianca e lift tambem valem nos outros 25%, com
  significancia (exato de Fisher, p <= 0,05 dividido pelo numero de regras
  testadas), para nao aprovar coincidencia de poucas transacoes. Precisa
  haver mais regras do que em cestas embaralhadas. Limites tecnicos: 200
  transacoes no minimo, 10 por regra, 100 regras guardadas.
- `confirm`: o dono escolhe as regras uteis e a acao de cada uma em
  `approved_rules`. O id vem do conteudo da regra e a escolha fica congelada em
  `ml/approval.json`; `card` e `export` so usam o que foi aprovado.
- `export`: `<dataset>_rules`, uma linha por regra aprovada, na camada curada.
- `monitor --dataset <curado novo>`: mede as regras aprovadas em dados novos e sai
  com codigo 1 quando alguma deixa de valer. O PSI do `synapse_ci.py drift` nao
  serve aqui: com muitos itens ele acusa mudanca onde nao ha.
- Associacao nao e causa: teste a acao antes de escalar.

### Integrado automaticamente

- Analisador: o ADR (`config/business_solution_analysis.json`) ganha `ml_task`
  (`supervised`, `clustering`, `anomaly`, `association` ou `to_confirm`) pelas pistas do briefing
  (`solution_recommendation_policy.json#unsupervised_hints`) e, havendo perfil de
  dados, pelos rotulos candidatos.
- Tripulacao de ML: sem `--label`/`--task`, usa a tarefa do ADR e, se houver um
  so dataset curado, esse dataset (`defaults_from_project` no plano). O alvo de um
  problema supervisionado nunca e adivinhado.
- Analise: `export` rascunha os KPIs e graficos por segmento quando o projeto tem
  o modulo de Analise.
- Projeto gerado: o CLAUDE.md/AGENTS.md de projetos com ML aponta para `ml_task`.

## Previsao de vendas

Parametros em `config/ml_policy.json#forecasting`; codigo em `scripts/synapse_lib/ml_workflow/forecasting.py`
(metodos) e `forecasting_project.py` (fluxo). Nenhum livro do registro trata de previsao: e decisao propria.

- Dados: uma linha por mes ou semana, sem buracos. O DW grava essa serie no `serve`.
- Metodos: media movel, suavizacao exponencial (tendencia amortecida, sazonalidade aditiva ou multiplicativa) e
  regressao com calendario e periodos anteriores. So numpy; mesma serie, mesma previsao.
- Teste: em ate 12 momentos do passado, um por mes (8 no semanal, um a cada 4 semanas), cada metodo preve com o que se sabia ali. A referencia e o melhor
  entre repetir o ultimo valor e repetir o mesmo periodo do ano anterior; o ganho minimo e 5% no erro absoluto medio.
  O metodo tambem precisa ganhar em pelo menos 60% dos momentos: sem isso, vendas que oscilam sem padrao
  sao aprovadas por acaso com mais frequencia. Reduz esse risco, nao elimina.
- Faixa provavel: feita para conter cerca de 80% dos casos, pelos erros desses testes; a cobertura e medida deixando um momento de fora.
- Avisos do QA: ganho em poucos momentos, previsao sempre acima ou abaixo, faixa estreita, menos de dois anos de historico.
- `export` grava `<dataset>_forecast` e rascunha o KPI e o grafico (realizado, previsto e faixa).
- Dado novo derruba a aprovacao: a cada periodo fechado, `serve`, `train` e nova aprovacao do dono. A rotina diaria
  (`synapse_ops.py run --trigger scheduled`) faz os dois primeiros e para na aprovacao.
- Acompanhamento (`#forecasting.tracking`): cada previsao aprovada fica em `artifacts/ml/forecast_history.jsonl`; `track` compara
  com os periodos fechados, e o `export` leva o erro medio e o acerto da faixa ao painel. Cada periodo e julgado pela
  previsao aprovada mais recente que o anunciou. O dono define `acceptable_error` (0.15 = 15%); sem ele, so a faixa gera alerta.
- Limites: total da empresa; promocoes, precos e entrada ou saida de clientes grandes nao entram.

## Integracao

- Algoritmos do `ModelService` (`scripts/synapse_lib/model_service.py`): `fit`
  treina sem registrar, `predict_artifact` preve de um artefato, `register` grava.
- Promocao por `synapse_ci.py pipeline` (prod com aprovador nomeado).
- Recomendacao pelos dados (`synapse_data.py recommend --problem "segmentar..."`):
  sem rotulo, problema de segmentacao ou anomalia com >= 1000 linhas e >= 2
  medidas aponta para ML.
- Tripulacao de ML (Fase 10, roda a partir do Synapse, nao vem no projeto):
  curador, enquadrador do problema, auditor de features, treinador, validador,
  aprovacao do dono do modelo, documentador e monitor de drift.
