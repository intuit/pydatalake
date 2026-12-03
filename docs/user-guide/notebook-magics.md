# Notebook Magics

!!! warning "Advanced / experimental"
    Notebook magics are an opt-in, interactive-only convenience layer whose
    surface may change without a deprecation cycle. Use them in notebooks for
    exploration, not in scripts or pipelines — for programmatic access use the
    public API (`DataFetcher`, `show`) or `RemoteSession` directly.

There are two families of magics:

- **`%%pdl_sql` / `%pdl_sql`** — run a SQL query through `DataFetcher` and render
  the result inline. This runs *locally* (it picks a backend the same way
  `DataFetcher` does) and needs no `%pdl_connect`.
- **`%pdl_connect` / `%%pdl_remote` / `%%pdl_remote_sql` / `%%pdl_local`** — a
  thin front-end over `RemoteSession` for running arbitrary *Python* (or SQL via
  `%%pdl_remote_sql`) on a Databricks cluster while keeping the rest of the
  notebook local.

## Installation

The magics require IPython, which ships in the `notebook` extra:

```bash
pip install "pydatalake[notebook]"
```

## SQL queries (`%%pdl_sql` / `%pdl_sql`)

`%%pdl_sql` runs a SQL query through `DataFetcher`, renders the result inline, and
hands you a **pandas DataFrame**. It runs locally and needs **no `%pdl_connect`** —
load the extension and go:

```ipython
%load_ext pydatalake
%%pdl_sql
SELECT id, name FROM analytics.users
```

A caption under the table reports the row count, the backend that served the
query, and whether it was a cache hit.

### Assigning the result

Start the cell with a bare variable name to bind the result frame into your
namespace (in addition to rendering it):

```ipython
%%pdl_sql df
SELECT id, name FROM analytics.users
```

`df` is a **pandas DataFrame** — ready to plot, slice, or feed into the rest of
the notebook with no conversion.

### Flags

| Flag | Effect |
| --- | --- |
| `--backend` | One of `sqlwarehouse`, `athena`, `duckdb`. (`sparkremote` is not accepted here — use `%%pdl_remote_sql` for remote Spark.) |
| `--dialect` | SQL dialect of your query (`spark`, `trino`, `duckdb`); transpiled to the backend's dialect. |
| `--limit` | Row limit (applied locally; default 10000). |
| `--no-show` | Suppress inline rendering — handy when you only want the assignment. |

```ipython
%%pdl_sql df --backend athena --limit 100
SELECT id, name FROM analytics.users
```

The one-line form runs the whole line as SQL with all defaults and never
assigns:

```ipython
%pdl_sql SELECT 1
```

!!! note "Read-only by default"
    `%%pdl_sql` only runs read queries (`SELECT`, `SHOW`, `DESCRIBE`, …). A
    mutating statement raises an error pointing you at `DataModifier` for
    explicit writes.

## Loading and connecting

Load the extension, then bind a session to a cluster:

```ipython
%load_ext pydatalake
%pdl_connect
```

(`%load_ext pydatalake.magics` also works and is equivalent.)

With **no arguments**, `%pdl_connect` connects to the cluster from your config —
the `DATABRICKS_CLUSTER_ID` environment variable if set, otherwise the
`cluster_id` in `~/.pydatalake.toml` (set it with `pydatalake config -c <id>`).
Pass an argument to override:

```ipython
%pdl_connect cluster_id=0101-abc-xyz
```

`%pdl_connect` accepts any of `cluster_id`, `cluster_name`, `profile`, and
`host` as `key=value` pairs; each takes precedence over the config value.
Re-running it closes the previous session and opens a new one.

Connecting establishes the cluster execution context up front (surfacing auth
or cluster errors right at the `%pdl_connect` cell rather than on your first
`%%pdl_remote`), so once it returns successfully remote cells run immediately.

If the cluster is **stopped**, `%pdl_connect` starts it for you and returns
straight away — it does not block for the multi-minute cold start. You'll see a
message like:

```text
⚡ Cluster 0101-abc-xyz is TERMINATED — starting it now. Re-run %pdl_connect in a few minutes once it's RUNNING.
```

Re-run `%pdl_connect` after a few minutes; while the cluster is still warming up
it reports the current state (e.g. `STARTING`), and once it reaches `RUNNING`
the connect completes and the context is created.

When you name a cluster explicitly (`cluster_id=` or `cluster_name=`),
`%pdl_connect` always connects to *that* cluster — it is never silently swapped
for a different one. The automatic switch to a running cluster only kicks in
when the cluster comes from a default (the `DATABRICKS_CLUSTER_ID` env var or
your `~/.pydatalake.toml` config), where picking a running cluster saves you the
startup wait.

You can connect by name instead of ID — quote names that contain spaces:

```ipython
%pdl_connect cluster_name="My Cluster"
```

