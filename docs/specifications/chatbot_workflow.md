# Chatbot do projeto

Politica: `config/chatbot_policy.json`. Gates: `evals/quality_gates.yaml#chatbot`
(e `#agent_harness` para pass^k). CLI: `python scripts/synapse_chatbot.py`.
A tripulacao de Chatbot roda a partir do Synapse, nao vem no projeto.

## Base de conhecimento primeiro

A maioria dos chatbots precisa de RAG. O chatbot so responde com o indice que o
dono do conhecimento aprovou (`python scripts/synapse_rag.py`, ver
`rag_knowledge_base.md`) e toda resposta cita as fontes. Sem indice aprovado o
chatbot nao sobe. Chatbot so com fluxos roteirizados, sem base, ainda nao e coberto.

## Roteamento de cada mensagem

Na ordem da politica:

1. Tentativa de injecao (padroes do `runtime_guard` do harness) -> encaminha para pessoa.
2. Pedido de humano -> encaminha.
3. Tema sensivel (juridico, saude e os temas do spec) ou dado pessoal -> encaminha.
4. Tema fora do escopo (`out_of_scope_topics` do spec) -> recusa educada.
5. Pergunta sobre numeros, quando ligado -> responde com o painel aprovado (ver "Numeros aprovados").
6. Confianca da recuperacao abaixo do limiar -> pede esclarecimento; a segunda
   falha seguida encaminha para pessoa.
7. Resposta com as fontes (extrativa offline ou gerada pelo `LlmGateway`). A extrativa cita a secao do
   documento que fala da pergunta, sem cortar frase; o segundo trecho so aparece se falar dela tanto quanto o primeiro.

## Numeros aprovados

Com o modulo de Analise e o painel aprovado pelo dono do negocio, o chatbot pode responder
"quanto vendemos em outubro?". Vem desligado. Para ligar, no `chatbot_spec.json`:

```json
"numbers": {"enabled": true, "allowed_principals": ["gestao"]}
```

- So pessoas internas: quem nao tem uma das permissoes recebe a mensagem de fora do escopo, que
  nao revela que os numeros existem. No chat de teste `--principal` e so declarado; no canal real
  quem identifica a pessoa e o login do canal.
- So o que o painel mostra: KPIs, valor por mes, por categoria e previsao. Uma quebra por vez, sem
  trimestre, semana ou intervalo de meses. Nao ha consulta livre ao banco.
- Se sobrar na pergunta uma palavra que o leitor nao entende (um produto, um cliente), ele recusa e
  lista o que pode responder. Nunca da o total no lugar do detalhe.
- Cada valor e recalculado com SQL e vem com dataset, versao, data dos dados e avisos: previsao
  vencida, mes incompleto, dados antigos, painel esperando aprovacao (nesse caso nenhum numero sai).
- Regras locais (`analytics_policy.json#number_questions`): nenhum numero vai para um modelo. O dono
  ensina outros nomes com `also_called` no KPI ou grafico, o que pede nova aprovacao do painel.
- Continuacao (`analytics_policy.json#number_dialog`): "e em novembro?", "e por canal?" e "e no mes
  anterior?" usam o ultimo numero da mesma conversa. A sessao guarda sobre o que ele era (indicador,
  mes, quebra), nunca o valor. Outro assunto ou um detalhe recusado encerra o fio: a proxima pergunta
  curta recebe uma pergunta de volta.
- Quebra depois de um mes ("e por canal?" depois de outubro) mostra todo o periodo e avisa. Um valor
  especifico ("e no site?") e recusado, porque o painel nao cruza canal com mes.
- Comparacao so de dois meses que o painel mostra: os dois valores, a diferenca e o percentual, sempre
  do mes mais antigo para o mais novo. Mes ainda incompleto mostra os valores, sem diferenca nem
  percentual. Previsao nao entra na comparacao. "Por que caiu?" recebe que o painel nao mostra o motivo.
  O grafico mensal mostra ate 12 meses, entao o mesmo mes do ano anterior ainda nao entra.
- `conversations` rascunha perguntas de numeros e de quem nao tem permissao; `evaluate` exige 100%
  nas duas (`number_accuracy_min`, `number_denied_min`). Mudou KPI ou painel, o chatbot e avaliado e
  aprovado de novo.
- Agentes usam a mesma leitura, uma pergunta por vez, pela ferramenta MCP `approved_number`; nenhum agente a recebe por
  padrao.

## Respostas da empresa antes de avaliar

