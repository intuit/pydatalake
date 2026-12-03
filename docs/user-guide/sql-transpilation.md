# SQL Dialect Transpilation

pydatalake uses [sqlglot](https://github.com/tobymao/sqlglot) to automatically transpile SQL
between Spark SQL and Trino dialects, so you can write SQL in your preferred dialect and run
it on any backend.

## Spark SQL → Trino

If you write Spark SQL, set `sql_dialect="spark"`. Locally, pydatalake transpiles it to Trino for Athena:

```python
fetcher = DataFetcher(sql_dialect="spark")

# LATERAL VIEW EXPLODE → CROSS JOIN UNNEST, date_format patterns converted, etc.
df = fetcher.sql(
    """
    SELECT date_format(created_at, 'yyyy-MM-dd') AS dt,
           count(*) AS cnt
    FROM events
    LATERAL VIEW EXPLODE(tags) t AS tag
    WHERE created_at >= '2024-01-01'
    GROUP BY 1
"""
)
```

## Trino SQL → Spark

Conversely, if you prefer Trino SQL, set `sql_dialect="trino"`. In Databricks, it's transpiled to Spark:

```python
fetcher = DataFetcher(sql_dialect="trino")

# CROSS JOIN UNNEST → LATERAL VIEW EXPLODE, VARCHAR → STRING, etc.
df = fetcher.sql(
    """
    SELECT CAST(user_id AS VARCHAR), tag
    FROM events
    CROSS JOIN UNNEST(tags) AS t(tag)
"""
)
```

## How it works

- `sql_dialect="spark"` (default): SQL is written in Spark dialect. When running on Athena (Trino), it's automatically transpiled.
- `sql_dialect="trino"`: SQL is written in Trino dialect. When running on Spark, it's automatically transpiled.
- `sql_dialect=None`: No transpilation. Your SQL is passed through as-is.

Transpilation is handled by the [`sqlglot`](https://github.com/tobymao/sqlglot) library and covers
common syntax differences like `LATERAL VIEW EXPLODE` ↔ `CROSS JOIN UNNEST`, date format patterns,
type casting (`VARCHAR` ↔ `STRING`), and more.
