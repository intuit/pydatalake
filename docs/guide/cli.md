# The CLI

Use the CLI when you want to query data from your terminal, run scripts on Databricks clusters, convert notebooks, or manage authentication — without writing Python code.

All commands are available via the `pydatalake` entry point after installation.

| Command | Purpose | Example |
|---|---|---|
| `pydatalake login` | Guided setup — configures both Databricks and AWS (use `--connection` for one; `--auto` implies Databricks for headless login) | `pydatalake login --auto` |
| `pydatalake auth` | Refresh authentication tokens using existing config (no prompts) | `pydatalake auth --connection databricks` |
| `pydatalake config` | View or update settings in `~/.pydatalake.toml` | `pydatalake config --show` |
| `pydatalake query` | Execute SQL and print results to stdout (csv, json, table, parquet, or a new Google Sheet URL). Defaults to `sqlwarehouse` backend. | `pydatalake query "SELECT * FROM t" --format gsheet` |
| `pydatalake run` | Execute a local `.py` file on a running Databricks cluster | `pydatalake run script.py` |
| `pydatalake jdbc-setup` | Generate a PyCharm/DataGrip `dataSources.xml` entry for Athena (with `AwsDataCatalog` default catalog) | `pydatalake jdbc-setup` |
| `pydatalake to-dbx` | Convert local script (`# %%` cells) to Databricks notebook format | `pydatalake to-dbx script.py -o notebook.py` |
| `pydatalake to-local` | Convert Databricks notebook to local script format | `pydatalake to-local notebook.py -o script.py` |
| `pydatalake teams` | List your own team presets from `~/.pydatalake-teams.toml` | `pydatalake teams` |
| `pydatalake status` | Report connection state per backend (cached, or checked now with `--live`) | `pydatalake status --format json` |
| `pydatalake install-skills` | Install AI agent skills for Claude Code and Cursor | `pydatalake install-skills --claude --scope project` |
| `pydatalake toggle-on` | Alias for `install-skills` | `pydatalake toggle-on --claude` |
| `pydatalake uninstall-skills` | Remove AI agent skills from Claude Code and Cursor | `pydatalake uninstall-skills --scope project` |
| `pydatalake toggle-off` | Alias for `uninstall-skills` | `pydatalake toggle-off` |
| `pydatalake version` | Print installed version | `pydatalake version` |