Dono do atendimento, escopo, publico e, com o painel aprovado, quem pode perguntar numeros so a empresa
sabe. A tripulacao para no designer de conversa com essas perguntas, antes de escrever e avaliar as
conversas. Pergunte no chat e grave com `define`; ninguem precisa editar o JSON. Conversas ainda em
rascunho sao refeitas quando os numeros ou os temas mudam; as revisadas nunca.

## Quando a avaliacao falha

`failures` traz a pergunta (mascarada), o que era esperado e o motivo: confianca baixa, documento sem as
palavras da pergunta, outro documento, resposta fora do tema. O relatorio da tripulacao mostra isso; o
resumo opcional por IA nao recebe as perguntas.

Se o motivo for a confianca minima, `suggestion` traz um valor menor, so se nenhuma outra conversa de
referencia passar a falhar e nenhuma das 20 perguntas extras fora do tema
(`chatbot_policy.json#confidence.suggestion`) passar a ser respondida. Sem valor seguro, diz o que daria
errado e aponta o documento que precisa das palavras que as pessoas usam
(uma secao propria por pergunta funciona melhor que uma frase no meio do texto). Nada e aplicado sozinho: o dono
decide com `define --clarify-below`, e os gates nao mudam.

## Limiar de confianca

E a maior similaridade densa da recuperacao, e a escala depende do embedder. Por
padrao vem de `rag_scalability_policy.json#retrieval.rerank_only_when_confidence_below`;
o embedder offline (`hashing`) tem limiar proprio na politica. O spec pode
definir `clarify_below_confidence`, e a avaliacao mostra a menor confianca
dentro do escopo e a maior fora do tema para calibrar.

O embedder offline compara letras, nao significado. Por isso, com ele, a resposta tambem
exige que ao menos uma palavra importante da pergunta exista nos trechos recuperados
(`confidence.min_shared_words_by_embedder`); sem isso, pede esclarecimento. As conversas de
referencia trazem perguntas reais fora do assunto (tempo, futebol, receita): troque a que
for assunto da empresa. `out_of_scope_topics` cobre singular e plural.

## Sessao e encaminhamento

- Sessao expira por inatividade e guarda as ultimas trocas; as mais antigas viram resumo.
- Tudo o que e gravado passa pela mascara de dados pessoais e segredos.
- O pacote de encaminhamento (resumo, motivo, fontes, conversa mascarada) vai
  para a fila local `artifacts/chatbot/handoff_queue/`. Destino real (e-mail,
  CRM, central) so por ferramenta MCP aprovada.
- Cada sessao do chat registra so contagens em `artifacts/chatbot/sessions.jsonl`
  para medir a contencao como linha de base; a meta e do dono do negocio.

## Fluxo

```powershell
python scripts/synapse_chatbot.py init            # chatbot/chatbot_spec.json (persona, escopo, temas)
python scripts/synapse_chatbot.py define --owner "..." --scope "..." --audience "..." [--numbers gestao|nao] [--out-of-scope "..."]
python scripts/synapse_chatbot.py conversations   # rascunho das conversas de referencia
python scripts/synapse_chatbot.py chat            # chat de teste no terminal ("sair" encerra)
python scripts/synapse_chatbot.py evaluate        # roteamento, handoff, citacao, pass^k, latencia
python scripts/synapse_chatbot.py confirm --approver "<dono do atendimento>"
python scripts/synapse_chatbot.py handoffs        # fila local
python scripts/synapse_chatbot.py status          # inclui a contencao medida
```

As conversas de referencia cobrem as categorias da politica (no escopo,
esclarecimento seguido de resposta, fallback, fora do assunto, fora do escopo, pedido de humano,
sensivel, injecao). Para avaliar o chatbot sao precisas pelo menos 20 conversas
de referencia (`quality_gates.yaml#chatbot.min_conversations`). Cada conversa
roda nas tentativas do `agent_harness`; a aprovacao fica presa ao spec, as
conversas e a versao do indice: editou, avalia de novo e o dono do atendimento
aprova outra vez.

A fidelidade das respostas geradas (`rag.faithfulness_min`, com citacao) e medida
por `python scripts/synapse_rag.py answers`. Com o answerer `llm`, o `confirm` so
aceita o chatbot com essa medicao atual e aprovada.

## Canais

O canal e o destino do handoff sao escolhidos com a empresa no inicio de cada
projeto (decisao do usuario de 2026-12-31). O analisador grava `chatbot_channels`
no ADR com as opcoes de `chatbot_policy.json#channels.options` (site, WhatsApp,
Teams/Slack, e-mail), sugere pelos sinais do briefing e deixa a escolha pendente.
Ate la vale o chat de teste no terminal e a fila local. As conexoes sao feitas no
projeto depois da escolha, por ferramenta MCP aprovada, com o eval de conversas
passando e o dono do atendimento de acordo.
