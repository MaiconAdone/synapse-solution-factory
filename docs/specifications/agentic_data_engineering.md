# Engenharia de Dados Agentica (Fase 8)

Status: Fases 8a a 8d implementadas (orientador, motor agentico, Medalhao e Star Schema; Snowflake,
SCD 2, marts e Data Vault; lakehouse; carga incremental, CDC por consulta e micro-lotes).
Decisoes do usuario (chat, 2026-12-10): o destino sai de uma analise por cliente feita
depois do QA de dados; o orientador recomenda so plataformas locais/on-premises
(PostgreSQL, SQL Server, MySQL, Oracle, DuckDB + Parquet/Delta); entrega em fases;
CDC por consulta; LLM hibrido (geradores deterministicos, LLM so propoe, explica e revisa);
construcao em PostgreSQL; ate 5 milhoes de linhas de origem por execucao; quarentena maxima
de 2%; relatorio matinal as 09:00.

## 1. Problema e objetivo

Empresas chegam com bancos legados, grandes, sem chaves declaradas, com colunas mortas,
dado pessoal em texto livre e historicos parados (visto no QA real de GCB, SANT, SAT e
VIPE). O objetivo e um mecanismo que projete, construa, valide, monitore e mantenha a
arquitetura de dados do cliente de forma semiautonoma: os agentes fazem o trabalho
repetitivo, verificacoes deterministicas decidem o que passa e pessoas aprovam o que
muda ambiente.

Metricas de sucesso da 8a:
- 100% das cargas conciliadas com a origem (contagem e somas das medidas) ou bloqueadas.
- Zero escrita fora do destino aprovado; zero escrita nas fontes (somente leitura).
- Reexecucao idempotente: mesma entrada, mesmo hash de saida.
- Eval sintetico ponta a ponta passando em 100% no CI.

Fase 8b (entregue): Snowflake schema, SCD tipo 2, Data Marts e Data Vault 2.0, e destinos
SQL Server e MySQL (secao 16). Fase 8c (entregue): Data Lake, Delta Lake e Lakehouse locais,
fontes de arquivo e referencias de instalacao (secao 17). Fase 8d (entregue): carga incremental
por marca d'agua, CDC por consulta, exclusao logica e micro-lotes (secao 18). Oracle nao
sera destino (decisao do usuario de 2026-12-31); segue como fonte somente leitura. Nuvem fica fora.

## 2. Principios (dos 7 videos de referencia)

| Principio | Como vira regra |
|---|---|
| Portoes de entrada | nada e construido sem QA de dados da fonte |
| Quarentena | linha que falha regra vai para `quarantine` com motivo, nunca some |
| Ideias ranqueadas por evidencia | o orientador lista alternativas com a evidencia de cada uma |
| Especificacao -> codigo -> testes | contrato e modelo geram o SQL; o SQL e testado antes de rodar |
| A IA sugere, o codigo valida | toda proposta do LLM passa pelos 12 portoes deterministicos |
| Limites rigidos + parada global | cotas por execucao e `halt` que bloqueia toda escrita |
| Simulacao antes de producao | dry-run e dev antes de staging; prod so com aprovador nomeado |
| Vigilancia continua | Fase 7 (monitor), relatorio matinal, custo dos agentes, memoria de incidentes |

## 3. Fluxo

```
diagnosticar -> orientar -> desenhar -> planejar (dry-run) -> construir (dev)
   -> validar (12 portoes) -> promover (staging: aprovacao; prod: aprovador nomeado)
   -> operar (Fase 7 + relatorio matinal)
```

Matriz de autonomia:

| Acao | Quem decide |
|---|---|
| ler fontes, QA, orientar, desenhar, dry-run | agente sozinho |
| criar/alterar objetos em dev, carregar dev | agente sozinho, dentro das cotas |
| podar coluna morta, mudar grao, escolher padrao | usuario confirma no chat |
| promover para staging, reprocessar historico | aprovacao |
| promover para prod | aprovador nomeado ("Maicon Adone") |
| DROP/TRUNCATE fora da area de trabalho, escrever na fonte | proibido |

