# Installation & Configuration

## Install methods

| Method | When to use | Command |
|---|---|---|
| **pip** | You're working in a project virtualenv and need pydatalake as a library in your Python code (notebooks, scripts). | `pip install "pydatalake[local]"` |
| **poetry** | Same as pip, but your project uses Poetry for dependency management. | `poetry add pydatalake` |
| **pipx** | You only need the `pydatalake` CLI globally (e.g. `pydatalake query`, `pydatalake login`) and don't plan to `import pydatalake` in your code. | `pipx install "pydatalake[local]"` |

## Install extras

| Extra | Use case |
|---|---|
| `[local]` | Local development — installs awswrangler, databricks-sdk, databricks-sql-connector, duckdb, google-cloud-bigquery, pandas |
| `[dbx]` | Databricks SQL warehouse / remote execution only |
| `[athena]` | Athena backend only |
| `[duckdb]` | DuckDB backend only (AWS Glue + S3) |
| `[bigquery]` | BigQuery backend only (Google Cloud) |
| `[notebook]` | Notebook magics (IPython) |
| *(none)* | Databricks notebooks — pyspark is already available in the environment |

pydatalake is published on [PyPI](https://pypi.org/project/pydatalake/), so no index
configuration is needed.

The CLI checks for updates automatically every 24 hours and notifies when a newer version is available.

---

## Configuration file

All configuration is stored in `~/.pydatalake.toml`, organized into three sections:

### Databricks cluster settings

```toml
[databricks]
cluster_id = "0222-060058-j5mttouq"
profile = "my-workspace"
```

### SQL warehouse settings

```toml
[databricks_sql]
server_hostname = "example.cloud.databricks.com"
http_path = "/sql/1.0/warehouses/abc123"
catalog = "main"
schema = "analytics"
```

### Athena / AWS settings

```toml
[athena]
database = "analytics"
workgroup = "primary"
data_source = "AwsDataCatalog"
region = "us-east-1"
aws_profile = "default"
aws_account_id = "000000000000"
aws_role = "my_analyst_role"
```

`aws_profile = "default"` uses the standard AWS credential chain (environment
variables, `AWS_PROFILE`, `~/.aws`, instance role), so no `default` profile needs to
exist. Any other name selects that profile.

## Resolution hierarchy

Configuration values are resolved in this order (first match wins):

1. **Explicit parameter** passed to `DataFetcher()` or CLI flag
2. **Environment variable** (Databricks only, e.g. `DATABRICKS_CLUSTER_ID`)
3. **Config file** (`~/.pydatalake.toml`)
4. **Built-in defaults** — database `default`, workgroup `primary`, catalog `AwsDataCatalog`,
   region from `AWS_DEFAULT_REGION` (else `us-east-1`). The Databricks host, AWS account ID, AWS
   role and BigQuery project/dataset have **no** default and must be configured.

Manage your config with:

```shell
pydatalake config --show          # view current settings
pydatalake config --purge         # delete config file
pydatalake config <flags>         # update specific settings
```
