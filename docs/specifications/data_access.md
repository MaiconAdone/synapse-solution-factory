# Read-Only Data Access Specification

Applies to every universe. Source of truth: `config/data_sources_policy.json`.
Implementation: `scripts/synapse_lib/connectors/` and the CLI `scripts/synapse_data.py`.

## Scope

Company databases are read to find data problems, organize data and build
solutions (analysis, ML, chatbots, agents). Access is **read-only**: there is no
write operation anywhere in the connectors.

Supported engines: SQL Server (`pyodbc`), PostgreSQL (`psycopg`), Oracle
(`oracledb`), MySQL (`PyMySQL`) and Firebird (`firebird-driver`, read-only
transactions by TPB; tables have no schema, so allowlist plain names). SQLite (standard library) serves local files
and tests. Drivers are installed only in the projects that use them
(`python scripts/synapse_data.py engines` shows the install command).

## Sources

Each project declares its sources in `config/data_sources.json`, created from
`templates/data_access/data_sources.example.json`:

- `engine`, host, port, database (or `service_name` for Oracle, `path` for SQLite);
- `user_env` / `password_env`: **names** of environment variables. Users and
  passwords never appear in files, logs, traces or prompts; a source with
  `user`, `password`, `token` or `connection_string` keys is rejected;
- `allowed_tables`: allowlist (`schema.tabela` or `schema.*`); anything else is refused;
- `named_queries`: SELECTs with `:parametros`, validated when the file is loaded.

Use a login with read-only grants (e.g. `db_datareader`), preferably on a read
replica or warehouse, never on the transactional primary.

## Three read-only layers

1. **SQL guard** (`guard.py`): exactly one statement starting with SELECT or WITH;
   write/admin keywords refused even inside CTEs (`INSERT`, `UPDATE`, `DELETE`,
   `MERGE`, `DROP`, `ALTER`, `EXEC`, `INTO`, `FOR UPDATE`, `xp_cmdshell`, …);
   comments and string literals ignored for checks; only allowlisted tables.
2. **Read-only session** (`engines.py`): PostgreSQL `default_transaction_read_only`,
   MySQL `SET SESSION TRANSACTION READ ONLY`, Oracle `SET TRANSACTION READ ONLY`,
   SQL Server `ApplicationIntent=ReadOnly`, SQLite `mode=ro`; every query ends with
   a rollback and nothing is ever committed.
3. **Read-only login** required by the policy.

Parameters are always bound (`:nome` converted to each driver's paramstyle), never
concatenated. Rows are capped (`max_rows`), samples are capped (`sample_rows`) and
queries have a timeout. When the statistics of a wide, big table exceed it, the profile
splits the counts by column; what still does not fit is described by the sample only. MySQL
sessions also raise `net_write_timeout`, so a streamed load survives a slow target.

## Masking and audit

Columns whose names look sensitive (CPF, e-mail, telefone, salário, endereço…)
return `<masked>`; string values pass the secrets/PII redaction of the runtime
guard. Every access is appended to `artifacts/data_access/audit.jsonl` with
source, kind, query hash, row count and duration - never row values,
credentials or parameters.

## Agents

Agents (IA, Chatbolt and Hybrid universes) reach data only through the MCP tool
gateway (`SYNAPSE_TOOL_HANDLERS=scripts.synapse_lib.connectors.mcp_handlers`) and only with
catalog tools and named queries: `db_list_tables`, `db_describe_table`,
`db_sample_rows`, `db_run_named_query`. Ad-hoc SQL is for humans through the CLI.

## CLI

```powershell
python scripts/synapse_data.py engines
python scripts/synapse_data.py validate
python scripts/synapse_data.py tables   --source <id>
python scripts/synapse_data.py describe --source <id> --table <schema.tabela>
python scripts/synapse_data.py sample   --source <id> --table <schema.tabela>
python scripts/synapse_data.py named    --source <id> --name <consulta> --param chave=valor
python scripts/synapse_data.py query    --source <id> --sql "SELECT ..."
```

## Connections

- Analyzer: section `data_access` in the ADR with the engines mentioned and the
  decisions to ask the user (sources, allowlist, credential variable names,
  read replica).
- Harness: component `data_access` (all universes).
- Next phases: data profiling and data QA, curated data layers, the Analysis
  universe and data-driven solution recommendation build on these connectors.

## Source options

- `sensitive_columns`: extra column names or fragments masked for this source,
  on top of the policy patterns (e.g. person names, vehicle plates, student ids).
  `=NAME` matches the whole column name only (`=SEGURADO` does not mask `SEGURADORA`);
  `^NAME` matches the start (`^tel_` masks `TEL_01`, not `hotel_id`).
- `optional_columns`, `historical_tables` and `pii_scan_exclude`: data QA calibration, see
  `docs/specifications/data_quality.md`.
- `trust_server_certificate` (SQL Server): accept a self-signed certificate on
  local or test instances only; the connection stays encrypted. Default false.