The name is resolved to an ID via the workspace API. If several clusters share
the name, the `RUNNING` one is preferred; if it's still ambiguous, pass
`cluster_id` instead.

## Running a cell on the cluster

Use `%%pdl_remote` to dispatch a cell to the cluster:

```ipython
%%pdl_remote
import platform
platform.node()
```

The cell's final bare expression is auto-displayed — its `_repr_html_()` (or
`repr()`) is rendered locally. The object itself is **not** pulled back, so
large cluster-bound data stays on the cluster unless you explicitly request it.

A matplotlib (or seaborn / pandas `.plot()`) chart drawn in the cell renders
inline in your notebook. If the cell leaves an active matplotlib figure, its
PNG is shipped back and displayed — just like the inline backend in a local
notebook, so you don't need the last line to be the figure object:

```ipython
%%pdl_remote
import matplotlib.pyplot as plt

df_on_cluster.plot()
```

Only one figure per cell is captured (the current figure when the cell ends).
**Do not call `plt.show()`** — on the cluster's inline matplotlib backend it
clears the figure before pydatalake can capture it, so the plot won't render
(you'll get a reminder note instead). Just end the cell on the plot. Interleaved
`display()` calls and interactive (plotly) charts are not yet supported.

### Shipping inputs and pulling outputs

`-i` ships named local variables to the cluster; `-o` pulls named remote
variables back into the local namespace:

```ipython
%%pdl_remote -i df_local -o summary
summary = df_local.describe()
summary
```

Both flags accept comma-separated names (e.g. `-i a,b -o x,y`). A `-i` variable
that does not exist locally, or a remote error, surfaces as a notebook error
with the cluster traceback.

### Long-running cells

Each `%%pdl_remote` cell waits up to **600 seconds** for the cluster to finish.
A cell that exceeds this raises a `TimeoutError` locally — but the command keeps
running on the cluster. Use `-t`/`--timeout` (in seconds) to extend the wait for
heavier jobs:

```ipython
%%pdl_remote -t 1800 -o model
model = train(big_df)
model
```

!!! tip "Prefer trimming the work over raising the timeout"
    A long wait usually means too much data is being pulled to the driver (e.g.
    an unbounded `spark.sql(...).toPandas()`). Add a `LIMIT`, aggregate on the
    cluster, or keep results remote and pull only summaries with `-o` before
    reaching for a larger `-t`. If a cell does time out, re-run `%pdl_connect`
    to get a clean session before the next attempt.

## Running SQL on the cluster

`%%pdl_remote_sql` runs a SQL query on the connected cluster via `spark.sql` and
**keeps the result remote** as a Spark DataFrame. Only a bounded preview is
rendered locally — the full result stays on the cluster, so this is the path for
large results. (Requires `%pdl_connect`; for SQL whose result you want
materialized locally, use `%%pdl_sql` instead, which needs no connection.)

```ipython
%%pdl_remote_sql big
SELECT customer_id, sum(amount) AS total
FROM analytics.orders
GROUP BY 1
```

The result is bound to the remote variable `big` (default `_pdl_sql_result` if
you omit the name). It **persists on the cluster**, so later `%%pdl_remote` cells
can chain more Spark work on it without re-querying:

```ipython
%%pdl_remote
big.orderBy(big.total.desc()).limit(10)
```

Flags:

- `--preview N` — rows shown in the local preview (default 20). The full frame
  stays remote regardless.
- `-o NAME` — additionally pull the **full** result to local Python as a pandas
  DataFrame named `NAME` (via `.toPandas()` on the cluster).
- `-t SECONDS` — override the default 600s wait.

```ipython
%%pdl_remote_sql big --preview 5 -o orders_pdf
SELECT * FROM analytics.orders
```

`%%pdl_remote_sql` accepts read-only queries only (`SELECT`, `SHOW`, `DESCRIBE`,
…) — a mutating statement is rejected locally before anything runs. It is
Spark-only by nature.

!!! warning "PII guard does not cover `%%pdl_remote_sql`"
    `%%pdl_sql` refuses queries returning cleartext sensitive data for AI agent
    callers. `%%pdl_remote_sql` executes on a remote Databricks session and does
    **not** yet perform that check.

!!! warning "`-o` pulls the whole result to the driver"
    `-o` runs `.toPandas()` on the full DataFrame and brings every row to your
    local kernel. For large results, prefer aggregating on the cluster first
    (chain a `%%pdl_remote` cell on the remote variable) and pull only summaries.

## Running a cell locally

`%%pdl_local` runs a cell explicitly in the local kernel:

```ipython
%%pdl_local
print("this runs locally")
```

!!! note "Why the `pdl_` prefix?"
    IPython magics share a single global namespace with no formal scoping. The
    `pdl_` prefix keeps these magics from colliding with same-named magics from
    other extensions — `%%pdl_local`, for example, avoids clashing with
    `sparkmagic`'s `%%local`.
