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
4. `evaluate`: recuperacao hibrida (50 densos + 50 lexicais, RRF k=60, top 6),
   recall@6 >= 0,85, MRR >= 0,50, nDCG >= 0,50, precisao de contexto, latencia p95
   e sondagem de acesso (pergunta sem permissao nao pode ver trecho restrito).
5. `confirm --approver "<dono do conhecimento>"`: troca o alias para a versao
   avaliada (blue/green; a anterior fica para rollback). Mudou documento, perguntas
   ou spec: nova versao, nova avaliacao e nova aprovacao.

Embedder padrao offline (`hashing`, lexical, para testes e bootstrap). Provedores
reais (`openai`, `voyage`) so com a chave na variavel de ambiente e aprovacao para
enviar conteudo do cliente. Fidelidade das respostas (>= 0,90, com citacao) e
medida com respostas geradas, no eval de respostas do agente ou do chatbot.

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
