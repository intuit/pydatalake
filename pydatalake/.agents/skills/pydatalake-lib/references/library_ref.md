# pydatalake Library Reference

Complete API reference for pydatalake. Consult specific sections as needed.

---

## DataFetcher

```python
from pydatalake import DataFetcher

fetcher = DataFetcher(
    database="analytics",  # Default DB for unqualified tables (Athena only)
    sql_dialect="spark",  # Transpile from this dialect ("spark", "trino", or None)
    data_source="AwsDataCatalog",  # Athena data source (ignored in Databricks)
    workgroup="primary",  # Athena workgroup (ignored in Databricks)
    aws_profile="default",  # AWS profile; "default" = standard AWS credential chain (ignored in Databricks)
    region="us-west-2",  # AWS region (ignored in Databricks)
    auto_auth=True,  # Auto-authenticate (Athena only)
    session=None,  # Inject a boto3.Session for headless Athena auth (see below); Athena only
    backend=None,  # "sqlwarehouse" (default) | "athena" | "sparkremote" | Backend instance
    fallback_backend="athena",  # Retry backend on access denied (None to disable)
    dbx_cluster_id=None,  # Override cluster ID for sparkremote/fallback
    dbx_profile=None,  # Override Databricks CLI profile
    dbx_host=None,  # Override Databricks workspace URL
    query_cache_seconds=300,  # Disk parquet cache TTL (seconds, None to disable)
    query_cache_dir=None,  # Cache directory (default: $TMPDIR/pydatalake_cache)
    athena_cache_seconds=300,  # Client-side cache TTL (seconds, None to disable)
    athena_result_reuse_minutes=60,  # Server-side Athena result reuse (minutes, None to disable)
    sql_server_hostname=None,  # Override SQL warehouse hostname
    sql_http_path=None,  # Override SQL warehouse HTTP path
)
```

### Parameter resolution order

All Athena/AWS parameters: **explicit param > `[athena]` in `~/.pydatalake.toml` > built-in default** (`pydatalake._constants`).

`session=` bypasses this resolution entirely: pass a caller-built `boto3.Session` (Athena only) and it is used verbatim, skipping the profile-based STS probe — the caller owns credential management (instance role, assume-role, vault-backed refresh, etc.). Pair with `auto_auth=False` for background jobs. Mutually exclusive with an explicit `aws_profile` (raises `ValueError`).

Databricks parameters (`dbx_cluster_id`, `dbx_profile`, `dbx_host`): **explicit param > env var (`DATABRICKS_CLUSTER_ID`) > `[databricks]` in `~/.pydatalake.toml`**.

SQL warehouse parameters (`sql_server_hostname`, `sql_http_path`): **explicit param > `[databricks_sql]` in `~/.pydatalake.toml`**.

### Methods

```python
df = fetcher.sql(query, limit=None, random_sample=False, pandas_kwargs=None)
df = await fetcher.sql_async(query, limit=None, random_sample=False, pandas_kwargs=None)

df = fetcher.table(
    table_name,
    columns=None,
    limit=None,
    random_sample=False,
    pandas_kwargs=None,
    **filters
)
df = await fetcher.table_async(
    table_name,
    columns=None,
    limit=None,
    random_sample=False,
    pandas_kwargs=None,
    **filters
)

cols = fetcher.columns("schema.table")  # -> list[str]
cols = fetcher.columns("schema.table", include_types=True)  # -> list[tuple[str, str]]
cols = await fetcher.columns_async("schema.table")  # async variant

partition_cols = fetcher.partition_columns("schema.table")  # -> list[str]
partition_cols = await fetcher.partition_columns_async("schema.table")  # async variant

# Listing databases/tables — BigQuery only; others raise NotImplementedError
dbs = fetcher.list_databases()  # -> list[str] (BigQuery dataset IDs)
tables = fetcher.list_tables("dataset")  # -> list[str] (tables in the dataset)
dbs = await fetcher.list_databases_async()  # async variant
tables = await fetcher.list_tables_async("dataset")  # async variant

schema_df = fetcher.describe(
    "schema.table"
)  # -> nw.DataFrame (full DESCRIBE result, no LIMIT)

df = fetcher.read_parquet(
    "s3://bucket/path/*.parquet",  # single file or glob
    columns=None,
    where=None,
    limit=10000,
)
df = await fetcher.read_parquet_async("s3://bucket/path/*.parquet")

fetcher.authenticate()  # manual auth (Athena only)
fetcher.clear_cache()  # remove all cached query results from disk
```

