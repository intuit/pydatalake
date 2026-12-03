# Run code on a Databricks cluster from a notebook

Two layers ship for running Python *on a cluster* (not just SQL): interactive
**notebook cell magics**, and the **`RemoteSession`** programmatic API they sit
on. Use the magics in Jupyter/IPython; use `RemoteSession` from scripts.

This is an advanced, interactive feature — for plain SQL or table reads, prefer
`DataFetcher` (see [query](./query.md)).

## Install

The magics need IPython, shipped in the `notebook` extra:

```shell
pip install "pydatalake[notebook]"
```

## Notebook magics

Load the extension, then bind a session to a cluster:

```ipython
%load_ext pydatalake
%pdl_connect
```

(`%load_ext pydatalake.magics` is equivalent.)

With no arguments, `%pdl_connect` connects to the cluster from config
(`DATABRICKS_CLUSTER_ID` env var, then `cluster_id` in `~/.pydatalake.toml`).
Pass an argument to override. `%pdl_connect` accepts `cluster_id`,
`cluster_name`, `profile`, and `host` as `key=value` pairs (each takes
precedence over config). Use `cluster_name` (quote it if it has spaces) to
connect by name instead of ID; `cluster_id` and `cluster_name` are mutually
exclusive. Re-running `%pdl_connect` closes the previous session and opens a new
one.

`%pdl_connect` establishes the cluster execution context eagerly and surfaces
auth or cluster errors at the connect cell, so the first `%%pdl_remote` runs
without a startup wait. If the cluster is **stopped** (`TERMINATED`), connect
starts it in the background and returns immediately (it does not block for the
cold start), printing the cluster state and asking you to re-run `%pdl_connect`
in a few minutes once it's `RUNNING`. An explicitly named cluster (`cluster_id=`
or `cluster_name=`) is always honored — it is never swapped for a different
RUNNING cluster; auto-redirect applies only to env/config defaults.

```ipython
%pdl_connect cluster_id=0101-abc-xyz
%pdl_connect cluster_name="My Cluster" profile=prod
```

### Run a cell on the cluster

```ipython
%%pdl_remote
import platform
platform.node()
```

The cell's final bare expression is auto-displayed (its `_repr_html_()` or
`repr()` rendered locally). The object itself is **not** pulled back — large
cluster-bound data stays remote unless you ask for it with `-o`.

Flags:

- `-i a,b` — ship named local variables to the cluster before running.
- `-o x,y` — pull named remote variables back into the local namespace after.
- `-t SECONDS` — override the default 600s wait for long-running cells.

```ipython
%%pdl_remote -i df_local -o summary -t 1800
summary = df_local.describe()
summary
```

A missing `-i` variable, or a remote error, surfaces locally as a notebook
error with the cluster traceback.

### Run SQL on the cluster (result stays remote)

`%%pdl_remote_sql` runs SQL via `spark.sql` on the connected cluster and keeps
the result **remote** as a Spark DataFrame, rendering only a bounded preview.
Use it for large results; for SQL materialized locally use `%%pdl_sql` (no
connection needed).

```ipython
%%pdl_remote_sql big
SELECT customer_id, sum(amount) AS total FROM analytics.orders GROUP BY 1
```

The result binds to the remote variable `big` (default `_pdl_sql_result`),
persisting for later `%%pdl_remote` cells to chain on. Flags:

- `--preview N` — preview rows (default 20); the full frame stays remote.
- `-o NAME` — also pull the full result local as a pandas DataFrame via
  `.toPandas()`.
- `-t SECONDS` — override the default 600s wait.

Read-only queries only (rejected locally otherwise); Spark-only.

### Run a cell locally

`%%pdl_local` runs a cell in the local kernel — an escape hatch when working
remote-by-default:

```ipython
%%pdl_local
print("this runs locally")
```

## RemoteSession (programmatic)

When the user wants remote execution from a script rather than a notebook:

```python
from pydatalake.remote_session import RemoteSession

with RemoteSession(cluster_id="0101-abc-xyz") as s:  # or cluster_name="My Cluster"
    s.run("import pandas as pd")  # execute code, returns stdout
    s.set("threshold", 1000)  # ship a local value to the cluster
    s.run("pdf = pd.DataFrame({'x': [1, 2000, 3]})")
    s.run("big = pdf[pdf.x > threshold]")
    big = s.get("big")  # pull a remote value back (pandas)
    n = s.run_expr("len(big)")  # run code, return its final expression
```

- State persists across `run()` calls within a session.
- `set()`/`get()` marshalling supports primitives, `pandas.DataFrame` (via Arrow),
  and any picklable object. **Spark DataFrames are rejected** — call `.toPandas()`
  on the cluster first to bring them local.
- Constructor resolution: `cluster_id` > `DATABRICKS_CLUSTER_ID` env var >
  `cluster_id` in `~/.pydatalake.toml`. `cluster_name` resolves a name to an ID
  via the workspace API and is mutually exclusive with `cluster_id`.

For the full narrative guide, see the docs page `user-guide/notebook-magics.md`.
