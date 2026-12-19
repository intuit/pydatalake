# Agent Guidelines for pydatalake

## Project Overview

`pydatalake` is a Python library that lets data scientists write one notebook/script that runs both locally (via AWS Athena) and in Databricks (via Spark SQL). It auto-detects the environment, transpiles SQL between dialects, and returns narwhals DataFrames for a unified API.

## Architecture

```
DataFetcher (pydatalake/core/_fetcher.py)     DataWriter (pydatalake/core/_writer.py)
  ├── Environment detection (sql/_env.py)       ├── Environment detection (sql/_env.py)
  ├── SQL transpilation via sqlglot             ├── Schema resolution (schema.table_name)
  └── Backend delegation (strategy pattern)     └── Backend delegation (strategy pattern)
        ├── AthenaBackend          — local, Athena           ├── AthenaBackend   — no-op passthrough
        ├── SparkBackend           — Databricks, Spark        ├── SparkBackend    — saveAsTable (parquet+snappy)
        ├── DatabricksRemoteBackend — sparkremote backend     └── DatabricksRemoteBackend — no-op passthrough
        ├── DatabricksSQLBackend   — SQL warehouse via databricks-sql-connector
        └── DuckDBBackend          — local, reads S3 via Glue catalog
```

**Backend contract:** All read logic lives in `Backend.execute()` / `execute_async()`. All write logic lives in `Backend.write()`. `DataFetcher` and `DataWriter` are thin orchestrators — they resolve inputs (table names, SQL transpilation) and delegate to the backend. **Never put backend-specific logic (Spark calls, awswrangler calls) in `_fetcher.py` or `_writer.py`.**

### Key design decisions
- **Lazy imports**: `awswrangler`, `boto3`, and `pyspark` are imported inside methods, not at module level. This ensures each backend only requires its own dependencies.
- **narwhals wrapping**: All backends return `nw.from_native(df)`. Athena returns `nw.DataFrame` (eager/pandas), Spark returns `nw.LazyFrame`. Use `to_pandas()` from `pydatalake` for a consistent pandas conversion.
- **`database` parameter**: Defaults to `"default"` for Athena. SparkBackend defaults to `None` (no `setCurrentDatabase` call) because Databricks users typically use fully-qualified table names.
- **`sql_dialect="spark"`**: Transpilation is on by default — Spark SQL is auto-transpiled to the target dialect. Set to `"trino"` for Trino SQL, or `None` to disable transpilation.
- **`Backend.write()` default**: The base class provides a no-op `write()` that logs a warning. Non-Spark backends (Athena, DatabricksRemote) inherit this automatically. Only `SparkBackend` overrides it with real write logic.

## File Map

### Root (orchestration & cross-cutting)

