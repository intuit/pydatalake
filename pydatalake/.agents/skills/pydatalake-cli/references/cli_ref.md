# CLI reference

`pdl` is a binary alias for `pydatalake`. **Run `pydatalake <command> --help` for the
authoritative, current flags** — this file gives the mental model, not an exhaustive flag list
(which drifts). `pydatalake --help` lists every command grouped by panel.

## Read-only data commands

| Command | What it does |
|---------|--------------|
| `pydatalake query "<SQL>"` (alias `q`) | Run a SQL query. Reads SQL from stdin with `-`. `--format` renders `table` (default), `csv`, `json`, or `gsheet` (writes results to a new Google Sheet). `--no-cache`, `--time`, `--explain` available. `--timeout <secs>` raises the query timeout — **sparkremote backend only** (rejected for others). |
| `pydatalake table <schema.table>` | `SELECT *` shorthand. `--limit/-n` to cap rows. |
| `pydatalake describe <schema.table>` | Physical schema of a lake table (DESCRIBE). `--format` for machine output. |
| `pydatalake columns <schema.table>` (alias `cols`) | Column names + types, with automatic backend fallback. |
| `pydatalake part-cols <schema.table>` (alias `partition-columns`) | Partition columns only. |
| `pydatalake ls-tables <dataset>` (alias `list-tables`) | List tables in a database. **BigQuery only** (`--backend` defaults to `bigquery`); other backends error. |
| `pydatalake ls-databases` (alias `list-databases`) | List databases/datasets. **BigQuery only** (`--backend` defaults to `bigquery`); other backends error. |

Common short flags: `-b` (`--backend`), `-c` (`--connection`), `-d` (`--database`).
`-n` (`--limit`, on `table`) and `-t` (`--timeout`, on `ping`) are command-specific.
Backends: `sparkremote`, `sqlwarehouse`, `athena`, `duckdb`, `bigquery`.

## BigQuery is a separate cloud

BigQuery data lives in **Google Cloud**, not in your AWS/Databricks lake. Route BigQuery
requests explicitly to the `bigquery` backend:

```shell
pydatalake query "SELECT ... FROM my_dataset.my_table" -b bigquery
```

- Tables are BigQuery `dataset.table` refs (e.g. `my_dataset.my_table`).
- To find a dataset or table, use `pydatalake ls-databases` and
  `pydatalake ls-tables <dataset>` (both `bigquery`-only), or ask the user for the
  qualified name.
- Auth: `pdl login -c bigquery`. There is **no** cross-cloud fallback to sqlwarehouse/athena.

## Auth & setup

`pydatalake login` / `auth` / `teams` / `config` (`cfg`), `pydatalake ping`, `pydatalake status`.
See [setup](./setup.md) for the full flow. **Never run `pydatalake config` to edit connections** —
configuration is owned by `pydatalake login`.

## Conversion & execution

`pydatalake to-dbx` / `to-local` (notebook conversion), `pydatalake run` (batch remote execution),
`pydatalake shell` (interactive remote Python REPL).

## Integrations & maintenance

`pydatalake jdbc-setup` (PyCharm/DataGrip datasource),
`pydatalake install-menubar` / `uninstall-menubar` (macOS menubar status, needs SwiftBar),
`pydatalake install-skills` / `uninstall-skills` (agent skills),
`pydatalake version`, `pydatalake upgrade`.

For anything not covered here, run `pydatalake <command> --help`.
