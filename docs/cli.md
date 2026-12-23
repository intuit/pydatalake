# CLI Reference

pydatalake provides a command-line interface for authentication, configuration, remote execution,
and notebook conversion.

## Shortcuts

`pdl` is an alias for `pydatalake` — both invoke the same CLI. All examples below use the full name
but `pdl` works everywhere.

| Shorthand | Full command | Description |
|-----------|-------------|-------------|
| `pdl` | `pydatalake` | Binary alias |
| `q` | `query` | Run SQL queries |
| `cols` | `columns` | List table columns |
| `cfg` | `config` | View/update config |
| `-b` | `--backend` | Backend flag (for `query`/`columns`) |
| `-c` | `--connection` | Connection flag (for `login`/`auth`) |
| `-d` | `--database` | Database flag |

Example: `pdl q "SELECT 1" -b athena -d my_db` is equivalent to `pydatalake query "SELECT 1" --backend athena --database my_db`.

## Shell Completions

pydatalake supports tab completion for Bash, Zsh, Fish, and PowerShell:

```shell
pydatalake --install-completion    # install completion for your shell
pydatalake --show-completion       # show completion script (for manual setup)
```

After installing, restart your shell or source the completion script.

## Installation

The fastest way to get the CLI globally is with [pipx](https://pipx.pypa.io/):

```shell
pipx install 'pydatalake[local]'
```

Alternatively, install with `pip` inside a virtual environment — see [Getting Started](getting-started.md#installation-methods) for all options.

The CLI checks for updates every 24 hours and prints a notification when a newer version is available.

## `pydatalake version`

Print the installed pydatalake version (written to stdout, so it can be piped or
captured):

```shell
pydatalake version
pydatalake --version    # equivalent flag (also -V)
```

## `pydatalake upgrade`

Upgrade pydatalake with pip or pipx, whichever installed it, then re-sync the agent skills.

```shell
pydatalake upgrade          # does nothing when already up to date
pydatalake upgrade --force  # upgrade without checking the version first
```

Once a day the CLI checks PyPI for a newer release and shows an "Update available" notice
until you upgrade. Set `PYDATALAKE_NO_UPDATE_CHECK=1` to switch the check off. It is also
skipped in CI and for editable installs.

## `pydatalake login`

Authenticate with Databricks and AWS. Configures both connections in sequence by default:

```shell
pydatalake login                              # guided setup — configures both connections
pydatalake login --connection databricks      # configure Databricks only
pydatalake login --auto                       # agents / headless — implies databricks, no prompts, in-context OAuth
pydatalake login --connection aws             # configure AWS only
pydatalake login --host <url>                 # skip prompts, go straight to Databricks
pydatalake login --profile <name>             # skip prompts, go straight to Databricks
pydatalake login --preset my-team             # preset config + full auth (no prompts)
pydatalake login --reset-profile              # after a workspace URL change
```

If a connection tool is missing (e.g., no `databricks` CLI, or no usable AWS credentials), the
setup gracefully skips that connection with a warning and continues with the other.

**Preset** (`--preset`, also accepted as `--team`): applies a preset from your own presets file
and runs Databricks OAuth, skipping the workspace URL prompt. Presets that omit `http_path`
still prompt for cluster
and warehouse after OAuth. When a preset includes a pre-configured warehouse, login verifies that
you can access it — if not, it exits with an error and does not save the warehouse config. If such
a preset does not also pin a `cluster_id`, login auto-selects one after OAuth (a running cluster if
available, otherwise the first accessible) so remote execution works. Use `pydatalake presets` to see
the presets you have defined.

**Auto mode** (`--auto`, Databricks only): skips every prompt and auto-selects the best cluster and SQL warehouse (a running one if available, otherwise the first accessible). It implies `--connection databricks`, so `pydatalake login --auto` is sufficient on its own. In a headless shell (AI agent or IDE) it uses the in-context OAuth flow — printing a clickable link — instead of exiting, so agents can authenticate without an interactive terminal; in an interactive shell it still wraps `databricks auth login`. It cannot be combined with `--preset` or `--connection aws`, and it exits with an error if no SQL warehouse is accessible.

**Stale profile** (`--reset-profile`): the Databricks CLI refuses to log in when the profile named in `~/.databrickscfg` — or the file named by `DATABRICKS_CONFIG_FILE`, which takes precedence — records a *different* host than the one being requested. That is what happens when a workspace URL changes. `login` and `auth` detect this and print both hosts plus the fix instead of the CLI's bare conflict error. Re-run with `--reset-profile` to repoint the profile's `host` in place — applied before authentication on every path, so it takes effect even when no browser login is needed; the other keys (`account_id`, `workspace_id`, `auth_type`) are preserved and a backup is written to `~/.databrickscfg.bak`. When the profile is absent or the file is unreadable, the check is skipped and login proceeds as normal.

**Databricks flow**: runs `databricks auth login`, then lets you pick a cluster and SQL warehouse. Settings saved to `~/.pydatalake.toml`. There is no built-in default workspace — the host is resolved from `--host`, then the saved `[databricks]` config, then an interactive prompt. (To *refresh* the currently-saved workspace without changing it, use `pydatalake auth`.)

**Athena flow**: prompts for AWS account ID, role, and workgroup, then verifies that usable AWS credentials are available through the standard boto3 chain — an AWS profile, SSO (`aws sso login --profile <name>`), environment variables, or an instance role. Settings saved under `[athena]` in `~/.pydatalake.toml`.

## `pydatalake presets`

List the presets you have defined and their configured backends (`pydatalake teams` is an alias):

```shell
pydatalake presets
```

Presets are **user-supplied** — none ship with the package. Write them to
`~/.pydatalake-teams.toml` (or point `PYDATALAKE_TEAMS_FILE` at another path) using one
sub-table per team:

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

With no presets file, `pydatalake presets` reports none. Use `pydatalake login --preset <name>` to
authenticate with a preset.

## `pydatalake auth`

Refresh authentication tokens for configured connections using existing config. Unlike `login`,
this command never prompts — it reads `~/.pydatalake.toml` and runs the auth commands directly.

```shell
pydatalake auth                          # refresh all configured connections
pydatalake auth --connection databricks  # refresh Databricks only
pydatalake auth --connection aws         # refresh AWS only
pydatalake auth --connection databricks --reset-profile  # after a workspace URL change
```

Requires `~/.pydatalake.toml` to exist with the relevant config sections already configured.
Run `pydatalake login` first if you haven't set up config yet.

**Databricks**: first attempts a silent token refresh — the SDK mints a fresh access token from
your cached refresh token with **no browser**. Only when that refresh token is missing or expired
does it fall back to the interactive `databricks auth login --host <host> --profile <profile>` flow
(values from the `[databricks]` section). That fallback runs the same stale-profile check as
`login` — see [`--reset-profile`](#pydatalake-login) — and reports the failure without aborting the
other connections being refreshed.

**AWS**: re-verifies credentials from the standard boto3 chain using the profile in the `[athena]` section. Refresh them with your own credential tooling first — e.g. `aws sso login --profile <name>` for SSO profiles.

## `pydatalake status`

Report the cached connection state for each backend (does not run a live query — use `pydatalake ping` for that).

```shell
pydatalake status                # formatted panel
pydatalake status --format json  # machine-readable output for scripts / agents
pydatalake status --live         # check each connection's credentials now
```

`--live` asks each configured backend whether the saved credentials still work, without going through a warehouse or cluster (BigQuery runs a `SELECT 1`). A `connected` or `failed` result is saved as the new status. A backend that cannot be reached (timeout, network error) is shown as `unreachable` and its saved status is left alone. With `--live`, the JSON payload adds `"live": true`, and each configured connection carries `elapsed_s` and, when not connected, a `detail` reason. The command exits 1 when any configured connection is `failed` or `unreachable`.

`--format swiftbar` prints the same live check as a [SwiftBar](https://github.com/swiftbar/SwiftBar) menu. It always checks live and always exits `0`. You don't normally run it yourself: [`pydatalake install-menubar`](#pydatalake-install-menubar) sets it up.

The JSON payload exposes an overall `status` (`ok` / `partial` / `failed` / `not_configured`) plus a per-connection `state` (`connected` / `failed` / `not_configured`, and `unreachable` with `--live`). Connected backends also carry `authed_ago` — how long ago you last authenticated (recorded on `login` / `auth`, not on passive checks). Databricks additionally carries `expires_in` (its access-token refresh countdown); AWS does not, because its STS credential expiry is not knowable locally:

```json
{
  "status": "ok",
  "connections": {
    "databricks": {"state": "connected", "expires_in": "23h", "authed_ago": "3h ago"},
    "athena": {"state": "connected", "authed_ago": "3h ago"},
    "bigquery": {"state": "not_configured"}
  }
}
```

The formatted panel shows the same relative fact as a dim `(authed 3h ago)` suffix next to each connected backend. The panel deliberately shows only `authed_ago` (uniform across backends); the Databricks `expires_in` refresh countdown is exposed in `--format json` only, for programmatic consumers.

Exits `1` when any connection is `failed`, otherwise `0` (all-`not_configured` is not an error).

## `pydatalake config`

Manage settings stored in `~/.pydatalake.toml`:

```shell
pydatalake config                                                    # view current config (default)
pydatalake config --show                                             # same as above
pydatalake config -c 0222-060058-j5mttouq --profile my-workspace    # save Databricks settings
pydatalake config --host <url>                                       # save workspace URL
pydatalake config --purge                                            # delete ~/.pydatalake.toml (with confirmation)
pydatalake config --purge --yes                                      # delete without confirmation

# SQL warehouse settings (saved to [databricks_sql] section)
pydatalake config --server-hostname <host> --http-path <path>
pydatalake config --sql-catalog my_catalog --sql-schema my_schema

# Athena settings (saved to [athena] section)
pydatalake config --database my_db --workgroup my_wg --data-source AwsDataCatalog
pydatalake config --aws-profile my-profile --region us-east-1
pydatalake config --aws-account-id 000000000000 --aws-role my_analyst_role
```

Running `pydatalake config` with no flags defaults to showing the current configuration. Use `--purge` to delete the config file entirely (prompts for confirmation unless `--yes` is passed).

## `pydatalake run`

Execute a local Python file on a running Databricks cluster:

```shell
pydatalake run script.py                           # uses config for cluster & profile
pydatalake run script.py -c <cluster-id>           # override cluster ID
pydatalake run script.py --convert                 # convert local format before sending
pydatalake run script.py --timeout 300             # custom timeout (default: 600s)
pydatalake run script.py --host <url> --token <t>  # explicit auth (skip .databrickscfg)
```

**Resolution order for cluster ID:** `--cluster-id` flag → `DATABRICKS_CLUSTER_ID` env var → `~/.pydatalake.toml`

**Resolution order for profile:** `--profile` flag → `~/.pydatalake.toml`

## `pydatalake shell`

Start an interactive Python REPL whose every line runs on a Databricks cluster.
State persists across lines (variables, imports), and a trailing bare expression
echoes its `repr()` like the standard `>>>` prompt:

```shell
pydatalake shell                          # uses config for cluster & profile
pydatalake shell -c <cluster-id>          # connect by cluster ID
pydatalake shell --cluster-name "My Cluster"  # connect by name
pydatalake shell --profile <p> --host <url>   # explicit auth
```

Inside the shell:

```text
>>> import pandas as pd
>>> df = pd.DataFrame({"x": [1, 2, 3]})
>>> df.x.sum()
6
```

Meta-commands (everything else is Python, run on the cluster):

| Command          | Effect                                            |
| ---------------- | ------------------------------------------------- |
| `:help`          | List meta-commands                                |
| `:local <code>`  | Run one line in the **local** Python process      |
| `:exit` / `:quit`| Leave the shell (Ctrl-D also exits)               |

Requires the `prompt-toolkit` package (included in the `local` and `notebook`
extras: `pip install "pydatalake[local]"`).

**Resolution order for cluster ID:** `--cluster-id` flag → `DATABRICKS_CLUSTER_ID` env var → `~/.pydatalake.toml`

## `pydatalake query`

Run a SQL query via Databricks or Athena and print results to stdout. Requires `pydatalake login` to have been run first.

```shell
pydatalake query "SELECT * FROM my_table"
pydatalake query -f query.sql
pydatalake query "SELECT ..." --format json --limit 50
pydatalake query "SELECT ..." --format gsheet
pydatalake query "SELECT ..." --database my_db
pydatalake query "SELECT ..." --sql-dialect spark
pydatalake query --backend athena "SELECT * FROM my_table"
pydatalake query --backend athena --workgroup my_wg --region us-east-1 "SELECT * FROM t"
```

| Flag | Default | Description |
|---|---|---|
| `query` (positional) | -- | SQL string (mutually exclusive with `-f`) |
| `-f / --file` | -- | Read SQL from file |
| `--format` | `auto` | Output format: `auto`, `csv`, `gsheet`, `json`, `parquet`, `table`, `tsv`. `auto` uses `table` in a terminal, `csv` when piped. |
| `-o / --output` | -- | Output file path (required for `parquet` format; not supported for `gsheet`) |
| `--limit` | `100` | Max rows (`0` for no limit) |
| `--database` | `default` | Database/schema override |
| `--sql-dialect` | `None` | `spark` or `trino` |
| `--backend` | `sqlwarehouse` | `sqlwarehouse`, `sparkremote`, `athena`, `duckdb`, or `bigquery` |
| `--workgroup` | config/default | Athena workgroup (athena backend only) |
| `--aws-profile` | config/default | AWS profile (athena backend only) |
| `--region` | config/default | AWS region (athena backend only) |
| `--data-source` | config/default | Athena data source (athena backend only) |
| `--timeout` | `600` | Query timeout in seconds (`sparkremote` backend only; rejected for other backends) |

Data goes to **stdout** (clean, parseable); errors go to **stderr**. With `--format gsheet`, stdout contains only the new Google Sheet URL so it can be redirected or piped.

!!! tip "BigQuery is a separate cloud"
    BigQuery data lives in Google Cloud, not the lake reached by the other backends, so there is
    no cross-cloud fallback. Pass `-b bigquery` and reference tables as BigQuery `dataset.table`
    (e.g. `pydatalake query "SELECT ... FROM my_dataset.my_table" -b bigquery`). Use
    `pydatalake ls-databases` / `pydatalake ls-tables <dataset>` to find datasets and tables.
    Auth via `pdl login -c bigquery`.

## `pydatalake columns`

List column names (and optionally data types) for a table. Each backend uses its native metadata query (`DESCRIBE TABLE` for Databricks, `information_schema` for Athena, Glue catalog for DuckDB) with automatic fallback.

```shell
pydatalake columns schema.my_table
pydatalake columns schema.my_table --types
pydatalake columns schema.my_table --format json
pydatalake columns schema.my_table --backend sqlwarehouse
```

| Flag | Default | Description |
|---|---|---|
| `table` (positional) | -- | Fully-qualified table name (`schema.table`) |
| `--format` | `auto` | Output format: `auto`, `csv`, `json`, `table`. `auto` uses `table` in a terminal, `csv` when piped. |
| `--types` | `False` | Include column data types in output |
| `--backend` | `sqlwarehouse` | `sqlwarehouse`, `athena`, `sparkremote`, or `duckdb` |
| `--database` | `default` | Database/schema override |
| `--sql-dialect` | `None` | `spark` or `trino` |
| `--workgroup` | config/default | Athena workgroup (athena backend only) |
| `--aws-profile` | config/default | AWS profile (athena backend only) |
| `--region` | config/default | AWS region (athena backend only) |
| `--data-source` | config/default | Athena data source (athena backend only) |

Default backend is **sqlwarehouse** with automatic **athena** fallback if the primary returns no results. This makes column discovery fast and reliable in a single command.

## `pydatalake part-cols` (alias: `partition-columns`)

List partition column names for a table. Each backend uses native metadata lookups (Glue metadata
for Athena/DuckDB, `DESCRIBE TABLE` parsing for Spark-dialect backends).

```shell
pydatalake part-cols schema.my_table
pydatalake part-cols schema.my_table --format json
pydatalake part-cols schema.my_table --backend duckdb
```

| Flag | Default | Description |
|---|---|---|
| `table` (positional) | -- | Fully-qualified table name (`schema.table`) |
| `--format` | `auto` | Output format: `auto`, `csv`, `json`, `table`. `auto` uses `table` in a terminal, `csv` when piped. |
| `--backend` | `auto` | `auto`, `sqlwarehouse`, `athena`, `sparkremote`, or `duckdb` |
| `--database` | `default` | Database/schema override |
| `--sql-dialect` | `None` | `spark` or `trino` |
| `--workgroup` | config/default | Athena workgroup (athena backend only) |
| `--aws-profile` | config/default | AWS profile (athena backend only) |
| `--region` | config/default | AWS region (athena backend only) |
| `--data-source` | config/default | Athena data source (athena backend only) |

Default backend is **auto**: it prefers **duckdb** for fastest metadata resolution (Glue lookup),
then falls back to **sqlwarehouse** when DuckDB metadata path is unavailable.

## `pydatalake ls-tables` (alias: `list-tables`)

List table names within a database. **BigQuery only** today — the `dataset`
argument is a BigQuery dataset; other backends raise an error.

```shell
pydatalake ls-tables my_dataset
pydatalake ls-tables my_dataset --format json
```

| Flag | Default | Description |
|---|---|---|
| `dataset` (positional) | -- | Database/dataset to list tables from (BigQuery dataset) |
| `--format` | `auto` | Output format: `auto`, `csv`, `json`, `table`. `auto` uses `table` in a terminal, `csv` when piped. |
| `--backend` | `bigquery` | BigQuery only today; other backends raise an error |

## `pydatalake ls-databases` (alias: `list-databases`)

List database/dataset names. **BigQuery only** today — lists datasets in the
configured project; other backends raise an error.

```shell
pydatalake ls-databases
pydatalake ls-databases --format json
```

| Flag | Default | Description |
|---|---|---|
| `--format` | `auto` | Output format: `auto`, `csv`, `json`, `table`. `auto` uses `table` in a terminal, `csv` when piped. |
| `--backend` | `bigquery` | BigQuery only today; other backends raise an error |

## `pydatalake describe`

Show the full schema of a table by running `DESCRIBE <table>` with no row limit.

```shell
pydatalake describe schema.my_table
pydatalake describe schema.my_table --format json
pydatalake describe schema.my_table --format parquet -o schema.parquet
pydatalake describe schema.my_table --backend athena
```

| Flag | Default | Description |
|---|---|---|
| `table` (positional) | -- | Fully-qualified table name (`schema.table`) |
| `--format` | `auto` | Output format: `auto`, `csv`, `gsheet`, `json`, `parquet`, `table`, `tsv` |
| `-o / --output` | -- | Output file path (required for `parquet` format; not supported for `gsheet`) |
| `--backend` | `sqlwarehouse` | `sqlwarehouse`, `athena`, `sparkremote`, or `duckdb` |
| `--time` | `False` | Print execution time to stderr |

Column names in the result vary by backend (Databricks: `col_name`, `data_type`, `comment`; Athena: `col_name`, `data_type`). Use `pydatalake columns` when you only need a list of column names.

## `pydatalake install-skills` (alias: `toggle-on`)

Install pydatalake agent skills for Claude Code and/or Cursor. Skills are also auto-installed
on every `pydatalake` CLI invocation when the target directories exist.

```shell
pydatalake install-skills                      # install for both Claude Code and Cursor (global)
pydatalake install-skills --claude             # Claude Code only
pydatalake install-skills --cursor             # Cursor only
pydatalake install-skills --scope project      # install into ./.claude/skills/ and ./.cursor/skills/
pydatalake toggle-on                           # same as install-skills
```

| Flag | Default | Description |
|---|---|---|
| `--claude` | `False` | Install for Claude Code only |
| `--cursor` | `False` | Install for Cursor only |
| `--scope` | `global` | `global` installs under `~/`, `project` installs under `./` |

## `pydatalake uninstall-skills` (alias: `toggle-off`)

Remove pydatalake agent skills from Claude Code and/or Cursor:

```shell
pydatalake uninstall-skills                    # remove from both Claude Code and Cursor (global)
pydatalake uninstall-skills --claude           # Claude Code only
pydatalake uninstall-skills --cursor           # Cursor only
pydatalake uninstall-skills --scope project    # remove from ./.claude/skills/ and ./.cursor/skills/
pydatalake toggle-off                          # same as uninstall-skills
```

Safe to run even if skills were never installed. Note that skills auto-sync on every CLI
invocation, so to fully remove skills, also uninstall the package.

## `pydatalake install-menubar`

Show live connection status in the macOS menubar, so you notice an expired connection before a query fails. Requires [SwiftBar](https://github.com/swiftbar/SwiftBar), which pydatalake does not install for you:

```shell
brew install --cask swiftbar   # then open SwiftBar once and choose a plugin folder
pydatalake install-menubar
```

This writes a small `pydatalake.10m.sh` plugin into SwiftBar's plugin folder. The plugin runs `pydatalake status --live` every 10 minutes, and **Check now** in the menu runs it sooner. Like `status --live`, each check saves `connected` / `failed` results to `~/.pydatalake.toml`. Each check contacts every configured backend (BigQuery runs a `SELECT 1` job), may refresh the Databricks token, and runs any AWS credential helper you have configured.

| Icon | Meaning |
|------|---------|
| Green | Every configured connection is connected |
| Yellow | A backend didn't respond (network problem); credentials unknown |
| Red | A connection's credentials failed |
| Grey | Nothing is configured yet |

Each connection's row shows its state and the reason. A failed connection gets a **Reconnect** item, which opens Terminal and runs `pydatalake auth -c <connection>`, then refreshes the menu. Unreachable connections get none: check your network instead.

The plugin calls the CLI by its full path, so `pipx upgrade` updates the menubar with no reinstall. It also saves your shell's `PATH` at install time, because SwiftBar's own `PATH` can't see tools like the `databricks` CLI. Re-run `install-menubar` if you reinstall pydatalake somewhere else or move those tools. The menu sees only that `PATH`, not other shell variables such as `AWS_PROFILE` or proxy settings, so a connection that depends on them can show as failed in the menu while it works in your terminal. The saved `PATH` is written into the plugin file, so check it before committing the plugin folder to a dotfiles repo. On Windows and Linux the command explains that the menubar is macOS only and exits `1`.

## `pydatalake uninstall-menubar`

Remove the menubar plugin from SwiftBar. It's safe to run when nothing is installed, including on Windows and Linux.

```shell
pydatalake uninstall-menubar
```

## `pydatalake jdbc-setup`

Generate an IntelliJ-family (PyCharm, DataGrip, IntelliJ IDEA) Database-tool data source entry for your configured backend.

```shell
pydatalake jdbc-setup athena                   # writes Athena datasource (auto-refreshes AWS creds)
pydatalake jdbc-setup sqlwarehouse             # writes Databricks SQL datasource (auto-refreshes OAuth)
pydatalake jdbc-setup --dry-run                # print the XML without writing
pydatalake jdbc-setup --no-refresh             # skip the automatic credential refresh
pydatalake jdbc-setup --name "Athena prod"     # custom display name
pydatalake jdbc-setup -o path/to/dataSources.xml
pydatalake jdbc-setup --ide datagrip           # pycharm (default), intellij, or datagrip
```

Both backends refresh credentials automatically before writing the datasource, so refreshing an expired token is a single command — just re-run `pydatalake jdbc-setup <backend>`. After refreshing, delete the previous entry from your IDE's Database tool to avoid stale connections piling up.

Athena mode (`backend=athena`) reads `[athena]` from `~/.pydatalake.toml` (region, AWS profile, workgroup, data_source) and merges an entry into `dataSources.xml` idempotently — re-running with the same config updates the existing entry in place (matched by a deterministic UUID5). The driver's `Catalog` property is set to your configured `data_source` (default `AwsDataCatalog`), so unqualified SQL like `SELECT * FROM schema.table` resolves against that catalog in the IDE. With `aws_profile = "default"` the driver uses the standard AWS credential chain, so no `default` profile needs to exist.

Databricks mode (`backend=sqlwarehouse`) reads `[databricks_sql]` (`server_hostname`, `http_path`, optional `catalog`/`schema`) and writes a Databricks datasource with a short-lived access token minted from your Databricks CLI profile.

Use `pydatalake status` to check the remaining lifetime of each backend's token before kicking off long-running queries.

| Flag | Default | Description |
|---|---|---|
| `backend` | required | `athena` or `sqlwarehouse` |
| `-o`, `--output` | `./.idea/dataSources.xml` | Target XML file |
| `--name` | backend-specific default | Display name in the IDE |
| `--no-refresh` | off | Skip the automatic credential refresh before writing the datasource |
| `--dry-run` | off | Print XML, write nothing |
| `--ide` | `pycharm` | `pycharm`, `intellij`, or `datagrip` (all produce identical output) |

## `pydatalake to-dbx`

Convert a local `.py` script (with `# %%` cell markers) to Databricks notebook format:

```shell
pydatalake to-dbx script.py              # convert local → Databricks (stdout)
pydatalake to-dbx script.py -o out.py    # convert local → Databricks (file)
```

## `pydatalake to-local`

Convert a Databricks notebook to local `.py` format:

```shell
pydatalake to-local notebook.py          # convert Databricks → local (stdout)
pydatalake to-local notebook.py -o out.py
```