- `random_sample=True` returns rows in random order (Athena only).
- `pandas_kwargs` forwards kwargs to `pandas.read_csv` when reading Athena CSV results (e.g. `pandas_kwargs={"encoding": "latin-1"}`). Ignored by non-Athena backends.
- `read_parquet()` reads parquet directly from S3 — use it for raw S3 data that isn't a registered table. Accepts a single URI or a DuckDB glob (e.g. `s3://bucket/path/*.parquet`). On `DataFetcher` it delegates to the configured backend, but **only the `duckdb` backend implements it** — Athena/SQL warehouse/spark-remote raise `NotImplementedError` because they require a Hive/Glue catalog entry. Construct with `DataFetcher(backend="duckdb")`, or use the top-level functional API: `from pydatalake import read_parquet; df = read_parquet("s3://...")`. Requires the `[local]` extra.
- The `duckdb` backend refuses Iceberg tables (use `athena`). If S3 denies its read of a catalog table, the query is retried on `fallback_backend`.
- `fetch()` / `fetch_async()` are deprecated — use `sql()` / `sql_async()`.
- Returns `narwhals.DataFrame` (Athena) or `narwhals.LazyFrame` (Spark).

---

## DataWriter (Databricks only)

```python
from pydatalake import DataWriter

writer = DataWriter(schema="analytics")
writer.write(df, "my_table")
writer.write(df, "other_schema.my_table")  # fully-qualified overrides schema param
writer.write(
    df, "my_table", mode="append"
)  # "overwrite" (default) | "append" | "error" | "ignore"
writer.write(df, "my_table", partition_by=["dt"])
writer.write(df, "my_table", partition_by=["dt"], drop_partition={"dt": "2024-01-01"})
writer.write(df, "my_table", location="s3://bucket/path")  # external table
```

- Accepts PySpark DataFrames, narwhals DataFrames/LazyFrames, and pandas DataFrames.
- On non-Spark backends (Athena, local), `write()` is a no-op with a warning.

---

## Displaying and Converting Results

```python
from pydatalake import show, to_pandas

show(df)  # Databricks: display(), Jupyter: HTML table, terminal: text table
show(df, num_rows=50)

pdf = to_pandas(df)  # handles narwhals DataFrame, LazyFrame, raw pandas, and Spark DF
```

---

## narwhals API

Use narwhals for cross-environment transforms:

```python
import narwhals as nw

df.filter(nw.col("amount") > 100)
df.group_by("category").agg(nw.col("amount").sum())
df.select("col_a", "col_b")
df.sort("date", descending=True)

native_df = nw.to_native(df)  # pandas locally, Spark DF in Databricks
```

Prefer `nw.to_native(df)` over `df.to_native()` for compatibility.

---

## SQL Dialect Transpilation

`sql_dialect` defaults to `"spark"`. Spark SQL is auto-transpiled to Trino when running locally.

```python
fetcher = DataFetcher()  # sql_dialect="spark" by default
df = fetcher.sql(
    """
    SELECT date_format(ts, 'yyyy-MM-dd') AS dt, tag
    FROM events
    LATERAL VIEW EXPLODE(tags) t AS tag
"""
)
```

Common transpilations: `LATERAL VIEW EXPLODE` ↔ `CROSS JOIN UNNEST`, `STRING` ↔ `VARCHAR`, date format patterns.

**Timezone alignment (Athena):** When transpiling from Spark to Trino, `date()`, `CAST(... AS DATE)`, `to_date()`, and `DATE_TRUNC()` are automatically wrapped with `AT_TIMEZONE(col, 'America/Los_Angeles')`. This ensures Athena truncates timestamps at the same Pacific-Time midnight boundary as Databricks, preventing silent count mismatches (~90K records/day can shift across date boundaries without this).