## 4. Agentes (Agent Blueprint Contract)

Poucos agentes LLM; o resto e codigo deterministico.

| Agente | Tipo | Tier | Faz | Dono |
|---|---|---|---|---|
| `data-architect` | LLM opcional | balanced | explica a recomendacao, propoe alternativas e grao | data-engineering |
| `pipeline-builder` | deterministico | - | gera DDL e SQL de carga a partir do modelo | data-engineering |
| `pipeline-reviewer` | LLM opcional | balanced | revisa o plano e exige justificativa de cada mudanca | data-engineering |
| `data-validator` | deterministico | - | roda os 12 portoes e o registro de rejeicoes | qa |
| `data-ops` | deterministico | - | Fase 7 + relatorio matinal + custo | data-engineering |
| `incident-analyst` | LLM opcional | economy | resume incidentes para o relatorio e a memoria | data-engineering |

Sem chave de API o mecanismo funciona inteiro; o LLM so acrescenta explicacao e revisao,
pelo `LlmGateway`, dentro do orcamento do perfil `advanced`.

## 5. Orientador de arquitetura

Entradas: relatorio do QA de dados, perfil de volume (linhas, tamanho e crescimento pelo
catalogo do banco: `pg_class.reltuples`, `sys.partitions`, `information_schema.tables`,
`RDB$` e estatisticas do Oracle) e respostas do usuario (latencia, auditoria, ferramentas
que o cliente ja licencia, equipe).

Regras iniciais (cada uma grava a evidencia):

| Sinal | Recomendacao |
|---|---|
| qualquer projeto com dados de fonte | Medalhao (Bronze imutavel, Silver tratada, Gold modelada) |
| fatos com medidas + datas + entidades | Gold em Star Schema |
| dimensoes com hierarquia longa e reuso | Snowflake (8b) |
| muitas fontes, sem chaves, auditoria forte, historico completo | Data Vault 2.0 na Silver (8b) |
| areas de negocio com perguntas proprias | Data Marts sobre a Gold (8b) |
| texto livre, arquivos, volume acima do limite do SGBD do cliente | Lake/Lakehouse em DuckDB + Parquet/Delta (8c) |
| necessidade de horas/minutos | incremental por marca d'agua; CDC por consulta (8d) |

Plataforma: escolhida entre as locais pelo que o cliente ja tem, volume e custo de
licenca; a recomendacao lista as alternativas descartadas e o motivo. Saida na secao
`data_architecture` do ADR (`config/business_solution_analysis.json`) e
`pending_user_decisions` (plataforma, grao, dimensoes, colunas a podar, janela de carga).

## 6. Destino e permissoes

- Fontes: `config/data_sources.json`, sempre somente leitura (sem mudanca).
- Destino: `config/data_targets.json` (modelo em `templates/data_engineering/data_targets.example.json`), com
  credenciais so como nomes de variaveis de ambiente e login com permissao apenas no banco
  de destino. Esquemas por ambiente: `<proj>_<env>_bronze|silver|gold|quarantine`, mais
  `<proj>_<env>_vault` e `<proj>_<env>_mart` quando o modelo usa vault ou marts, e
  `<proj>_meta` (execucoes, objetos criados, rejeicoes e parada).
- Guard de DDL (le o SQL, nao confia no gerador): so CREATE SCHEMA/TABLE/INDEX/VIEW, INSERT,
  DELETE, SELECT e COPY FROM STDIN dentro desses esquemas; DROP TABLE so em dev e so em
  objetos criados pelo mecanismo; DROP VIEW em qualquer ambiente, tambem so em views criadas
  pelo mecanismo (views nao guardam dados); TRUNCATE, UPDATE, GRANT, ALTER SYSTEM, DROP
  SCHEMA e multiplos comandos sao recusados.
- Modelo: `config/data_models/<projeto>.json` (modelo em
  `templates/data_engineering/data_model.example.json`), rascunho ate `confirm`.

