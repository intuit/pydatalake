# Async Queries

pydatalake supports asynchronous query execution via `sql_async`, which is useful for
non-blocking I/O and running multiple queries concurrently.

## Single async query

```python
import asyncio
from pydatalake import DataFetcher


async def fetch_data():
    fetcher = DataFetcher()
    df = await fetcher.sql_async("SELECT * FROM customer_data")
    return df


df = asyncio.run(fetch_data())
```

## Multiple concurrent queries

Use `asyncio.gather` to run multiple queries in parallel:

```python
import asyncio
from pydatalake import DataFetcher


async def fetch_multiple():
    fetcher = DataFetcher()

    queries = [
        "SELECT * FROM customers WHERE region = 'US'",
        "SELECT * FROM orders WHERE status = 'completed'",
        "SELECT * FROM products WHERE category = 'electronics'",
    ]

    tasks = [fetcher.sql_async(query) for query in queries]
    return await asyncio.gather(*tasks)


customers, orders, products = asyncio.run(fetch_multiple())
```

## Async table query

Use `table_async` to query a table by name without writing SQL:

```python
import asyncio
from pydatalake import DataFetcher


async def fetch_table():
    fetcher = DataFetcher()
    df = await fetcher.table_async(
        "my_schema.my_table",
        columns=["id", "name"],
        limit=1000,
        status="active",
    )
    return df


df = asyncio.run(fetch_table())
```

Keyword arguments after `columns` and `limit` are treated as equality filters on the
corresponding columns — the same as `table()` but non-blocking.
