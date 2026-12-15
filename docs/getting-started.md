# Getting Started

## 1. Install

```shell
pip install "pydatalake[local]"
```

The `[local]` extra installs all local runtime dependencies (Databricks + Athena + DuckDB + BigQuery).
For smaller installs, choose a targeted extra from [Install extras](#install-extras).
In Databricks notebooks, you don't need extras — pyspark is already available
(`pip install pydatalake`).

See [Install extras](#install-extras) for all options.

## 2. First-time setup

Run the guided setup wizard — it configures Databricks and AWS and saves everything to
`~/.pydatalake.toml`:

```shell
pydatalake login                                  # interactive — configures both connections
pydatalake login --connection databricks          # Databricks only
pydatalake login --connection aws                 # AWS only
pydatalake login --host <databricks-url>          # go straight to Databricks
```

`login` resolves the Databricks workspace from `--host`, then a saved `[databricks]` config,
then an interactive prompt — there is no built-in default workspace. For AWS it verifies that
usable credentials are available through the standard boto3 chain (an AWS profile, SSO via
`aws sso login --profile <name>`, environment variables, or an instance role); it never shells
out to a corporate login tool.

### Team presets (optional)

If you repeat the same setup across a team, write your own presets file at
`~/.pydatalake-teams.toml` (override the path with `PYDATALAKE_TEAMS_FILE`):

```toml
[my-team.databricks]
host = "https://example.cloud.databricks.com"
profile = "pydatalake"
http_path = "/sql/1.0/warehouses/abc123"

[my-team.aws]
account_id = "000000000000"
role = "my_analyst_role"
```

Either table may also set `access_help`: text shown when a user cannot reach the team's
Databricks resources, or when the team's AWS sign-in fails.

Then list and use them:

```shell
pydatalake presets                 # list presets (reports none if you have no file)
pydatalake login --preset my-team  # apply the preset, then authenticate
```

No presets ship with the package — they bundle workspace hosts, warehouse IDs and AWS accounts,
which are deployment-specific.

If your tokens expire later, refresh them without re-running the full setup:

```shell
pydatalake auth
```

## 3. Your first query

```python
from pydatalake import DataFetcher

fetcher = DataFetcher()
df = fetcher.sql("SELECT * FROM my_table")
print(df)

# Or query a table without writing SQL
df = fetcher.table("my_schema.my_table", columns=["id", "name"], status="active")
print(df)

# Or read raw parquet from S3 (no Hive/Glue catalog entry required)
from pydatalake import read_parquet

df = read_parquet("s3://my-bucket/exports/*.parquet", limit=1000)
print(df)

# When using DataFetcher, read_parquet is only available on the duckdb backend
duckdb_fetcher = DataFetcher(backend="duckdb")
df = duckdb_fetcher.read_parquet("s3://my-bucket/exports/*.parquet", limit=1000)
```

This works identically in your local IDE and in a Databricks notebook — no code changes needed.

## 4. PyCharm / DataGrip setup (optional)

If you use PyCharm Professional, IntelliJ IDEA Ultimate, or DataGrip, `cd` into your project and run:

```shell
pydatalake jdbc-setup
```

By default this creates an `Athena (pydatalake)` entry in `.idea/dataSources.xml` pre-configured with your workgroup, AWS profile, and default catalog (`AwsDataCatalog`, or whatever `data_source` you have set under `[athena]` in `~/.pydatalake.toml`). Unqualified queries like `SELECT * FROM my_schema.my_table` resolve against that catalog automatically — no need to prefix the catalog every time.

For Databricks SQL Warehouse, run `pydatalake jdbc-setup sqlwarehouse`. This writes a `Databricks SQL (pydatalake)` datasource using `[databricks_sql]` config and embeds a short-lived access token from your Databricks CLI profile.

Re-run `pydatalake jdbc-setup athena` (Athena) or `pydatalake jdbc-setup sqlwarehouse` (Databricks) whenever credentials expire.

See the [CLI reference](cli.md#pydatalake-jdbc-setup) for all flags.

## Install extras

| Extra          | Use case                                    | Command                                                           |
|----------------|---------------------------------------------|-------------------------------------------------------------------|
| `[local]`      | Full local runtime (Databricks + Athena + DuckDB + BigQuery) | `pip install "pydatalake[local]"` |
| `[dbx]`        | Databricks SQL warehouse/remote execution locally | `pip install "pydatalake[dbx]"` |
| `[athena]`     | Athena backend locally                      | `pip install "pydatalake[athena]"` |
| `[duckdb]`     | DuckDB backend locally (AWS Glue + S3)      | `pip install "pydatalake[duckdb]"` |
| `[bigquery]`   | BigQuery backend locally (Google Cloud)     | `pip install "pydatalake[bigquery]"` |
| `[notebook]`   | Notebook magics (IPython)                   | `pip install "pydatalake[notebook]"` |
| *(none)*       | Databricks notebooks (pyspark built-in)     | `pip install pydatalake`          |

## Installation methods

### Poetry

```shell
poetry add pydatalake
```

### pip (virtual environment)

```shell
python -m venv .venv
source .venv/bin/activate
pip install "pydatalake[local]"
```

### pipx (CLI only)

If you only need the `pydatalake` / `pdl` commands and won't `import pydatalake`:

```shell
pipx install 'pydatalake[local]'
```