Construcao: PostgreSQL (8a), SQL Server e MySQL 8+ (8b) e SQLite (testes e evals), pela
camada de dialeto (`scripts/synapse_lib/data_engineering/dialects.py`). Todos usam aspas
duplas nos identificadores (SQL Server com QUOTED_IDENTIFIER ON, padrao do ODBC; MySQL com
ANSI_QUOTES na sessao), entao o guard le a mesma sintaxe. No SQL Server, esquemas e tabelas
sao criados depois de consultar o catalogo (nao ha IF NOT EXISTS). No MySQL cada esquema do
projeto e um banco: o login precisa de CREATE e escrita so nesses bancos. SQL Server e MySQL
estao validados pelo plano (dry-run com guard) e por testes do SQL gerado; o primeiro build
real fica para depois que a fabrica estiver completa.

## 7. Limites rigidos e parada global

`config/data_engineering_policy.json`:
- 5 milhoes de linhas de origem por execucao (`max_source_rows_per_run`), tabelas por
  execucao, duracao maxima e tamanho do lote;
- quarentena maxima de 2% (conferida a partir de 10 mil linhas; acima dela a carga para e diz a
  regra e a coluna que mais recusaram linhas, sem mostrar valores);
- orcamento de tokens por execucao;
- `python scripts/synapse_de.py halt` grava a parada em `artifacts/data_engineering/HALT`
  (e no esquema meta); o construtor checa a parada no inicio e depois de cada lote;
  `resume` exige aprovador nomeado (`config/cicd_policy.json` approvers.prod).

## 8. Medalhao (8a)

- Bronze: copia da fonte como texto, ja mascarada pelo conector somente leitura, so
  acrescenta (`_batch_id`, `_source`, `_ingested_at`, `_row_hash`). Nunca atualiza nem
  apaga. Leitura em lotes por cursor de streaming (cursor nomeado no PostgreSQL, SSCursor
  no MySQL), sem carregar a tabela em memoria.
- Silver: tipos corretos (numero e data gravados como texto), categorias normalizadas
  (maiusculas/espacos), deduplicacao, PII mascarada ou separada, colunas 100% vazias ou
  constantes podadas so com confirmacao. Cada regra vem do QA (`action` de cada problema).
  Linha que falha vai para `quarantine` com regra e motivo.
  Data zerada (`0000-00-00`, `00/00/0000`) quer dizer "sem data" e vira vazio; data impossivel
  continua na quarentena. Texto so vira numero ou data se as excecoes do perfil couberem no limite
  de quarentena: codigo como `123-SP` em parte das linhas continua texto
  (em coluna com nome de codigo, como filial, basta uma excecao).
- Gold: Star Schema.

## 9. Star Schema (8a)

- Fato: tabela com medidas, datas e referencias; grao declarado e confirmado pelo usuario.
- Dimensoes: entidades e categorias; chave substituta; membro "desconhecido" (-1) para
  referencia nula; SCD tipo 1 por padrao e tipo 2 nas dimensoes marcadas no chat (secao 16).
- Dimensao de datas gerada.
- Relacoes: chaves declaradas ou inferidas pelo catalogo (inferidas exigem confirmacao).
  `vendas.cliente_id` aponta para `clientes.id` ou `clientes.cliente_id`. Cada tabela ligada
  ao fato vira uma dimensao com a chave e as colunas de texto dela (sem as mascaradas).
- Chave unica por tabela (`unique_key`): declarada em `primary_keys` ou com nome de chave e
  conferida pelo QA. Na carga completa, a primeira linha de cada chave fica; repeticao
  identica vai para a quarentena (`repeated_row`) e nao soma duas vezes; chave nula ou a mesma
  chave com outro conteudo reprova o portao `silver_reconciles` e bloqueia staging, porque so
  o dono dos dados sabe qual vale. Corrija na fonte, ou a chave com
  `refine --key TABELA=col1+col2|none`.

