# Base de Conhecimento (RAG) e Prontidao dos Agentes

Fontes: `config/rag_policy.json` (fluxo), `config/rag_scalability_policy.json`
(parametros dos livros base: *LLM Engineer's Handbook*, *AI Engineering*,
*Building LLMs for Production*, Cormen) e `evals/quality_gates.yaml` (gates).
O fluxo le os parametros desses arquivos em tempo de execucao; nada e repetido.

## RAG (`python scripts/synapse_rag.py`)

1. `init`: pasta `knowledge/` e rascunho `rag/rag_spec.json` (dono, publico,
   permissoes por pasta, embedder e as decisoes de escala que precedem o vector DB:
   volume, QPS, latencia p95, multi-tenant, sensibilidade, hospedagem, banco).
2. `index`: versao `{colecao}__{modelo}__v{n}` em `artifacts/rag/index/`. Formatos
   `.md .txt .html .csv .json .pdf` (Word depois); arquivos de segredo nunca entram;
   PII e segredos mascarados antes do embedding; chunks de 800 tokens com 120 de
   sobreposicao e os metadados obrigatorios; vetores sem mudanca sao reaproveitados
   e modelos de embedding nunca se misturam.
3. `questions`: rascunho `rag/golden_questions.jsonl` (pergunta e fonte esperada);
   o dono do conhecimento revisa e escreve as perguntas reais (minimo 10).
4. `evaluate` (gratuito): recuperacao hibrida (50 densos + 50 lexicais, RRF k=60, top 6),
   recall@6 >= 0,85, MRR >= 0,50, nDCG >= 0,50, precisao de contexto, latencia p95
   e sondagem de acesso (pergunta sem permissao nao pode ver trecho restrito).
5. `confirm --approver "<dono do conhecimento>"`: troca o alias para a versao
   avaliada (blue/green; a anterior fica para rollback). Mudou documento, perguntas
   ou spec: nova versao, nova avaliacao e nova aprovacao.

Embedder padrao offline (`hashing`, lexical, para testes e bootstrap). Provedores
reais (`openai`, `voyage`) so com a chave na variavel de ambiente e aprovacao para
enviar conteudo do cliente.

## Fidelidade das respostas geradas (modelo real)

`python scripts/synapse_rag.py answers` (modulo
`scripts/synapse_lib/knowledge_base/answer_eval.py`, politica
`rag_policy.json#answer_evaluation`). Sem `--approver` nada e enviado: mostra
quantas chamadas e o custo maximo estimado. Com `--approver "<nome>"`:

1. Controles: o juiz precisa aceitar uma frase copiada de um trecho e recusar a
   mesma frase com o numero trocado. Se errar, a medicao para ali.
2. Cada pergunta de referencia passa pela recuperacao e pelo gerador de respostas
   do proprio projeto (o do chatbot, quando existe).
3. O juiz (tier forte, modelo diferente do que respondeu) separa a resposta em
   afirmacoes e copia o trecho que comprova cada uma. Citacao que nao esta nos
   trechos nao vale.

| Metrica | Gate | Leitura |
|---|---|---|
| Fidelidade | >= 0,90 | media, por resposta, das afirmacoes comprovadas |
| Perguntas respondidas | >= 0,80 | impede nota alta de quem so diz "nao sei" |
| Fonte esperada citada, afirmacoes contraditas, trechos cortados | informativo | orienta a correcao |

Falha de API nao conta como erro do modelo; acima de 10% das perguntas, rode de
novo. `--sample N` serve para uma prova barata e nunca vale como gate. O resultado
(`artifacts/rag/answers.json`, com `to_review` para a pessoa conferir) perde a
validade se mudar indice, perguntas, spec, prompt ou modelo. O juiz tambem erra:
o dono do conhecimento revisa as respostas de `to_review`.

Requisitos: `pip install -r requirements-llm.txt` e credencial no ambiente
(`ant auth login` ou `ANTHROPIC_API_KEY`), nunca em arquivo.

## Arquiteturas de RAG (escada)

Catalogo em `config/rag_policy.json#architectures` (modulo
`scripts/synapse_lib/knowledge_base/strategies.py`). O Synapse conhece as nove
arquiteturas e aplica conforme a necessidade medida:

| Arquitetura | Quando | Como ativar |
|---|---|---|
| Naive | nunca como padrao | - |
| Busca hibrida | sempre (base dos livros) | padrao |
| Reranking | baixa confianca > 20% ou MRR abaixo do gate | `architecture.rerank` `auto` (so abaixo do limiar) ou `on`; `reranker` `lexical`, `cohere` ou `voyage` (chave no ambiente) |
| Corrective | buscas vazias > 10% ou baixa confianca > 30% | `architecture.corrective` (reescreve e busca de novo; `corrective_llm` usa o gateway) |
| HyDE | recall abaixo do gate mesmo com corrective | `architecture.hyde` (resposta hipotetica pelo `LlmGateway`) |
| Self-RAG | respostas geradas sem fidelidade medida ou abaixo de 0,90 | `architecture.self_check` (so ficam frases com suporte nos trechos) |
| GraphRAG | perguntas de relacao entre entidades | `knowledge_graph_policy.json` e `QueryRouter` |
| Agentic RAG | mais de 20% das perguntas precisam de varias fontes | `architecture.agentic` (subperguntas fundidas por RRF; agentes usam `hybrid_retrieve` pelo gateway MCP) |
| Multimodal | imagem, audio ou PDF escaneado em `knowledge/` | `architecture.multimodal` (secao abaixo) |

`evaluate` mede com a arquitetura ligada no `rag_spec.json`, registra os passos
aplicados e recomenda o proximo degrau; a pessoa confirma no chat antes de ligar.
O analisador grava em `rag_architecture` do ADR os candidatos vistos no briefing.
Os limiares sao proposta do Synapse confirmada pelo usuario (os livros nao trazem numeros).

## Imagem, PDF escaneado e audio (`synapse_rag.py media`)

Modulo `scripts/synapse_lib/knowledge_base/media.py`, politica
`rag_policy.json#multimodal`, bibliotecas em `requirements-multimodal.txt`. Tudo vira
texto neste computador e segue o fluxo normal (mascara, permissoes, perguntas,
aprovacao, fidelidade). A citacao traz a pagina ou o minuto.

| Conteudo | Leitura | Checagem para entrar no indice |
|---|---|---|
| Imagem e PDF escaneado | `rapidocr` (PDF a 200 dpi por `pypdfium2`) | confianca >= 0,97, tinta nao lida <= 5% e os mesmos numeros em uma segunda leitura ampliada |
| Audio | `faster-whisper` `small` (`media --download-audio-model`, revisao e hash fixos) | confianca >= 0,70 e chance de ruido <= 0,60 |
| Word `.docx` | biblioteca padrao, sem precisar ligar nada | - |

O que nao passa vai para `rag/media_review.json` e fica fora do indice. A pessoa
compara com o original, corrige em `corrected_text`, preenche `decision`
(`accept` ou `reject`) e `reviewed_by`, e roda `index`. Se o arquivo mudar, a
revisao antiga deixa de valer. O `evaluate` exige pergunta de referencia sobre
esses arquivos, com o mesmo recall minimo.

Calibracao (2026-12-31, 144 paginas geradas, em portugues): so a confianca >= 0,80
aceitava 52 paginas ruins; as tres checagens juntas aceitaram 57 paginas, 1 com
digito errado. Sao arquivos sinteticos: confira de novo com documentos do cliente,
e valores criticos sempre no original. Limites: 200 paginas, 2 horas de audio.

`media --describe` descreve imagem sem texto (grafico, foto) com o Claude. A imagem
sai do computador SEM mascara; sem `--approver` mostra so a lista e o custo maximo.
A descricao tambem espera revisao. Fora do escopo: video, busca por semelhanca
visual e identificacao de quem fala.

## Agentes (`python scripts/synapse_agents.py`)

- `scaffold_solution_agents.py` rascunha `config/solution_agents.json` pelo Agent
  Blueprint Contract (*AI Agents in Action*, *Building Applications with AI Agents*,
  Arsanjani: um agente primeiro, orquestrador-especialista so quando necessario).
- `check` junta contrato, harness, eval de tentativas repetidas (pass^k >= 0,80 em
  3 tentativas, 25 passos e 40 chamadas no maximo) e o inventario de ferramentas
  (ferramentas de exemplo marcadas) em `artifacts/agents/readiness.json`.
- `confirm --approver` aprova ferramentas e permissoes, preso ao hash dos agentes e
  do registro de ferramentas.

Tripulacao de IA (Fase 10, roda a partir do Synapse, nao vem no projeto): curador
do conhecimento, arquiteto de RAG, indexador, redator de perguntas, avaliador de
recuperacao, aprovacao do indice, arquiteto de agentes, auditor de harness,
aprovacao das ferramentas e revisor.