| File | Purpose |
|---|---|
| `pydatalake/__init__.py` | Public exports: `DataFetcher`, `DataModifier`, `DataWriter`, `MutationNotAllowedError`, `QueryRefusedError`, `SensitiveDataAccessError`, `show`, `to_pandas`, `count`, `upload_artifact`, `download_artifact`, `Broadcast`, `portable_udf`, `portable_apply`, `local_to_dbx`, `dbx_to_local`, `SqlDialect`, `auth_databricks` |
| `pydatalake/core/_fetcher.py` | `DataFetcher` class — main entry point, delegates to backends. Enforces read-only SQL via `validate_read_only()` in `_prepare_query()`. Supports `fallback_backend` (multi-backend fallback on access errors), `sql_server_hostname`/`sql_http_path` overrides, Athena config resolution via `_resolve()` |
| `pydatalake/core/_modifier.py` | `DataModifier` class — `DataFetcher` subclass that skips read-only SQL validation. For intentional DDL/DML operations. Not documented in SKILL.md (agents don't see it) |
| `pydatalake/core/_writer.py` | `DataWriter` class — writes DataFrames to tables (Spark only; passthrough on other backends) |
| `pydatalake/core/_dataframe.py` | `show()`, `to_pandas()`, `count()` — cross-environment display, pandas conversion, and row counting |
| `pydatalake/core/_artifact.py` | S3 upload/download helpers (local only) |
| `pydatalake/core/_cache.py` | Disk-based query cache (parquet files keyed by query hash) |
| `pydatalake/_site.py` | Loads the optional `pydatalake_site` module and holds `query_validators`. The supported extension points are listed in `docs/user-guide/site-customization.md` and guarded by `tests/test_site_api.py`; update both when one changes |
| `pydatalake/_constants.py` | Centralized default constants (database, workgroup, region, AWS account, etc.) |
| `pydatalake/compat.py` | `Broadcast`, `portable_udf`, `portable_apply` — cross-environment helpers for UDFs and broadcast variables |
| `pydatalake/cli/` | CLI package (`pydatalake` command) — submodules: `_login.py`, `_query.py`, `_columns.py`, `_teams.py`, etc. |
| `pydatalake/auth.py` | AWS credential verification via the boto3 chain (local only). `credential_refresher` and `credential_validator` are optional hooks for a site-specific SSO helper |
| `pydatalake/exceptions.py` | `AuthenticationError`, `BinaryNotFoundError`, `RemoteExecutionError`, `ClusterNotRunningError`, `QueryRefusedError` (base of `MutationNotAllowedError` and `SensitiveDataAccessError`; shown to the user as written), `DirectS3AccessDeniedError` |

### `sql/` subpackage (SQL query utilities)

| File | Purpose |
|---|---|
| `pydatalake/sql/_env.py` | `is_databricks()`, dialect detection helpers |
| `pydatalake/sql/_validate.py` | `validate_read_only()` — SQL statement classification via sqlglot AST + keyword fallback. Enforces read-only allowlist |
| `pydatalake/sql/_transpile.py` | `transpile_query()` — sqlglot wrapper for Spark<->Trino |
| `pydatalake/sql/query.py` | `apply_limit()` — appends LIMIT clause |

### `dbx/` subpackage (Databricks integration)

| File | Purpose |
|---|---|
| `pydatalake/dbx/_config.py` | User-level config (`~/.pydatalake.toml`) — `[databricks]` section for cluster/profile/host, `[databricks_sql]` section for SQL warehouse, `[athena]` section for Athena. Provides `get()`, `get_section()`, `update()`, `get_athena_config()`, `update_athena()`, `_migrate_legacy_keys()` |
| `pydatalake/dbx/_convert.py` | Local ↔ Databricks notebook format conversion (`local_to_dbx`, `dbx_to_local`) |
| `pydatalake/dbx/_oauth.py` | In-context Databricks OAuth PKCE flow for non-interactive shells (AI agents, IDEs) |
| `pydatalake/dbx/_dbx_sql.py` | `DatabricksSQLExecutor` — Execute SQL on remote Databricks cluster via Command Execution API, return pandas DataFrame |
| `pydatalake/dbx/_remote_exec.py` | `run_on_databricks()` — execute Python on a Databricks cluster via Command Execution API |

### `backends/` subpackage

| File | Purpose |
|---|---|
| `pydatalake/backends/base.py` | `Backend` ABC, `BackendStr` type (`"sparkremote"`, `"sqlwarehouse"`, `"athena"`, `"duckdb"`), `SqlDialect` type (`"spark"`, `"trino"`, `"duckdb"`) |
| `pydatalake/backends/athena.py` | `AthenaBackend` — Athena via awswrangler, handles auth |
| `pydatalake/backends/spark.py` | `SparkBackend` — Spark SQL via SparkSession |
| `pydatalake/backends/dbxremote.py` | `DatabricksRemoteBackend` — Backend that queries via `DatabricksSQLExecutor` |
| `pydatalake/backends/dbxsql.py` | `DatabricksSQLBackend` — SQL warehouse via `databricks-sql-connector` (Thrift + CloudFetch) |
| `pydatalake/backends/duckdb.py` | `DuckDBBackend` — Reads S3 Parquet/Delta directly via DuckDB, resolves tables through AWS Glue catalog |

## Development Commands

All commands use `poetry run` or `tox`:

```shell
# Install all dependencies
poetry install --all-extras

# Run tests
poetry run pytest tests/ -v

# Run lint (isort + black + ruff)
poetry run tox -e lint

# Run full tox suite (lint + all python versions)
poetry run tox

# Lock after changing pyproject.toml
poetry lock
```

## Linting Rules

- **black**: line-length 100, target py311-py314
- **isort**: profile "black"
- **ruff**: line-length 100, target py311
- Run `poetry run tox -e lint` before committing — CI will fail otherwise

## Testing Conventions

- Tests live in `tests/` and use `pytest` with `pytest-asyncio`
- Mock `pyspark` via `patch.dict(sys.modules, ...)` since it's not installed locally
- Mock `awswrangler` and `boto3` at the backend level (e.g. `patch("awswrangler.athena.read_sql_query")`)
- Backend tests verify that results are `narwhals.DataFrame` instances
- Fetcher tests use mock backends (`MagicMock(spec=Backend)`) to avoid real AWS/Spark calls
- **Prefer `patch.object` over string-based `patch()` when mocking module-level attributes** (e.g. `_config`), especially inside `patch.dict("sys.modules", ...)` blocks. String-based `patch("pkg.mod._attr")` resolves the module through `sys.modules` at call time, so it can silently miss when `sys.modules` is patched. Use `import pkg.mod as _mod; patch.object(_mod, "_attr", mock)` instead.

## Agent Skills

Two skills ship in the wheel under `pydatalake/.agents/skills/`, synced per tool by
`pydatalake/_skill_sync.py`:

- **`pydatalake-lib/`** — the in-code Python API skill, synced to **both Claude Code and Cursor**.
  Its `references/` are the single source of the library docs.
- **`pydatalake-cli/`** — the self-contained CLI-surface skill (terminal commands + auth/connection
  bootstrap + thin `--help`-anchored refs), also synced to **both Claude Code and Cursor**. Never
  duplicate the library references into this skill — they live only under
  `pydatalake-lib/references/`.
- **Cursor rule** — `pydatalake/.agents/rules/pydatalake.mdc` is a small Cursor rule (`.mdc` frontmatter,
  `alwaysApply: true`) routing data tasks to `pydatalake-cli` over the Databricks MCP. It is
  installed into `.cursor/rules/` (Cursor target only) by `_install_cursor_rule` in `_skill_sync.py`
  and removed by `_uninstall_cursor_rule`. It follows the same scope as the skills — `~/.cursor/rules/`
  globally or `./.cursor/rules/` per project.

A site module can change what is synced: `_skill_sync.skills` maps each tool to its skills
(`{tool: {skill name: source directory}}`) and `_skill_sync.cursor_rule` is the rule file. Set
them from `pydatalake_site.cli`, since only the CLI syncs skills.

**Whenever you change the public API** — new parameters, new functions, changed behavior, new
backends, renamed exports — **update `pydatalake-lib/SKILL.md` to match.** Whenever you change the
**CLI** (new commands/flags, changed auth flow), **update `pydatalake-cli/SKILL.md`.** This includes:
- New or changed `DataFetcher` parameters
- New public functions exported from `pydatalake/__init__.py`
- Changes to return types or DataFrame handling
- New backends or backend parameters
- New rules or pitfalls users should know about

Both SKILL.md files are included in the published wheel, so outdated content will mislead agents
working with the installed package.

## Documentation

The docs site is built with MkDocs + Material theme + mkdocstrings (auto-generates API reference from docstrings).

```shell
# Install docs dependencies
poetry install -E docs

# Build (strict mode — fails on warnings)
poetry run mkdocs build --strict

# Preview at localhost:8000
poetry run mkdocs serve
```

- Config: `mkdocs.yml`
- Hand-written pages: `docs/`
- API reference auto-generation: `scripts/gen_ref_pages.py` (runs at build time via mkdocs-gen-files)
- Deployment: `.github/workflows/docs.yml` deploys the site to GitHub Pages (https://intuit.github.io/pydatalake/) after each successful release, built from the newest release tag. Re-run it from the Actions tab to redeploy

## Configuration

No deployment-specific values ship with the package. Every default in
`pydatalake/_constants.py` is either a neutral placeholder or `None`; workspace hosts, AWS
accounts, IAM roles and BigQuery projects must be configured by the user via
`pydatalake login`, `~/.pydatalake.toml`, or a user-supplied team presets file
(`~/.pydatalake-teams.toml`, overridable with `PYDATALAKE_TEAMS_FILE`). Do not reintroduce a
real hostname or account ID as a default — `tests/test_constants.py` asserts against it.

## Important Constraints

- **`version`** in pyproject.toml and `CHANGELOG.md` are updated by the `Prepare release` workflow (git-cliff, from PR titles). Do not edit either by hand; use a conventional-commit PR title, with `!` for a breaking change
- `awswrangler` is an optional dependency (`[local]` extra), not a base dependency
- `pyspark` is never a declared dependency — it's provided by the Databricks runtime. Do not add it to `pyproject.toml` (not even as a dev/test dependency — tests mock it via `MagicMock`).
- Python version support: >=3.11, <4.0