Cabecalho e item (pedido e itens do pedido): o fato fica no item, o menor grao, e recebe
cliente, vendedor e data do pedido por `star.fact.header` (dimensoes com `via`, data com
`date_via`). O perfil indica o cabecalho: uma tabela de eventos ligada ao fato, que faz parte
da chave dele ou tem a data que falta. Os totais do pedido ficam na Silver, porque se
repetiriam em cada item. O cabecalho precisa de uma linha por chave: sem isso o modelo e
recusado. No fato incremental, um pedido alterado regrava os seus itens; com o cabecalho em
carga completa, todos os itens sao regravados a cada execucao (prefira carga incremental nele).
O numero da linha (item, parcela) e parte da chave e nunca vira dimensao.

### Do DW aos KPIs (`serve`)

`synapse_de.py serve --project <p>` transforma o modelo aprovado em um dataset
`dw_<fato>` na camada curada (`datasets/curated`): uma linha por linha do fato, com data,
codigos e nomes das dimensoes e medidas. So roda com modelo confirmado e portoes aprovados.
Nao ha tratamento estatistico, porque os dados ja passaram pela Silver e os KPIs precisam ser
iguais ao DW: linhas e totais sao comparados e, se nao baterem, o dataset nao e liberado.
Acima do limite da camada curada (200 mil linhas), publica os meses completos mais recentes
que cabem e informa o periodo; para os indicadores, grava tambem `dw_<fato>_resumo` (abaixo). Se ate 10 linhas concentram metade do total de uma medida, avisa o
dono (provavel erro de digitacao na origem); nada e removido. A tripulacao roda o `serve` depois do build; a pessoa continua
aprovando os KPIs. Rode de novo depois de cada carga, ou com `--env staging|prod`.

Fato acima do limite ganha `dw_<fato>_resumo`: todo o historico por mes e categoria, com o total de
cada medida e o numero de registros, igual ao DW. As dimensoes entram da menor para a maior enquanto
o resumo couber em 100 mil linhas; as que ficam fora sao informadas ao dono. O rascunho de KPIs usa o
resumo, e nao os meses recentes. Quando nem o ultimo mes cabe linha a linha, so o resumo e gravado:
ha painel, mas modelos que precisam das linhas pedem um mart (`config/data_engineering_policy.json#month_summary`).

O `serve` tambem grava `dw_<fato>_por_cliente`: uma linha por cliente, com total comprado, numero
de pedidos, valor medio por pedido e dias desde a ultima compra, sobre todo o historico do DW. Os
dias contam ate a ultima venda registrada, nao ate hoje. O total dos clientes mais as vendas sem
cliente precisa bater com o DW. Sem cliente, data ou valor vendido no fato, o resumo nao e gerado e
o motivo aparece no relatorio (`config/data_engineering_policy.json#customer_summary`).

E grava `dw_<fato>_por_mes` (ou `_por_semana`, com menos de 24 meses completos): total vendido e
pedidos por periodo, para prever vendas. So entram periodos completos; periodo sem venda e zero.
Periodos abertos, vendas sem data e vendas com data depois da carga sao informados a parte, e tudo
somado bate com o DW (`config/data_engineering_policy.json#period_summary`).

## 10. Os 12 portoes de validacao

1. contrato de esquema (colunas e tipos esperados);
2. guard de DDL (so operacoes e esquemas permitidos);
3. conciliacao de contagem fonte x Bronze;
4. conciliacao de somas das medidas Bronze x Gold;
5. unicidade da chave de cada dimensao (SCD 2: chave e valor+versao), dependencia de
   atributos e pais em relacao ao valor, chaves hash do vault unicas;
6. integridade fato -> dimensao (sem orfao; nulo vira membro -1), filho -> pai no Snowflake,
   link e satelite -> hub no vault;
7. taxa de quarentena abaixo do limite;
8. atualidade dentro da janela (respeitando `historical_tables`);
9. idempotencia (a mesma entrada duas vezes seguidas gera o mesmo hash e nenhuma linha nova
   no vault ou no SCD 2; a comparacao e com a execucao construida anterior, porque SCD 2 e
   vault guardam historia);
