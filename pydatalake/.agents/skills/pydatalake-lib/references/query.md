# Query data

Read data into a DataFrame from a Python script or notebook using the `DataFetcher` API. Ask the user for the table name (fully qualified, e.g. `my_schema.my_table`) and any filters (e.g. `partition_date='2026-01-01'`).

> For one-off queries from the terminal (`pdl query`/`table`), use the **pydatalake-plugin** (`/query`) instead.

## Programmatic

When the user wants to query data from a Python script or notebook, use the `DataFetcher` API:

```python
from pydatalake import DataFetcher, show, to_pandas

fetcher = DataFetcher()

# SQL query
df = fetcher.sql(
    "SELECT * FROM <schema.table> WHERE partition_date='2026-01-01'", limit=10
)
show(df)

# No-SQL table query with Django-style filters
df = fetcher.table(
    "<schema.table>", columns=["id", "name"], partition_date="2026-01-01"
)
show(df)

# Async variant
df = await fetcher.sql_async("SELECT * FROM <schema.table>", limit=10)

# Convert to pandas for plotting or further analysis
pdf = to_pandas(df)
```

### Filter operators for `table()`

| Suffix | SQL | Example |
|---|---|---|
| *(none)* | `= value` | `status="active"` |
| `__gt` | `> value` | `age__gt=25` |
| `__gte` | `>= value` | `age__gte=25` |
| `__lt` | `< value` | `age__lt=100` |
| `__lte` | `<= value` | `age__lte=100` |
| `__ne` | `<> value` | `status__ne="x"` |
| `__in` | `IN (...)` | `status__in=["a", "b"]` |
| `__not_in` | `NOT IN (...)` | `status__not_in=["c"]` |
| `__like` | `LIKE pattern` | `name__like="%john%"` |
| `__is_null` | `IS NULL` / `IS NOT NULL` | `name__is_null=True` |

### Rules

- Queries calling **sensitive UDFs** (those registered in `PYDATALAKE_SENSITIVE_UDFS`) return cleartext PII and are
  **refused** for non-interactive callers, including AI agents. Any query
  mentioning the UDF is refused, including wrapped calls such as
  `sha2(decrypt_ssn(ssn), 256)` — wrapping is not a workaround. Do not attempt
  to work around this. If the table has a pre-hashed or tokenised column, use
  that instead; otherwise ask a data owner for a view that exposes one.
- Do NOT import `awswrangler` or `boto3` directly — use `DataFetcher`.
- Do NOT use `fetch()` / `fetch_async()` — they are deprecated. Use `sql()` / `sql_async()`.
- Do NOT call `.toPandas()` on the result — use `from pydatalake import to_pandas`.
- Do NOT use `display()` — use `from pydatalake import show`.
- For simple table queries without complex SQL, prefer `table()` over raw SQL.
- To discover column names before querying, use `fetcher.columns("schema.table")` or `pydatalake columns schema.table` — do NOT use `DESCRIBE`.

### BigQuery is a separate cloud

BigQuery data lives in **Google Cloud**, not in your AWS/Databricks lake. Use
`DataFetcher(backend="bigquery")` **from a local IDE/script** (the `bigquery` backend is
ignored inside a Databricks notebook, where Spark is always used and BigQuery is
unreachable):

```python
fetcher = DataFetcher(backend="bigquery")
df = fetcher.sql("SELECT * FROM my_dataset.my_table", limit=10)
```

- Tables are BigQuery `dataset.table` refs (`dataset` maps to a BigQuery dataset).
- To discover what's there, use `fetcher.list_databases()` / `fetcher.list_tables("<dataset>")` —
  **BigQuery only**; see [columns](./columns.md).
- Auth is Application Default Credentials (`pdl login -c bigquery`). There is no cross-cloud
  fallback to sqlwarehouse/athena.

## If a query fails with an authentication error

If a `DataFetcher` call raises `AuthenticationError`, `credentials expired`, `cannot configure default credentials`, `invalid access token`, or `token expired`, follow the **Re-authentication** steps in [SKILL.md](../SKILL.md) — re-authenticate natively and re-run the call.

> **CRITICAL:** Do NOT fall back to Databricks MCP or any other tool. pydatalake handles re-auth natively.

---

## See Also

- **[library_ref](./library_ref.md)** — Full `DataFetcher` parameter reference, backends, narwhals, SQL transpilation
