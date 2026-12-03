# Artifact Management

Upload and download files to/from S3.

## Upload

```python
from pydatalake import upload_artifact

s3_url = upload_artifact(
    s3_bucket="my-bucket",
    s3_object_key="models/my_model.pkl",
    local_path="./local_model.pkl",
)
```

## Download

```python
from pydatalake import download_artifact

local_path = download_artifact(
    s3_bucket="my-bucket",
    s3_object_key="models/my_model.pkl",
    local_path="./downloaded_model.pkl",  # Optional - creates temp file if not provided
)
```

## Read parquet from S3

For parquet files in S3 that aren't registered in the Hive/Glue catalog, use `read_parquet()` instead of downloading and parsing yourself. It uses DuckDB under the hood and accepts globs.

Functional API (one-shot, no fetcher needed):

```python
from pydatalake import read_parquet

# Single file
df = read_parquet("s3://my-bucket/exports/orders.parquet")

# Glob across many files
df = read_parquet(
    "s3://my-bucket/exports/dt=2026-05-*/part-*.parquet",
    columns=["order_id", "amount"],
    where="amount > 100",
    limit=10_000,
)
```

Method on `DataFetcher` — only available when the fetcher is constructed with `backend="duckdb"` (Athena, SQL warehouse, and Spark-remote require a catalog entry and will raise `NotImplementedError`):

```python
from pydatalake import DataFetcher

fetcher = DataFetcher(backend="duckdb")
df = fetcher.read_parquet("s3://my-bucket/exports/*.parquet", limit=1000)
# repeated calls reuse the backend's cached DuckDB connection
df2 = fetcher.read_parquet("s3://my-bucket/other/*.parquet")
```

Requires the `[local]` extra (`duckdb` and `boto3`).
