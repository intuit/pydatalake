# The Library

Use the Python library when you're writing notebooks or scripts that query data. It handles environment detection, SQL dialect differences, and DataFrame compatibility so your code runs identically in your IDE and in Databricks.

---

## Backend matrix

| `backend=` | Local (IDE) | Databricks |
|---|---|---|
| `"sqlwarehouse"` (default) | Databricks SQL warehouse | Spark (native) |
| `"athena"` | Athena | Spark (always) |
| `"sparkremote"` | Remote Databricks cluster | Spark (always) |
| `"duckdb"` | DuckDB (reads S3 via Glue catalog) | Spark (always) |
| `"bigquery"` | Google BigQuery | Spark (always) — see note |

!!! note
    In Databricks, the `backend` parameter is always ignored — Spark is used regardless. This means you can set `backend="sqlwarehouse"` for local dev and it silently does the right thing when the notebook runs in Databricks. **`bigquery` is a local/IDE-only backend:** in a Databricks notebook the request falls through to Spark like any other backend, and BigQuery is **not** reachable from the Databricks Spark runtime. Query BigQuery from your local IDE (or the `pdl` CLI), not from inside a Databricks notebook.

!!! tip "BigQuery is a separate cloud (local/IDE only)"
    BigQuery lives in Google Cloud, a separate cloud from the other backends. From your **local IDE** (or the `pdl` CLI), use `DataFetcher(backend="bigquery")` (or `pdl query ... -b bigquery`) for BigQuery queries; tables are BigQuery `dataset.table` refs (e.g. `my_dataset.my_table`). There is no cross-cloud fallback, and (per the note above) the backend is ignored inside Databricks.

## Auto-fallback

When a query fails with an access or permission error, pydatalake automatically retries it on a fallback backend — **enabled by default**. This means queries don't fail just because a table isn't accessible from one backend.

The default fallback is `"athena"` (auto-disabled if no Athena config exists). You can change it or disable it:

```python
# Default — Athena fallback (auto-disabled if no athena config)
fetcher = DataFetcher()

# Use a remote Spark cluster as fallback instead
fetcher = DataFetcher(fallback_backend="sparkremote")

# Disable fallback entirely
fetcher = DataFetcher(fallback_backend=None)
```

## SQL dialect transpilation

By default, `sql_dialect="spark"` — pydatalake assumes your SQL is Spark SQL and transpiles it to the target engine's dialect automatically. If you write Trino SQL natively, set `sql_dialect="trino"` so pydatalake transpiles it to Spark for Databricks. Set `sql_dialect=None` to skip transpilation entirely (standard SQL only). Powered by [sqlglot](https://github.com/tobymao/sqlglot).

| You write (Spark SQL) | pydatalake runs locally (Trino) |
|---|---|
| `LATERAL VIEW EXPLODE(tags) t AS tag` | `CROSS JOIN UNNEST(tags) AS t(tag)` |
| `STRING` | `VARCHAR` |
| `date_format(ts, 'yyyy-MM-dd')` | Trino-compatible pattern |

## Query caching

Three caching layers are enabled by default for local development:

| Layer | Default TTL | Backends | What it does |
|---|---|---|---|
| Disk cache | 5 minutes | All | Stores results as parquet in `/tmp` |
| Client-side cache | 5 minutes | Athena only | awswrangler reuses cached Athena results |
| Server-side reuse | 60 minutes | Athena only | Athena returns results from a previous execution |

All active out of the box. Call `fetcher.clear_cache()` to clear the disk cache for fresh results.

---

## DataFetcher — Read data

The primary interface for querying data. Supports SQL strings, table-name lookups, and async variants. Returns [narwhals](https://narwhals-dev.github.io/narwhals/) DataFrames (a lightweight compatibility layer over pandas and Spark) — use `to_pandas(df)` when you need a pandas DataFrame.

!!! note
    Queries have a default `limit=10000` rows locally to prevent accidental full-table scans. Pass `limit=0` to fetch all rows, or set a specific limit: `fetcher.sql(query, limit=50000)`.

```python
from pydatalake import DataFetcher

fetcher = DataFetcher()

# SQL query
df = fetcher.sql("SELECT * FROM my_schema.my_table WHERE status = 'active'")

# Table lookup with Django-style filters (no SQL needed)
df = fetcher.table("my_schema.my_table", columns=["id", "name"], status="active")

# Async queries
df = await fetcher.sql_async("SELECT * FROM my_table")

# Multiple concurrent queries
import asyncio

tasks = [fetcher.sql_async(q) for q in queries]
results = await asyncio.gather(*tasks)
```

### Inspecting table schema

Use `describe()` to get the full schema of a table as a DataFrame:

```python
# Returns a narwhals DataFrame with columns like col_name, data_type, comment
schema = fetcher.describe("my_schema.my_table")
```

Column names in the result vary by backend (Databricks returns `col_name`, `data_type`, `comment`; Athena returns `col_name`, `data_type`). Use `fetcher.columns("schema.table")` if you only need a list of column names.

### Listing databases and tables

Discover available datasets and tables without knowing names up front. **BigQuery only** today — `database` maps to a BigQuery dataset; other backends raise `NotImplementedError`.

```python
fetcher = DataFetcher(backend="bigquery")

dbs = fetcher.list_databases()  # dataset IDs in the configured project
tables = fetcher.list_tables("my_dataset")  # tables within a dataset

# Async variants
dbs = await fetcher.list_databases_async()
tables = await fetcher.list_tables_async("my_dataset")
```

### Random sampling

By default, `LIMIT` returns the first N rows scanned — typically in partition or file order, not a representative sample. This is fine for previewing data, but misleading for analysis or model training where you need an unbiased cross-section.

Set `random_sample=True` to get a uniform random sample instead:

```python
# Get 500 random rows
df = fetcher.sql("SELECT * FROM events", limit=500, random_sample=True)

# Works with table() too
df = fetcher.table("my_schema.events", limit=500, random_sample=True)
```

!!! note
    `random_sample=True` requires `limit` to be set. It wraps the query with `ORDER BY RAND() LIMIT N`. On large tables an unbounded random sample is expensive — it forces a full scan and sort — so keep `limit` as small as your analysis allows.

## DataWriter — Write data

Write DataFrames back to tables. Writes are executed in Spark/Databricks; on other backends the call is a no-op (logs a warning).

```python
from pydatalake import DataWriter

writer = DataWriter(schema="analytics")
writer.write(df, "my_output_table", mode="overwrite")
```

## Cross-environment utilities

| Function | What it does |
|---|---|
| `show(df)` | Displays in the best format for the environment (rich display in Databricks, HTML in Jupyter, text in terminal) |
| `to_pandas(df)` | Consistent pandas conversion regardless of DataFrame type |
| `count(df)` | Row count that works across all backends |
| `upload_artifact(...)` | Upload files to S3 |
| `download_artifact(...)` | Download files from S3 |
| `Broadcast(obj)` | Broadcast variable — real `sc.broadcast()` in Databricks, passthrough locally |
| `portable_udf(schema)` | Decorator: `pandas_udf` in Databricks, direct callable locally |
| `portable_apply(df, udf, ...)` | Apply a portable UDF to a DataFrame in both environments |
| `local_to_dbx(content)` | Convert local script content to Databricks notebook format |
| `dbx_to_local(content)` | Convert Databricks notebook content to local format |
