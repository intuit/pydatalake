"""
Dual-environment demo: fetch, show, and plot data.

This script uses a Databricks SQL warehouse locally and Spark SQL in Databricks.
Run it as a .py file or paste cells into a Databricks notebook.
"""

# %% Setup
from pydatalake import DataFetcher, show, to_pandas

fetcher = DataFetcher(backend="sqlwarehouse")

# %% Fetch data
# Uses SQL warehouse locally, Spark in Databricks. Limit only applies locally.

df = fetcher.table(
    "analytics.daily_features",
    columns=["cs_scope_welcome_flag", "partition_date"],
    limit=10,
    partition_date="2026-02-20"
)
show(df)
# %%

df = fetcher.sql(
    """
    SELECT partition_date, count(*) AS row_count
    FROM analytics.daily_features
    WHERE partition_date >= '2025-04-01'
      AND partition_date <= '2025-04-07'
    GROUP BY partition_date
    ORDER BY partition_date
    """
)

# %% Display the results as a table
show(df)

# %% Plot with matplotlib
import matplotlib.pyplot as plt

pdf = to_pandas(df)
pdf.plot(x="partition_date", y="row_count", kind="bar", title="Daily Row Counts")
plt.show()

# %% Narwhals transforms — same API in both environments
import narwhals as nw

# Filter, transform, aggregate — all cross-environment
high_volume = df.filter(nw.col("row_count") > 1000)
show(high_volume)

# %% Convert to native when needed
native_df = nw.to_native(df)
print(f"Native type: {type(native_df).__name__}")
# pandas.DataFrame locally, pyspark.sql.dataframe.DataFrame in Databricks