10. replay de um lote antigo reproduz o resultado (inclusive as chaves hash do vault);
11. justificativa presente em cada mudanca proposta;
12. cotas e parada global respeitadas.

Toda rejeicao vai para o registro de rejeicoes (`<proj>_meta.rejections` e
`artifacts/data_engineering/rejections.jsonl`). Validado nao e aprovado.

## 11. Bancos grandes

- Perfil de volume pelo catalogo antes de qualquer contagem cara.
- QA por blocos de colunas e contagens aproximadas acima de um limite de linhas.
- Leitura e carga em lotes de 50 mil linhas com commit por lote; tabelas acima do limite
  por execucao esperam a carga incremental (8d).

## 12. Recalibracao da nota do QA de dados (aplicada)

Marcacoes (`sensitive_column`, `null_rate_optional`) nao tiram pontos; `critical`, `high`
e problemas de tabela contam inteiros; `medium` e `low` de coluna contam pela densidade.
Dados reais: GCB 57,1 -> 92,2; SAT 49,5 -> 73,9; SANT 54,9 -> 74,6.

### Mudanca na estrutura da fonte (invalidacao em cadeia)

A recomendacao e o modelo guardam a estrutura (tabelas, colunas e tipos, nunca valores) em que se
basearam. Cada perfil novo do QA e comparado com ela (`structure_watch` na politica):

| Mudanca na fonte | Efeito |
|---|---|
| Tabela ou coluna usada pelo modelo sumiu | `confirm`, `build`, `serve`, `stream` e `promote` param; pede `design --force`, que guarda a versao anterior em `artifacts/data_engineering/models_replaced/` |
| Coluna nova ou de outro tipo em tabela do modelo | a confirmacao vence: `promote` espera novo `confirm`; `build` em dev so avisa |
| Qualquer mudanca, inclusive tabela nova | a recomendacao e refeita (a tripulacao roda sozinha) |
| Tabela fora do modelo; `int` para `bigint`; texto maior | nao afeta o modelo |

A Bronze guarda o historico e nunca e refeita: quando a fonte ganha coluna, a tabela ganha a mesma coluna
vazia (`ALTER TABLE ... ADD`, a unica alteracao de tabela que o guard aceita, so em tabela do Synapse).

A mudanca so aparece quando um perfil novo e gerado (`synapse_data.py quality`, `extract` ou a rotina
diaria). O relatorio matinal lista os modelos afetados.

## 13. Comandos

```powershell
python scripts/synapse_data.py quality --source <id>                       # QA antes de tudo
python scripts/synapse_de.py advise  --source <id> [--explain]                # orientador
python scripts/synapse_de.py design  --project <p> --source <id> --target <t> # modelo (rascunho)
python scripts/synapse_de.py suggest --project <p>                           # hierarquias na silver de dev
python scripts/synapse_de.py refine  --project <p> --snowflake dim_filho:dim_pai --attribute dim:coluna \
                                     --scd2 dim --mart nome=medida,...:dim_x,... --vault on   # volta a rascunho
python scripts/synapse_de.py confirm --project <p> --approver "<nome>"       # apos confirmar no chat
python scripts/synapse_de.py plan    --project <p> --env dev                  # dry-run guardado
python scripts/synapse_de.py build   --project <p>                            # dev + 12 portoes
python scripts/synapse_de.py promote --project <p> --to staging|prod --approver "<nome>"
python scripts/synapse_de.py status | rejections | morning | schedule
python scripts/synapse_de.py halt --by "<quem>" --reason "..." | resume --approver "<nome>"
python scripts/synapse_de.py doctor [--target <t>]                           # o que instalar antes de construir
python scripts/synapse_de.py lake optimize|history|vacuum --project <p> --env <e> [...]
python scripts/synapse_de.py refine --project <p> --load vendas=proposal | --load vendas=watermark,watermark=col,key=id,lookback=1,deletes=key_scan
python scripts/synapse_de.py watermark --project <p> [--env dev] [--reset --table <t> --approver "<nome>" --reason "..."]
python scripts/synapse_de.py stream --project <p> [--env dev|staging] [--interval 300] [--cycles N] [--approver "<nome>"]
python scripts/run_evals.py data_engineering
python scripts/run_evals.py lakehouse
python scripts/run_evals.py incremental
```

