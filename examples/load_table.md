---
jupyter:
  jupytext:
    text_representation:
      extension: .md
      format_name: markdown
      format_version: '1.3'
      jupytext_version: 1.17.3
  kernelspec:
    display_name: Python 3
    language: python
    name: python3
---

# Basic Usage
This is a basic example of how to use the `pydatalake` package.

We demonstrate how to fetch data from the daily features table, created by the feature layer.

```ipython
%load_ext autoreload
%autoreload 2
```

```python
# Setup logging - AWS logs are automatically suppressed by pydatalake
import logging

# Configure root logger to show pydatalake info messages
logging.basicConfig(level=logging.INFO)
```

```python
# Define the query
query = """
SELECT * FROM analytics.daily_features
    WHERE partition_date = '2025-04-01'
"""
```

## Default Settings

```python
from pydatalake import DataFetcher

# Create a fetcher instance with default settings
fetcher = DataFetcher()

# Get the data in a pandas dataframe
df = fetcher.fetch(query)
```

```python
# Preview the data
df.head()
```

```python
# Check the shape of the dataframe
df.shape
```

Note that the query is automatically limited to 10000 rows, as by default.


## Override settings

```python
fetcher = DataFetcher(
    database="analytics",
    data_source="AwsDataCatalog",
    workgroup="primary",
    aws_profile="default",
    auto_auth=False,
)

# Manually authenticate
fetcher.authenticate()
```

```python
query = """
SELECT * FROM analytics.daily_features
    WHERE partition_date = '2025-04-01'
"""

# Here the fetch method returns a generator
for _df in fetcher.fetch(query, limit=5001, chunksize=2000):
    print(_df.shape)
```

Here we use the `chunksize` parameter to fetch the data in chunks of 2000 rows.
This is useful when the data is too large to fit in memory.


## Asynchronous queries


### Single query

```python
fetcher = DataFetcher()

# The LIMIT in the query will override the default limit parameter
query = """
SELECT * FROM analytics.daily_features
    WHERE partition_date = '2025-04-01' LIMIT 2000
"""

df = await fetcher.fetch_async(query)
df.shape
```

### Multiple queries


Async queries make it possible to run multiple queries concurrently and provide a significant performance boost.

```python
import asyncio
import pandas as pd


async def fetch_multiple() -> list[pd.DataFrame]:
    _fetcher = DataFetcher()

    tasks = [
        _fetcher.fetch_async(
            "SELECT * FROM analytics.daily_features WHERE partition_date = '2025-04-01'",
            limit=1000,
        ),
        _fetcher.fetch_async(
            "SELECT * FROM analytics.daily_features WHERE partition_date = '2025-04-02'",
            limit=100,
        ),
        _fetcher.fetch_async(
            "SELECT * FROM analytics.daily_features WHERE partition_date = '2025-04-03'",
            limit=10,
        ),
    ]
    dfs = await asyncio.gather(*tasks)
    return dfs


# In Jupyter/IPython, use await directly instead of asyncio.run()
results = await fetch_multiple()
```

<!-- #region -->
### Important Note: Jupyter vs Script Execution

**In Jupyter Notebooks/IPython:**
- Use `await` directly for async functions
- The event loop is already running

**In regular Python scripts:**
- Use `asyncio.run()` to start the event loop
- Example:
```python
# For scripts (not notebooks):
if __name__ == "__main__":
    results = asyncio.run(fetch_multiple())
```

<!-- #endregion -->

```python
# Check the results from our concurrent async queries
print(f"Fetched {len(results)} DataFrames concurrently:")
for i, df in enumerate(results):
    print(f"  DataFrame {i + 1}: {df.shape}")

# All DataFrames should have the same structure since they ran the same query
print(f"Total rows across all DataFrames: {sum(df.shape[0] for df in results)}")
```
