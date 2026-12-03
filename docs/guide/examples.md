# Examples

Example notebooks and scripts are available in the [`examples/`](https://github.com/intuit/pydatalake/tree/main/examples) directory of the repository.

!!! tip
    Switch between the **Local** and **Databricks** tabs to see the same workflow in each environment. Use `pydatalake to-dbx` / `pydatalake to-local` to convert between formats.

---

## Fetch, display, and plot data

Demonstrates the core workflow: query data, display results, plot with matplotlib, and transform with narwhals — identical logic in both environments.

=== "Local (IDE)"

    Source: [`examples/env_demo_local.py`](https://github.com/intuit/pydatalake/blob/main/examples/env_demo_local.py)

    ```python
    # %% Setup
    from pydatalake import DataFetcher, show, to_pandas

    fetcher = DataFetcher(backend="sqlwarehouse")

    # %% Fetch data using the table() method with Django-style filters
    df = fetcher.table(
        "analytics.events",
        columns=["status", "partition_date"],
        limit=10,
        partition_date="2026-02-20",
    )
    show(df)

    # %% Fetch data using a SQL query
    df = fetcher.sql(
        """
        SELECT partition_date, count(*) AS row_count
        FROM analytics.events
        WHERE partition_date >= '2025-04-01'
          AND partition_date <= '2025-04-07'
        GROUP BY partition_date
        ORDER BY partition_date
        """
    )
    show(df)

    # %% Plot with matplotlib
    import matplotlib.pyplot as plt

    pdf = to_pandas(df)
    pdf.plot(x="partition_date", y="row_count", kind="bar", title="Daily Row Counts")
    plt.show()

    # %% Narwhals transforms — same API in both environments
    import narwhals as nw

    high_volume = df.filter(nw.col("row_count") > 1000)
    show(high_volume)

    # %% Convert to native when needed
    native_df = nw.to_native(df)
    print(f"Native type: {type(native_df).__name__}")
    # pandas.DataFrame locally, pyspark.sql.dataframe.DataFrame in Databricks
    ```

=== "Databricks"

    Source: [`examples/env_demo_dbx.py`](https://github.com/intuit/pydatalake/blob/main/examples/env_demo_dbx.py)

    ```text
    # Databricks notebook source
    %pip install pydatalake
    dbutils.library().restartPython()

    # COMMAND ----------

    from pydatalake import DataFetcher, show, to_pandas

    fetcher = DataFetcher()
    df = fetcher.sql(
        """
        SELECT partition_date, count(*) AS row_count
        FROM analytics.events
        WHERE partition_date >= '2025-04-01'
          AND partition_date <= '2025-04-07'
        GROUP BY partition_date
        ORDER BY partition_date
        """
    )

    # COMMAND ----------

    show(df)

    # COMMAND ----------

    import matplotlib.pyplot as plt

    pdf = to_pandas(df)
    pdf.plot(x="partition_date", y="row_count", kind="bar", title="Daily Row Counts")
    plt.show()

    # COMMAND ----------

    import narwhals as nw

    high_volume = df.filter(nw.col("row_count") > 1000)
    show(high_volume)

    # COMMAND ----------

    native_df = nw.to_native(df)
    print(f"Native type: {type(native_df).__name__}")
    # pandas.DataFrame locally, pyspark.sql.dataframe.DataFrame in Databricks
    ```

---

## Query data with custom settings

Basic usage patterns: default settings, custom Athena configuration, chunked reads, and async queries.

=== "Local (IDE)"

    Source: [`examples/load_table.ipynb`](https://github.com/intuit/pydatalake/blob/main/examples/load_table.ipynb)

    ```python
    from pydatalake import DataFetcher

    # Default settings — uses Athena with built-in defaults
    fetcher = DataFetcher()
    df = fetcher.sql(
        "SELECT * FROM analytics.events "
        "WHERE partition_date = '2025-04-01'"
    )
    df.head()
    ```

    ```python
    # Custom Athena settings
    fetcher = DataFetcher(
        database="analytics",
        data_source="AwsDataCatalog",
        workgroup="primary",
        aws_profile="default",
        auto_auth=False,
    )
    fetcher.authenticate()
    ```

    ```python
    # Async — run multiple queries concurrently
    import asyncio


    async def fetch_multiple():
        _fetcher = DataFetcher()
        tasks = [
            _fetcher.sql_async(
                "SELECT * FROM analytics.events "
                "WHERE partition_date = '2025-04-01'",
                limit=1000,
            ),
            _fetcher.sql_async(
                "SELECT * FROM analytics.events "
                "WHERE partition_date = '2025-04-02'",
                limit=100,
            ),
        ]
        return await asyncio.gather(*tasks)


    # In Jupyter: results = await fetch_multiple()
    # In scripts: results = asyncio.run(fetch_multiple())
    ```

=== "Databricks"

    ```python
    # In Databricks, the same code works — DataFetcher auto-detects Spark
    from pydatalake import DataFetcher

    fetcher = DataFetcher()  # automatically uses SparkSession
    df = fetcher.sql(
        "SELECT * FROM analytics.events "
        "WHERE partition_date = '2025-04-01'"
    )
    df.head()
    ```

    No custom settings needed — Databricks uses the active SparkSession directly.

---

## Upload artifacts to S3

Upload local files (models, datasets, etc.) to S3.

=== "Local (IDE)"

    Source: [`examples/s3_upload.ipynb`](https://github.com/intuit/pydatalake/blob/main/examples/s3_upload.ipynb)

    ```python
    from pydatalake import upload_artifact

    s3_url = upload_artifact(
        s3_bucket="my-bucket",
        s3_object_key="artifacts/test_artifact.joblib",
        local_path="./my_model.joblib",
    )
    print(s3_url)
    # s3://my-bucket/artifacts/test_artifact.joblib
    ```

=== "Databricks"

    ```python
    # Same API — works identically in Databricks
    from pydatalake import upload_artifact

    s3_url = upload_artifact(
        s3_bucket="my-bucket",
        s3_object_key="artifacts/test_artifact.joblib",
        local_path="/dbfs/tmp/my_model.joblib",
    )
    print(s3_url)
    ```

---

## Download artifacts from S3

Download S3 files to a local path or a temporary file.

=== "Local (IDE)"

    Source: [`examples/s3_download.ipynb`](https://github.com/intuit/pydatalake/blob/main/examples/s3_download.ipynb)

    ```python
    from pydatalake import download_artifact

    # Download to a specific path
    model_path = download_artifact(
        s3_bucket="my-bucket",
        s3_object_key="models/my_model/v1_1_0.joblib",
        local_path="my_model.joblib",
    )
    print(model_path.absolute())

    # Download to a temporary file (no local_path needed)
    tmp_path = download_artifact(
        s3_bucket="my-bucket",
        s3_object_key="models/my_model/v1_1_0.joblib",
    )
    print(tmp_path.absolute())

    # Clean up
    tmp_path.unlink(missing_ok=True)
    ```

=== "Databricks"

    ```python
    # Same API — works identically in Databricks
    from pydatalake import download_artifact

    model_path = download_artifact(
        s3_bucket="my-bucket",
        s3_object_key="models/my_model/v1_1_0.joblib",
        local_path="/dbfs/tmp/my_model.joblib",
    )
    print(model_path.absolute())
    ```

---

## Run SQL on a cluster, keeping the result remote

Walks through every option of the experimental `%%pdl_remote_sql` magic — running SQL on a connected Databricks cluster so the result stays there as a Spark DataFrame, with only a preview returned locally. Covers the named remote variable, `--preview`, the `-o` local pull, chaining further Spark work, `-t` timeout, and read-only enforcement.

Source: [`examples/remote_sql.ipynb`](https://github.com/intuit/pydatalake/blob/main/examples/remote_sql.ipynb)

```ipython
%load_ext pydatalake
%pdl_connect cluster_name="My Cluster"
```

```ipython
# Result stays on the cluster as `pop`; only a 5-row preview comes back.
%%pdl_remote_sql pop --preview 5
SELECT * FROM analytics.events
```

```ipython
# Chain Spark work on the remote `pop` — data never leaves the cluster.
%%pdl_remote
pop.groupBy("status").count()
```

```ipython
# Pull the full result local as a pandas DataFrame with -o.
%%pdl_remote_sql pop_small -o pdf
SELECT user_id, status
FROM analytics.events
LIMIT 1000
```

!!! note
    `%%pdl_remote_sql` needs a `%pdl_connect` session and is Spark-only. For SQL whose result you want materialized locally (no cluster connection), use `%%pdl_sql` instead.