## 14. Integracao com o Synapse

Como as fases anteriores: politica em `config/`, modulos em
`scripts/synapse_lib/data_engineering/`, eval sintetico ponta a ponta, componente do
harness, gate no CI/CD de todos os universos com dados, QA (tipos e criterios), analisador
(secao `data_architecture`), fabrica (heranca nos projetos gerados), manifest, validador e
registro de livros: implementacao propria (`config/book_registry.json`, entradas
`agentic-data-engineering` e `data-vault-snowflake-marts`), sem livro de referencia registrado.

## 15. Decisoes por projeto (perguntar no chat)

Padrao e plataforma, grao e dimensoes, colunas a podar, janela de carga, banco de destino
e login de escrita (nomes das variaveis de ambiente). Na 8b: hierarquias Snowflake e
atributos, dimensoes SCD 2, marts (areas, medidas e dimensoes) e se o vault fica ligado.

## 16. Fase 8b: Snowflake, SCD 2, Data Marts e Data Vault 2.0

Nenhum portao novo: os 12 portoes passaram a cobrir as novas estruturas (secao 10).

- Snowflake: depois do primeiro build em dev, `suggest` procura dependencias funcionais
  entre as colunas das dimensoes na Silver (cada valor do filho tem um unico pai e o filho
  tem mais valores); para cada filho, o pai mais proximo vai para `proposals.hierarchies`.
  O usuario confirma no chat e `refine --snowflake dim_filho:dim_pai` aplica: o filho guarda
  a chave do pai e o fato referencia so o nivel mais baixo.
- Atributos: `refine --attribute dim:coluna` guarda na dimensao colunas que dependem do
  valor (estrela desnormalizada); a dependencia e checada a cada execucao (portao 5).
- SCD 2: `refine --scd2 dim` (precisa de ao menos um atributo; sem pai Snowflake na 8b). Sem
  UPDATE: cada mudanca de atributo insere uma versao nova (chave maior, `_valid_from`); a
  versao atual e a de maior chave e o fato aponta para ela na carga. O fim de vigencia e
  derivado (proxima versao). Tabela persistente: em dev, se o modelo muda as colunas, ela e
  recriada; em staging/prod a mudanca falha no contrato de esquema.
- Data Marts: views sobre a Gold no esquema `<proj>_<env>_mart`, uma view de fato
  (`<mart>_fact`, so as chaves e medidas da area) e uma por dimensao. O desenho propoe marts
  por area de negocio (palavras-chave em `modeling.marts.areas`, minimo de 2 dimensoes);
  `refine --mart nome=medidas:dimensoes` cria ou troca, `--drop-mart` remove. As views sao
  recriadas a cada execucao, depois da Gold. O portao 4 confere as somas de cada mart.
- Data Vault 2.0: camada `vault` ao lado da Silver, so insercao. Hubs nas colunas com cara de
  identificador (nao sensiveis), link por tabela com dois ou mais hubs, satelite por tabela
  no hub-chave com as colunas descritivas. Chaves hash SHA-256 (decisao do usuario) sobre os
  valores normalizados (trim + maiusculas, partes unidas por `||`), calculadas no Python ao
  gravar a Silver (colunas `_hk_*`, `_lk_*` e `_hd_*`), entao todo dialeto guarda as mesmas
  chaves. Chave de negocio nula vira a chave zero (registro fantasma). Satelite so ganha linha
  quando o hashdiff muda. O desenho liga o vault quando ha muitas tabelas sem relacoes
  declaradas; nos demais casos ele vem desligado e `refine --vault on` liga.
- Qualquer `refine` devolve o modelo a rascunho e muda o hash do modelo: confirme de novo no
  chat antes de promover.

## 17. Fase 8c: Data Lake, Delta Lake e Lakehouse (local)

