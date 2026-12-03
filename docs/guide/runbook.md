# Runbook

## 1. First-time setup

**Install the library:**

```shell
# Use pip if you need pydatalake in your Python code (notebooks, scripts)
pip install "pydatalake[local]"

# Use pipx if you only need the CLI tools (query, login, run) and won't import pydatalake
pipx install "pydatalake[local]"
```

`[local]` is the full local runtime (Databricks + Athena + DuckDB + BigQuery). For smaller installs, use
`[dbx]`, `[athena]`, `[duckdb]`, or `[bigquery]`.

**Authenticate:**

```shell
pydatalake login
```

Follow the interactive wizard to configure Databricks, Athena, or both. Your settings are saved to `~/.pydatalake.toml`.

**Install agent skills (optional):**

```shell
pydatalake install-skills
```

## 2. Query data locally

```python
from pydatalake import DataFetcher, show

fetcher = DataFetcher()
df = fetcher.sql("SELECT * FROM my_schema.my_table LIMIT 100")
show(df)
```

By default, this routes through a Databricks SQL warehouse. No cluster needed.

## 3. Query data from Databricks (remotely)

```python
# Via a remote Databricks cluster
fetcher = DataFetcher(backend="sparkremote")
df = fetcher.sql("SELECT * FROM my_table")

# Via a SQL warehouse (no cluster required, auto-reconnects)
fetcher = DataFetcher(backend="sqlwarehouse")
df = fetcher.sql("SELECT * FROM my_table")
```

Configure the SQL warehouse connection:

```shell
pydatalake config --server-hostname <host> --http-path <path>
```

## 3a. Query BigQuery

BigQuery lives in Google Cloud, a separate cloud from the other backends. Use the `bigquery`
backend from your **local IDE** (or the `pdl` CLI) — it is not reachable from inside a Databricks
notebook.

```python
fetcher = DataFetcher(backend="bigquery")
df = fetcher.sql(
    "SELECT * FROM my_dataset.my_table LIMIT 100"
)
```

Requires the `[bigquery]` (or `[local]`) extra and a one-time `pdl login -c bigquery` (needs the
`gcloud` CLI). See the [backends guide](../user-guide/backends.md#bigquery-backend) for details.

## 4. Run a notebook on Databricks

```shell
# Execute a local Python file on a remote cluster
pydatalake run script.py

# With a specific cluster
pydatalake run script.py -c <cluster-id>

# Convert local format before sending
pydatalake run script.py --convert
```

## 5. Convert notebooks

```shell
# Local (# %% cells) → Databricks format
pydatalake to-dbx script.py -o notebook.py

# Databricks → Local format
pydatalake to-local notebook.py -o script.py
```

## 6. Troubleshoot common errors

| Symptom | Likely cause | Fix |
|---|---|---|
| `AccessDeniedException` | Table not accessible via current backend | Fallback is on by default. Try `backend="athena"` or `backend="sqlwarehouse"`, or re-enable fallback. |
| `AuthenticationError` / credentials expired | Auth token expired | Run `pydatalake login` to re-authenticate. |
| SQL syntax errors after transpilation | Wrong `sql_dialect` setting | Default is `"spark"`. Use `"trino"` for Trino SQL, `None` to skip transpilation. |
| Cluster not running / timeout | Databricks cluster is stopped | Start the cluster in Databricks UI, or use `backend="sqlwarehouse"`. |
| `ModuleNotFoundError: awswrangler` | Missing Athena dependencies | Run `pip install 'pydatalake[athena]'` (or `[local]`) |
| `TYPE_MISMATCH` in Athena | Column type mismatch (Trino is strict) | Add `CAST()` on the mismatched side of joins or match literal types in WHERE clauses. |
| `display()` not found | Wrong display function | Use `from pydatalake import show` instead of `display()`. |
| `.toPandas()` fails | Wrong conversion method | Use `from pydatalake import to_pandas; to_pandas(df)` instead. |

## 7. Use AI agent skills

See [AI Agent Skills](ai-agent-skills.md) for installation and usage.
