# Databricks notebook source
# The installation here is the only thing that is different. But this library can be included in the clusters to make it easier, and not needing this.
%pip install pydatalake
dbutils.library().restartPython()

# COMMAND ----------

# MAGIC %md
# MAGIC # Dual-environment demo: fetch, display, and plot data.
# MAGIC
# MAGIC This script works identically in a local IDE (Athena) and in Databricks (Spark SQL).
# MAGIC Run it as a .py file or paste cells into a Databricks notebook.

# COMMAND ----------

# MAGIC %md
# MAGIC ## Load data
# MAGIC Works same in both env. The user needs to just provide the sql in spark form. It will convert to athena automatically. It can be configured to change as well.

# COMMAND ----------

from pydatalake import DataFetcher, show, to_pandas

fetcher = DataFetcher()
df = fetcher.fetch(
    """
    SELECT partition_date, count(*) AS row_count
    FROM analytics.daily_features
    WHERE partition_date >= '2025-04-01'
      AND partition_date <= '2025-04-07'
    GROUP BY partition_date
    ORDER BY partition_date
    """
)

# COMMAND ----------

# MAGIC %md
# MAGIC ## Display data
# MAGIC Works same in both env

# COMMAND ----------

show(df)

# COMMAND ----------

# MAGIC %md
# MAGIC ## Plot using matplotlib

# COMMAND ----------

import matplotlib.pyplot as plt

pdf = to_pandas(df)
pdf.plot(x="partition_date", y="row_count", kind="bar", title="Daily Row Counts")
plt.show()

# COMMAND ----------

# MAGIC %md
# MAGIC ## Narwhals transforms — same API in both environments

# COMMAND ----------

import narwhals as nw

# Filter, transform, aggregate — all cross-environment
high_volume = df.filter(nw.col("row_count") > 1000)
show(high_volume)

# COMMAND ----------

# MAGIC %md
# MAGIC ### Convert to native when needed

# COMMAND ----------

native_df = nw.to_native(df)
print(f"Native type: {type(native_df).__name__}")
# pandas.DataFrame locally, pyspark.sql.dataframe.DataFrame in Databricks

# COMMAND ----------
