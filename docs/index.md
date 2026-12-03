# pydatalake

![Supported Python versions](https://shields.io/badge/python-3.11_|_3.12_|_3.13_|_3.14-green?logo=python)
[![CI](https://github.com/intuit/pydatalake/actions/workflows/ci.yml/badge.svg)](https://github.com/intuit/pydatalake/actions/workflows/ci.yml)

Write one notebook, run it anywhere. **pydatalake** gives you a single `DataFetcher` API that
queries **AWS Athena** locally and **Spark SQL** in Databricks — with automatic SQL dialect
transpilation, [narwhals](https://narwhals-dev.github.io/narwhals/) DataFrames, and zero
code changes between environments.

![pydatalake architecture](assets/diagrams/architecture.svg)

## Features

- **Unified API** — `DataFetcher` and `DataWriter` work identically in local IDEs and Databricks notebooks
- **Multiple backends** — SQL warehouse (default), Athena, remote Spark cluster, DuckDB (reads S3 directly), or BigQuery (local/IDE only)
- **SQL transpilation** — Spark SQL by default (`sql_dialect="spark"`); auto-transpiled to the target engine via [sqlglot](https://github.com/tobymao/sqlglot)
- **Async support** — Run queries asynchronously with `sql_async`, including concurrent execution via `asyncio.gather`
- **Auto-fallback** — If the primary backend fails with a permission error, automatically retries on the fallback backend
- **Artifact management** — Upload and download files to/from S3
- **CLI tools** — Login wizard, remote execution, notebook format conversion

## Quick example

```python
from pydatalake import DataFetcher

fetcher = DataFetcher()
df = fetcher.sql("SELECT * FROM my_table")
print(df)
```

This works identically in your local IDE and in a Databricks notebook — no code changes needed.

## Next steps

- [Getting Started](getting-started.md) — Install, authenticate, and run your first query
- [User Guide](user-guide/backends.md) — Learn about backends, SQL transpilation, and more
- [API Reference](reference/index.md) — Full auto-generated API documentation