Sem Spark nem Java: Delta Lake pela biblioteca `deltalake` (delta-rs), consultas pelo DuckDB
e Arrow pelo `pyarrow` (`requirements-lake.txt`). Destino `engine: "lakehouse"` em
`config/data_targets.json`, com `path` numa pasta FORA do repositorio (o `load_target` recusa
pasta dentro do projeto) e sem credenciais.

- Lakehouse: cada camada e um conjunto de tabelas Delta em
  `<lake>/<projeto>/<ambiente>/<camada>/<tabela>`, e o meta em `<lake>/<projeto>/meta`.
  Modelo, comandos, Snowflake, SCD 2, marts, vault e os 12 portoes sao os mesmos dos outros
  destinos: o SQL continua passando pelo guard de DDL e o destino lakehouse o traduz (INSERT
  ... SELECT roda no DuckDB e o resultado e anexado ao Delta; DELETE vira delete do Delta;
  DROP TABLE vira remocao da pasta, so em dev).
- Data Lake (zona bruta): a Bronze e particionada por `_load_date` (arquivos Parquet por data
  de carga). Fontes de arquivo: `engine: "files"` em `config/data_sources.json` le uma pasta de
  CSV, Excel, JSON e Parquet, somente leitura (cada arquivo vira uma tabela; cada aba do Excel
  quando houver mais de uma), com o mesmo QA, mascaramento e auditoria dos bancos.
- Delta Lake: toda escrita e uma versao (time travel; `lake history`). `lake optimize` compacta
  arquivos em qualquer ambiente. `lake vacuum` apaga arquivos antigos de vez: roda em dry-run
  por padrao, exige `--approver` (aprovador nomeado em prod) e retencao minima de 30 dias.
- Guard de caminhos: so escreve em `<lake>/<projeto>/<ambiente>/<camada>` e no meta; remocao so
  em dev e so de tabelas criadas pelo mecanismo. Cada escrita fica no meta `de_writes`.
- Catalogo: ao fim de cada execucao, `<lake>/<projeto>/<ambiente>/catalog.duckdb` recebe uma
  view `delta_scan` por tabela e as views dos marts: e a porta SQL para pessoas e ferramentas
  de BI. Precisa da extensao `delta` do DuckDB, baixada uma vez no primeiro uso; sem internet,
  copie o arquivo da extensao e rode `INSTALL delta FROM '<arquivo>'`. Sem ela, a construcao
  funciona e o registro da execucao informa que o catalogo nao foi publicado.
- Sem transacao entre tabelas: cada escrita Delta e atomica, mas uma execucao que falha deixa
  o lote parcial, que os portoes rejeitam.
- Transformacao de datas: toda data vira UTC sem fuso, venha tipada ou como texto (mesmo valor e
  mesma chave hash do vault em qualquer fonte).

### Referencias de instalacao (antes de construir no cliente)

`python scripts/synapse_de.py doctor [--target <id>]` confere, para o destino escolhido, os
modulos Python, as pecas de sistema e as variaveis de credencial (so os nomes), e mostra os
comandos. Nada e instalado pelo doctor. Fonte: `config/data_engineering_policy.json` -> `install`.

| Destino | Python | Sistema |
|---|---|---|
| postgresql | `pip install "psycopg[binary]"` | banco de destino e login de escrita criados pelo DBA |
| sqlserver | `pip install pyodbc` | ODBC Driver 18 for SQL Server; login com CREATE so no banco de destino |
| mysql | `pip install PyMySQL` | MySQL 8+; login com CREATE e escrita so nos bancos `<projeto>_<ambiente>_<camada>` |
| lakehouse | `pip install -r requirements-lake.txt` | pasta do lake fora do repositorio; extensao `delta` do DuckDB para o catalogo |
| files (fonte) | `pip install -r requirements-lake.txt` | leitura da pasta de origem |

Gate: `python scripts/run_evals.py lakehouse` (12 verificacoes, incluindo a carga incremental com
o merge do Delta). Ele so e pulado, e marcado como pulado, quando o lake nao esta em uso
(bibliotecas ausentes e nenhum destino lakehouse declarado); destino declarado sem as bibliotecas
falha. As views do lakehouse leem os arquivos Parquet da versao atual do Delta com o leitor do
proprio DuckDB.

