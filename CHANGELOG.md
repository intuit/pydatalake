# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Entries after 0.1.0 are generated from pull request titles by
[git-cliff](https://git-cliff.org).

<!-- git-cliff: end of header -->

## 0.3.4 - 2026-12-22

### Added

- Public names for the helpers a site module calls ([#57](https://github.com/intuit/pydatalake/pull/57))


## 0.3.3 - 2026-12-15

### Added

- Login --preset and pdl presets; site hooks for login and upgrade ([#40](https://github.com/intuit/pydatalake/pull/40))


## 0.3.2 - 2026-12-15

### Added

- **Breaking:** Site hooks for cluster context setup, direct reads and messages ([#33](https://github.com/intuit/pydatalake/pull/33))


## 0.3.1 - 2026-12-15

### Added

- Site credential validator and strict default profile ([#31](https://github.com/intuit/pydatalake/pull/31))


## 0.3.0 - 2026-12-14

### Added

- Query refusal errors, site fetcher options and CLI warnings ([#26](https://github.com/intuit/pydatalake/pull/26))
- **Breaking:** Site hooks for cluster queries, direct reads and cluster ranking ([#27](https://github.com/intuit/pydatalake/pull/27))
- **Breaking:** Update check and package index; remove the MCP server ([#28](https://github.com/intuit/pydatalake/pull/28))
- MacOS menubar status via SwiftBar ([#29](https://github.com/intuit/pydatalake/pull/29))

### Fixed

- Duckdb iceberg and access-denied handling, config escaping ([#25](https://github.com/intuit/pydatalake/pull/25))


## 0.2.0 - 2026-12-14

### Added

- Add site customization for extensibility ([#3](https://github.com/intuit/pydatalake/pull/3))
- Add query validator extensions ([#4](https://github.com/intuit/pydatalake/pull/4))
- **Breaking:** Call `credential_refresher` with the keyword arguments `aws_profile`, `aws_account_id` and `aws_role`; existing refreshers must be updated ([#5](https://github.com/intuit/pydatalake/pull/5))
- Allow site skills to overridden ([#7](https://github.com/intuit/pydatalake/pull/7))
- Improve cluster selection and aws cred state probe ([#9](https://github.com/intuit/pydatalake/pull/9))
- Add network auth for status ([#16](https://github.com/intuit/pydatalake/pull/16))
- Support --live status ([#17](https://github.com/intuit/pydatalake/pull/17))

### Fixed

- Footer and artifact creds ([#6](https://github.com/intuit/pydatalake/pull/6))

### Documentation

- Site customization ([#8](https://github.com/intuit/pydatalake/pull/8))


## 0.1.0

Initial open-source release.

`pydatalake` gives you one `DataFetcher` API that runs identically on your laptop
and inside Databricks, so a notebook or script moves between them with no code
changes.

### Added

- **Five backends** — Databricks SQL warehouse, Databricks remote Spark cluster,
  Spark (in-notebook), AWS Athena, DuckDB (reads S3 Parquet/Delta directly via the
  Glue catalog), and Google BigQuery.
- **Automatic environment detection** — Spark is used inside a Databricks notebook,
  the configured local backend everywhere else.
- **SQL transpilation** via [sqlglot](https://github.com/tobymao/sqlglot): write
  Spark SQL and have it rewritten for the target engine (`spark`, `trino`, `duckdb`,
  `bigquery`).
- **[narwhals](https://narwhals-dev.github.io/narwhals/) DataFrames** for a single
  API across pandas-eager and lazy frames, plus `show()`, `to_pandas()`, `count()`.
- **Backend fallback** — retry on a secondary backend when the primary fails with a
  permission error.
- **Async queries** — `sql_async()` with `asyncio.gather` for concurrent execution.
- **`DataWriter`** for writing DataFrames back to tables, and `DataModifier` for
  intentional DDL/DML.
- **Read-only enforcement** — `DataFetcher` refuses anything but read statements.
- **Opt-in PII guard** — register decryption UDFs via `PYDATALAKE_SENSITIVE_UDFS` and
  queries calling them are refused for non-interactive (AI agent) callers.
- **CLI** (`pydatalake` / `pdl`) — `login`, `auth`, `query`, `table`, `describe`,
  `columns`, `part-cols`, `ls-tables`, `ls-databases`, `ping`, `status`, `run`,
  `shell`, `jdbc-setup`, `to-dbx`/`to-local`, `install-mcp`, `install-skills`.
- **Notebook magics** — `%%sql` and friends.
- **Remote execution** — run Python on a Databricks cluster (`RemoteSession`), with
  figure and rich-display passthrough.
- **Google Sheets I/O** — `read_gsheet()` / `to_gsheet()`.
- **Artifact helpers** — `upload_artifact()` / `download_artifact()` for S3.
- **Agent skills** — `pydatalake-lib` (Python API) and `pydatalake-cli` (terminal
  surface) install into Claude Code and Cursor, plus an MCP server.
- **Team presets** — share one config across a team via a user-supplied
  `~/.pydatalake-teams.toml` (override with `PYDATALAKE_TEAMS_FILE`).
