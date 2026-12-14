# Choosing a Backend

## Default behavior

`DataFetcher` defaults to a **Databricks SQL warehouse** locally and **Spark SQL** in Databricks.
SQL is written in Spark dialect by default (`sql_dialect="spark"`) and auto-transpiled to the
target engine via [sqlglot](https://github.com/tobymao/sqlglot).

Both return [narwhals](https://narwhals-dev.github.io/narwhals/) DataFrames with the same API.

## Explicit backend selection

Use the `backend` parameter to explicitly select an execution engine:

```python
from pydatalake import DataFetcher

# Default — Databricks SQL warehouse locally, Spark in Databricks
fetcher = DataFetcher()

# Explicitly use Athena
fetcher = DataFetcher(backend="athena")

# Route queries to a remote Databricks cluster (uses ~/.pydatalake.toml config)
fetcher = DataFetcher(backend="sparkremote")

# Use a Databricks SQL warehouse (fast Thrift/Arrow transfer via databricks-sql-connector)
fetcher = DataFetcher(backend="sqlwarehouse")

# Query S3 directly via DuckDB (resolves tables through AWS Glue catalog)
fetcher = DataFetcher(backend="duckdb")

# Query Google BigQuery (local/IDE only)
fetcher = DataFetcher(backend="bigquery")
```

!!! note
    In a Databricks environment, the `backend` parameter is always ignored — the native
    `SparkBackend` is used regardless. This means your code is portable: you can set
    `backend="sqlwarehouse"` for local development and it will silently do the right thing
    when the same notebook runs in Databricks.

## Backend matrix

| `backend=`            | Local                              | Databricks             |
|------------------------|------------------------------------|------------------------|
| `"sqlwarehouse"` (default) | Databricks SQL warehouse      | Spark (native)         |
| `"athena"`             | Athena                             | Spark (always)         |
| `"sparkremote"`        | Databricks remote cluster          | Spark (always)         |
| `"duckdb"`             | DuckDB (reads S3 via Glue catalog) | Spark (always)         |
| `"bigquery"`           | Google BigQuery                    | Spark (always) — see note |
| `Backend` instance     | That instance                      | Spark (always)         |

## SQL warehouse backend

The `"sqlwarehouse"` backend uses [`databricks-sql-connector`](https://docs.databricks.com/dev-tools/python-sql-connector.html)
with the Thrift protocol and CloudFetch for fast Arrow-native result transfer. It supports both
SQL warehouses (serverless, auto-scaling) and all-purpose clusters.

### Setup

```shell
# Configure the SQL warehouse connection
pydatalake config --server-hostname example.cloud.databricks.com --http-path /sql/1.0/warehouses/abc123
```

This stores the settings in the `[databricks_sql]` section of `~/.pydatalake.toml`:

```toml
[databricks_sql]
server_hostname = "example.cloud.databricks.com"
http_path = "/sql/1.0/warehouses/abc123"
```

### Usage

```python
fetcher = DataFetcher(backend="sqlwarehouse")
df = fetcher.sql("SELECT * FROM my_table")
```

Or from the CLI:

```shell
pydatalake query --backend sqlwarehouse "SELECT * FROM my_table"
```

### Auto-reconnect

The SQL warehouse backend automatically reconnects when an idle connection becomes stale
(e.g. "I/O operation on closed file" or "broken pipe" errors). The failed query is retried
once on a fresh connection — no manual intervention needed.

## DuckDB backend

The `"duckdb"` backend resolves table names through the **AWS Glue catalog** and reads
Parquet/Delta files directly from S3 using [DuckDB](https://duckdb.org/). No Athena workgroup
or Databricks cluster is needed — only AWS credentials.

### How it works

- **Parquet tables** — Resolves the latest partition via Glue, lists parquet files under
  that partition's S3 prefix, and rewrites SQL to use `read_parquet(...)`.
- **Delta tables** — Uses `delta_scan('s3://...')` which reads the Delta transaction log
  for efficient file listing.
- **Unpartitioned parquet** — Not supported (S3 glob is prohibitively slow). Use
  `"sqlwarehouse"` or `"athena"` instead.
- **Iceberg tables** — Not supported; the query is refused. Use `"athena"` instead.
- **S3 access denied** — If S3 refuses the read of a catalog table, the query is retried on
  the `fallback_backend` (when one is set), as for other access errors.

### Setup

```shell
pip install "pydatalake[duckdb]"
```

DuckDB and boto3 are included in the `[duckdb]` and `[local]` extras. Ensure your AWS
credentials are valid (`pydatalake auth --connection aws`).

### Usage

```python
fetcher = DataFetcher(backend="duckdb")
df = fetcher.sql("SELECT * FROM my_schema.my_table WHERE partition_date = '2025-04-01'")
```

Or from the CLI:

```shell
pydatalake query --backend duckdb "SELECT * FROM my_schema.my_table WHERE partition_date = '2025-04-01'"
```

!!! warning
    For partitioned parquet tables: if a `WHERE` clause exists but contains no partition-key
    equality filter, the backend raises a `ValueError`. If there is no `WHERE` clause at all,
    the backend defaults to the latest partition with a warning.

## BigQuery backend

The `"bigquery"` backend queries **Google BigQuery** via the native
[`google-cloud-bigquery`](https://cloud.google.com/python/docs/reference/bigquery/latest) client.
BigQuery lives in a separate cloud (Google Cloud) from the other backends, so it is its own
separate data universe.

### How it works

- **Table references** — Two-part `dataset.table` names are auto-qualified with the configured
  default project (e.g. `my_dataset.my_table`). Fully-qualified `project.dataset.table` names pass
  through unchanged.
- **Authentication** — Uses Application Default Credentials (ADC). The client only *consumes*
  existing credentials; it never triggers an interactive flow at query time.

!!! note
    `bigquery` is a **local/IDE-only** backend. There is no cross-cloud fallback, and inside a
    Databricks notebook the request falls through to Spark (which cannot reach BigQuery in Google
    Cloud). Query BigQuery from your local IDE or the `pdl` CLI.

### Setup

```shell
pip install "pydatalake[bigquery]"
```

`google-cloud-bigquery` is included in the `[bigquery]` and `[local]` extras. Then authenticate:

```shell
pdl login -c bigquery
```

This runs `gcloud auth application-default login` (a browser may open) and records the project as
the ADC quota project, so it requires the [`gcloud` CLI](https://cloud.google.com/sdk/docs/install)
(`brew install --cask google-cloud-sdk`). It sets up **only** ADC — the sole credential the
BigQuery client reads. (Setting the quota project is best-effort: if your account lacks
`serviceusage.services.use` on the project, login still succeeds and queries work against ADC.)

!!! note "Headless / CI environments"
    `pdl login -c bigquery` is an interactive, **local-only** flow (it opens a browser). In a
    non-interactive context (CI, a remote runner), skip it and provide ADC another way: point
    `GOOGLE_APPLICATION_CREDENTIALS` at a service-account key file (or use workload identity / a
    metadata-server identity on GCP). The backend reads whatever ADC resolves to and never triggers
    a browser flow. Keep key files out of source control — inject them via your secret manager.

### Usage

```python
fetcher = DataFetcher(backend="bigquery")
df = fetcher.sql(
    "SELECT * FROM my_dataset.my_table LIMIT 10"
)
```

Or from the CLI:

```shell
pydatalake query --backend bigquery "SELECT * FROM my_dataset.my_table LIMIT 10"
```

## Caching

`DataFetcher` enables three complementary caching layers by default (local only — skipped in Databricks):

| Parameter | Default | Scope | What it does |
|-----------|---------|-------|-------------|
| `query_cache_seconds` | `300` (5 min) | Disk (parquet in `/tmp`) | Caches query results as parquet files, keyed by query hash. Works with all backends. |
| `athena_cache_seconds` | `300` (5 min) | Client-side (awswrangler) | Reuses locally cached results for identical Athena queries |
| `athena_result_reuse_minutes` | `60` (1 hour) | Server-side (Athena) | Tells Athena to return results from a previous execution |

All are enabled out of the box. To customize or disable:

```python
# Defaults — all caching layers active
fetcher = DataFetcher()

# Disable disk cache only (Athena caches still active)
fetcher = DataFetcher(query_cache_seconds=None)

# Disable all caching
fetcher = DataFetcher(
    query_cache_seconds=None,
    athena_cache_seconds=None,
    athena_result_reuse_minutes=None,
)

# Force a fresh fetch (clears disk cache, next query hits the backend)
fetcher.clear_cache()
df = fetcher.sql("SELECT * FROM my_table")

# Custom cache directory and TTL
fetcher = DataFetcher(query_cache_seconds=600, query_cache_dir="/data/cache")
```

!!! note
    The query cache stores results as parquet files in `/tmp/pydatalake_cache/` by
    default (override with ``query_cache_dir``). It is automatically bypassed for
    ``random_sample=True`` queries. Call ``clear_cache()`` to force fresh results
    without restarting your notebook.

## DDL/DML operations (DataModifier)

By default, `DataFetcher` only allows read-only queries (SELECT, DESCRIBE, SHOW, EXPLAIN),
including set operations that combine SELECTs (UNION / UNION ALL / INTERSECT / EXCEPT).
Mutation statements like CREATE, ALTER, DROP, INSERT, UPDATE, and DELETE raise a
`MutationNotAllowedError`.

For intentional DDL/DML operations, use `DataModifier`:

```python
from pydatalake import DataModifier

modifier = DataModifier(backend="sqlwarehouse")
modifier.sql("CREATE TABLE my_schema.my_table (id INT, name STRING)")
```

`DataModifier` inherits all `DataFetcher` functionality (backend resolution, fallback,
caching, transpilation) but skips the read-only validation.

!!! warning
    `DataModifier` bypasses safety checks. Use it only when you intentionally need to
    run DDL/DML statements.

## Sensitive data and AI agents

Many lakes keep sensitive columns encrypted at rest and expose a decryption UDF
to entitled callers. Queries calling such a UDF return cleartext sensitive data
such as SSNs, so pydatalake can refuse them when the caller is an AI coding agent
(Claude Code, Cursor), keeping decrypted values out of an agent transcript.

The guard is **opt-in**: no UDFs are guarded by default, since the set is
deployment-specific. Register your own with the `PYDATALAKE_SENSITIVE_UDFS`
environment variable, a comma-separated list of function names:

```shell
export PYDATALAKE_SENSITIVE_UDFS=decrypt_ssn,detokenize_pii
```

Names are matched case-insensitively on the bare function name, so a qualified
call such as `sc.decrypt_ssn(...)` is caught too.

Enforcement covers both `DataFetcher` and `DataModifier` — a
`CREATE TABLE ... AS SELECT decrypt_ssn(...)` is refused too, since it would
persist decrypted values to a table that outlives the session.

Wrapping the call does not help: `sha2(decrypt_ssn(ssn), 256)` is refused as
well, because detection matches the UDF anywhere in the query. If you need a
hashed or tokenised value, use a column that already holds one, or ask a data
owner for a view that exposes one.

Interactive human callers are unaffected. If you are entitled to this data and
are working somewhere pydatalake reads as an agent — a notebook, or an
integrated terminal — set `PYDATALAKE_ALLOW_PII=1`.

This is a safety control, not a security boundary: it prevents accidental
exposure, not deliberate circumvention. Enforcement that cannot be bypassed
must come from warehouse-side grants on the UDF itself.

Not yet covered: the `%%pdl_remote_sql` magic, which executes on a remote
Databricks session and bypasses this check.

## Custom backend instances

For advanced use, you can also pass a `Backend` instance directly:

```python
from pydatalake.backends import AthenaBackend

backend = AthenaBackend(database="analytics", region="eu-west-1")
fetcher = DataFetcher(backend=backend)
```

## Fallback backend

When a query fails with an access/permission error, `pydatalake` can automatically retry it
on a different backend. By default, `fallback_backend="athena"` retries on Athena (auto-disabled
if no Athena config exists in `~/.pydatalake.toml`). You can choose any backend as the fallback,
or disable it with `None`.

```python
# Default — Athena fallback (auto-disabled if no athena config)
fetcher = DataFetcher()

# Use a remote Spark cluster as fallback
fetcher = DataFetcher(fallback_backend="sparkremote")

# Disable fallback entirely
fetcher = DataFetcher(fallback_backend=None)

# Pass a custom Backend instance as fallback
fetcher = DataFetcher(fallback_backend=my_backend)
```

The fallback backend must be different from the primary backend — passing the same value
for both raises a `ValueError`.

## Custom Athena configuration

```python
fetcher = DataFetcher(
    database="analytics_db",
    data_source="AwsDataCatalog",
    workgroup="primary",
    aws_profile="my-aws-profile",
)

df = fetcher.sql(
    "SELECT customer_id, revenue FROM sales WHERE date >= '2024-01-01'",
    limit=5000,
)
```

## Pandas read options (Athena)

When Athena returns CSV results (`ctas_approach=False`, the default), the
`pandas_kwargs` parameter lets you forward keyword arguments to `pandas.read_csv`.
This is useful for handling encoding issues, custom NA values, or dtype overrides.

```python
# Fix UnicodeDecodeError on tables with non-UTF-8 data
df = fetcher.sql(
    "SELECT * FROM my_schema.my_table LIMIT 10",
    pandas_kwargs={"encoding": "latin-1"},
)

# Custom NA values and dtype
df = fetcher.sql(
    "SELECT * FROM my_table",
    pandas_kwargs={"na_values": ["N/A", ""], "dtype": {"id": "Int64"}},
)
```

Under the hood, when `pandas_kwargs` is provided the Athena backend runs the query
via `start_query_execution`, then reads the S3 result with `awswrangler.s3.read_csv`
which forwards the extra kwargs to `pandas.read_csv`.

!!! note
    `pandas_kwargs` is ignored by non-Athena backends (Spark, SQL warehouse).

## Authentication handling

```python
from pydatalake import DataFetcher
from pydatalake.exceptions import AuthenticationError

# Automatic authentication (default — local/Athena only)
fetcher = DataFetcher(auto_auth=True)

try:
    df = fetcher.sql("SELECT * FROM my_table")
except AuthenticationError as e:
    print(f"Authentication failed: {e}")

# Manual authentication control
fetcher = DataFetcher(auto_auth=False)
fetcher.authenticate()
df = fetcher.sql("SELECT * FROM my_table")
```

### Headless / background jobs (Athena)

The default auth flow resolves credentials through the standard boto3 chain and can be
interactive — an SSO profile (`aws sso login --profile <name>`) opens a browser and issues
short-lived credentials. That does not work for an unattended process (a scheduled job, a
bot responding without a human trigger).

For headless Athena, build your own `boto3.Session` and pass it as `session=`. pydatalake
uses it **verbatim** — your session owns credential management, so any boto3 credential
source works (an IAM role attached to the compute, an assume-role profile, a vault-backed
provider, etc.):

```python
import boto3
from pydatalake import DataFetcher

# The session's credential provider handles refresh — e.g. an instance/task role
# on EC2/ECS/EKS/Lambda, or an assume-role profile that boto3 re-assumes on expiry.
session = boto3.Session(region_name="us-west-2")

fetcher = DataFetcher(backend="athena", auto_auth=False, session=session)
df = fetcher.sql("SELECT * FROM my_table")
```

!!! note
    `session=` is Athena-only and mutually exclusive with an explicit `aws_profile`
    (passing both raises `ValueError`). Because the caller owns the session, pydatalake
    never runs the profile-based liveness probe or any re-auth — if the
    session's credentials are expired/invalid, the underlying AWS error surfaces to you.
    Pair with `auto_auth=False` so a background job never blocks on an interactive login.
    The identity behind the session must be granted the Athena role, workgroup, and
    underlying S3/Glue access.
