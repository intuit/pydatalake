# Discover table columns

Get column names (and optionally types) for a table from Python. Each backend uses its native metadata query (`information_schema` for Athena, `DESCRIBE TABLE` for Databricks). Defaults to sqlwarehouse with automatic athena fallback if the primary returns no results. The table must be fully qualified as `schema.table` (e.g. `analytics.daily_features`).

> For inspecting a schema from the terminal (`pdl columns`/`part-cols`/`describe`), use the **pydatalake-plugin** (`/describe`) instead.

## Programmatic

```python
from pydatalake import DataFetcher

fetcher = DataFetcher()

# Column names only
cols = fetcher.columns("schema.my_table")
# ['id', 'name', 'age', ...]

# Column names with types
cols = fetcher.columns("schema.my_table", include_types=True)
# [('id', 'bigint'), ('name', 'string'), ('age', 'int'), ...]

# Async variant
cols = await fetcher.columns_async("schema.my_table")

# Partition columns
partition_cols = fetcher.partition_columns("schema.my_table")
partition_cols = await fetcher.partition_columns_async("schema.my_table")
```

## Listing databases and tables (BigQuery only)

`list_databases()` and `list_tables(database)` discover what's available without knowing names up front. **Implemented only for the `bigquery` backend** — `database` maps to a BigQuery dataset. Other backends raise `NotImplementedError`.

```python
fetcher = DataFetcher(backend="bigquery")

# Datasets in the configured project
dbs = fetcher.list_databases()
# ['analytics', 'my_dataset', ...]

# Tables within a dataset
tables = fetcher.list_tables("my_dataset")
# ['daily_mau', 'events', ...]

# Async variants
dbs = await fetcher.list_databases_async()
tables = await fetcher.list_tables_async("my_dataset")
```

## Rules

- Table name must be fully qualified as `schema.table`.
- Use `columns()` for a list of column names (with optional types) — lightweight, cross-backend, with automatic fallback.
- Use `partition_columns()` when you only need partition key names.
- Use `describe()` when you need the full raw schema DataFrame (all columns returned by the backend, e.g. `col_name`, `data_type`, `comment`).
- Use `list_databases()` / `list_tables(database)` to discover datasets and tables — **BigQuery only**; other backends raise `NotImplementedError`. Missing/expired ADC or denied access raises `AuthenticationError` (run `pdl login -c bigquery`).
- Do NOT run a `DESCRIBE table` SQL query — use `fetcher.columns("schema.table")` or `fetcher.describe("schema.table")` instead.

---

## See Also

- **[library_ref](./library_ref.md)** — Full `DataFetcher.columns()` and `DataFetcher.describe()` API reference
