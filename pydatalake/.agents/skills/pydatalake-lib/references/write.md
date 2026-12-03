# Write data

Writing data is only supported when running **inside a Databricks environment** (auto-detected via `is_databricks()`). On all other backends (`sqlwarehouse`, `sparkremote`, `athena`, `duckdb`), `write()` is a no-op with a warning.

## Programmatic (DataWriter)

```python
from pydatalake import DataWriter

writer = DataWriter(schema="analytics")

# Basic write (default mode: overwrite)
writer.write(df, "my_table")

# Fully-qualified table name (overrides the schema param)
writer.write(df, "other_schema.my_table")

# Append mode
writer.write(df, "my_table", mode="append")
# Modes: "overwrite" (default) | "append" | "error" | "ignore"

# Partitioned write
writer.write(df, "my_table", partition_by=["dt"])

# Partitioned write with partition replacement (replaces only the given partition)
writer.write(df, "my_table", partition_by=["dt"], drop_partition={"dt": "2024-01-01"})

# External table (custom S3 location)
writer.write(df, "my_table", location="s3://bucket/path")
```

`DataWriter` accepts PySpark DataFrames, narwhals DataFrames/LazyFrames, and pandas DataFrames.

## Rules

- Do NOT use `df.write.saveAsTable()` or any raw Spark write API — use `DataWriter`.
- Always use a fully-qualified table name (`schema.table`) or set `schema=` on the writer.
- Use `drop_partition` together with `partition_by` when you want to replace a single partition without overwriting the whole table.
- To check a table's schema before writing, use `pydatalake columns schema.table --types`.

---

## See Also

- **[library_ref](./library_ref.md)** — Full `DataWriter` parameter reference and narwhals frame handling