Set `sql_dialect=None` for standard SQL that works in both dialects without transpilation. Set `sql_dialect="trino"` if writing Trino SQL that needs to run in Databricks.

---

## Explicit Backends

```python
from pydatalake.backends import AthenaBackend, SparkBackend

fetcher = DataFetcher(backend=AthenaBackend(database="my_db", region="eu-west-1"))
fetcher = DataFetcher(backend=SparkBackend())
fetcher = DataFetcher(backend="sparkremote")  # remote Databricks cluster
fetcher = DataFetcher(
    backend="sqlwarehouse"
)  # Databricks SQL warehouse (auto-reconnects on stale connections)
```

Both `sqlwarehouse` and `sparkremote` backends auto-redirect to a running alternative when the configured warehouse/cluster is not RUNNING (e.g. STOPPED, RESIZING, TERMINATED). A stderr message shows the redirect. If no running alternative exists, the original is used and pydatalake waits for it to start.

In Databricks, the backend param is ignored — native `SparkBackend` is always used.

### Caching (enabled by default, local only)

Three caching layers are active out of the box:
- `query_cache_seconds=300` — disk parquet cache (all backends, 5 min)
- `athena_cache_seconds=300` — client-side (awswrangler, 5 min)
- `athena_result_reuse_minutes=60` — server-side (Athena, 1 hour)

Disable disk cache: `DataFetcher(query_cache_seconds=None)`. Force fresh fetch: `fetcher.clear_cache()`. Custom dir: `DataFetcher(query_cache_dir="/data/cache")`.

---

## Fallback Backend

~20% of Hive tables are not accessible via Athena. DataFetcher handles this automatically:

```python
fetcher = DataFetcher()  # fallback on by default ("athena")
fetcher = DataFetcher(fallback_backend="sparkremote")  # use sparkremote as fallback
fetcher = DataFetcher(fallback_backend=None)  # disable fallback
```

- On access denied, the query is transparently retried on the fallback backend.
- The query is auto-transpiled to the fallback backend's target dialect.
- Timezone-sensitive date functions (`date()`, `DATE_TRUNC()`, etc.) are automatically adjusted for the fallback backend's timezone context.
- Override connections via `sql_server_hostname`/`sql_http_path` (warehouse) or `dbx_cluster_id`/`dbx_profile`/`dbx_host` (sparkremote).

---

## S3 Artifacts (Local only)

```python
from pydatalake import upload_artifact, download_artifact

url = upload_artifact(
    s3_bucket="bucket", s3_object_key="path/file.pkl", local_path="./file.pkl"
)
path = download_artifact(s3_bucket="bucket", s3_object_key="path/file.pkl")
```

---

## Remote Execution

```python
from pydatalake._remote_exec import run_on_databricks

result = run_on_databricks(code, cluster_id, host=..., token=..., timeout=600)
print(result.stdout)
print(result.exit_code)  # 0 = success, 1 = error
```

---

## Notebook Conversion

```python
from pydatalake import local_to_dbx, dbx_to_local

dbx_content = local_to_dbx("script.py")
dbx_content = local_to_dbx("script.py", dest="notebook.py")

local_content = dbx_to_local("notebook.py")
local_content = dbx_to_local("notebook.py", dest="script.py")
```

| Local | Databricks |
|---|---|
| `# %% Section name` | `# COMMAND ----------` + `# Section name` |
| Module docstring `"""..."""` | `# MAGIC %md` cell |
| *(nothing)* | `# Databricks notebook source` header |



---

## Config API

```python
from pydatalake.dbx._config import get_team, set_team

team = (
    get_team()
)  # -> str | None — team name saved during last `login --preset`, or None if manual
set_team("cg-analytics")  # persist a team name
set_team(None)  # clear it (marks config as manually set)
```

The `team` key is stored under the `[cli]` section in `~/.pydatalake.toml`. It is written automatically by `pydatalake login --preset <name>` and cleared by `pydatalake login` (manual flow). Use `get_team()` to check whether the current config originated from a team preset.

For one-off CLI commands, use the **pydatalake-plugin** (`/query`, `/describe`, `/discover`, `/doctor`).