## 18. Fase 8d: carga incremental, CDC por consulta e micro-lotes

Decisoes do usuario (chat, 2026-12-11): marca d'agua detectada pelo QA e confirmada por tabela;
CDC por consulta sem o CDC nativo do banco; exclusao logica; backfill em fatias de ate 5 milhoes;
Gold por upsert com janela de sobreposicao; micro-lotes locais em dev e staging; vale para todos
os destinos (no lakehouse, o upsert usa o merge do Delta). Fonte: `config/data_engineering_policy.json`
-> `incremental`.

- Proposta: o `design` grava `load_proposal` por tabela a partir do perfil do QA (chave unica e nao
  sensivel; coluna de alteracao sem nulos, pelo nome). A decisao e do usuario no chat:
  `refine --load TABELA=proposal` ou `TABELA=watermark,watermark=col,key=id,lookback=1,deletes=key_scan`,
  `TABELA=cdc,key=id` ou `TABELA=full`. Chave ou marca d'agua sensivel e recusada (chega mascarada).
- Marca d'agua: le so linhas com marca >= ultimo valor menos a janela (padrao 1 dia), em ordem. O
  valor fica no meta `de_watermarks` e so anda quando a execucao inteira foi gravada. Linhas sem
  marca nao sao lidas: o orientador so propoe colunas sem nulos.
- Backfill: acima de 5 milhoes de linhas a primeira carga continua em fatias (sem janela entre
  fatias); `stream` roda as fatias em sequencia. Mais de 5 milhoes de linhas com a mesma marca para
  a execucao.
- CDC por consulta: le a tabela inteira (cabe no limite) e compara hash da chave e hash da linha:
  insercoes, atualizacoes e exclusoes. Marca d'agua com `deletes=key_scan` le so as colunas da chave
  (ate 10 milhoes) para achar exclusoes.
- Silver guarda a versao atual por chave (`_key_hash`); linhas iguais sao ignoradas (nao vao a
  Bronze). Exclusao na fonte vira `_deleted = 1` e `_changed_at` na Silver e na Gold: nada e apagado
  fisicamente; os marts mostram so linhas vivas. Chave nula ou duplicada vai para a quarentena
  (`null_key`, `duplicate_key`).
- Upsert: delete + insert por chave na mesma transacao (nenhum UPDATE ou MERGE passa pelo guard);
  no lakehouse, o merge do Delta (um commit atomico).
- Gold: dimensoes SCD 1 mantem as chaves (valor novo ganha a proxima chave, atributo alterado
  substitui a linha com a mesma chave); o fato recebe upsert das chaves alteradas na execucao e
  aponta para a versao da dimensao vigente na carga. SCD 2 e Vault continuam so por insercao.
- Portoes: Bronze = lidas - iguais + excluidas; Silver + quarentena = Bronze do lote; replay confere
  as exclusoes; idempotencia: execucao sem mudanca na fonte deixa a Gold igual. A quarentena de 2% e
  julgada sobre as linhas lidas a partir de 100 linhas; micro-lotes menores so informam a taxa.
- Reset da marca d'agua: `watermark --reset` forca releitura completa (linhas iguais continuam
  ignoradas); exige `--approver` e `--reason`, aprovador nomeado em prod.
- Micro-lotes: `stream` roda cargas incrementais em loop (padrao 300 s, minimo 60 s), cada ciclo
  com os 12 portoes; para com halt, portao reprovado ou Ctrl+C. So dev e staging (staging com
  modelo confirmado e aprovador); prod so por promocao aprovada. Sem Kafka e sem servico: quem
  agenda e o usuario.
- Em dev, mudar a carga de uma tabela recria a Silver e a Gold dela; fora de dev, um layout diferente
  para a execucao (refaca com o DBA).

Gate: `python scripts/run_evals.py incremental` (12 verificacoes).
