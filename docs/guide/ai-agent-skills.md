# AI Agent Skills

## What they are

pydatalake ships two agent skills for AI coding agents (Claude Code, Cursor), both installed to **both** tools:

- **`pydatalake-lib`** — the **in-code Python API** skill (`DataFetcher`, `DataWriter`, notebook conversion, `RemoteSession`, Google Sheets).
- **`pydatalake-cli`** — the **CLI surface** skill (terminal queries, schema inspection, setup/auth, diagnostics).

Both are self-contained and auto-sync when the installed version changes, so there is no extra infrastructure to resolve.

## What they replace

Previously, getting an AI agent to query data required setting up a **Databricks MCP server** — an external service that exposes Databricks APIs to the agent. This meant:

- Extra infrastructure to deploy and maintain
- A running Databricks cluster for every agent interaction
- MCP server configuration per project

With pydatalake skills, **none of this is needed**. The skills ship with the library, install with one command, and work with local backends (Athena) — no cluster required for exploratory queries.

## What agents can do

With `pydatalake-lib` (in-code Python API), agents can:

- **Query / read data** — build `DataFetcher` calls to read tables into DataFrames
- **Write data** — insert DataFrames into Databricks tables with `DataWriter`
- **Inspect schema in code** — discover columns and partition columns
- **Convert notebooks** — transform between local and Databricks formats
- **Run code on a cluster** — interactive cell magics / `RemoteSession`
- **Read / write Google Sheets**

With `pydatalake-cli` (CLI surface), agents can:

- **Run queries and inspect schema** from the terminal (`pydatalake query`, `describe`, `columns`, `part-cols`)
- **Set up and authenticate** — guided login and credential refresh (`pydatalake login`, `auth`)
- **Check connection state** — `pydatalake status` / `ping`

## How to install

Both skills auto-sync whenever you run any `pydatalake` CLI command, and can be installed explicitly:

```shell
pydatalake install-skills                      # install for both Claude Code and Cursor (global)
pydatalake install-skills --claude             # Claude Code only
pydatalake install-skills --cursor             # Cursor only
pydatalake install-skills --scope project      # install into current project directory
pydatalake toggle-on                           # alias for install-skills
```

## How to uninstall

```shell
pydatalake uninstall-skills                    # remove from both Claude Code and Cursor (global)
pydatalake uninstall-skills --claude           # Claude Code only
pydatalake uninstall-skills --cursor           # Cursor only
pydatalake uninstall-skills --scope project    # remove from current project directory
pydatalake toggle-off                          # alias for uninstall-skills
```

To fully remove skills, also uninstall the package — skills auto-sync on every CLI invocation.

## Using the skills

The **`pydatalake-lib`** skill triggers automatically when you ask an agent about the **Python API** — reading a table into a DataFrame, writing with `DataWriter`, converting a notebook, etc. It presents an interactive menu covering query/read, write, schema inspection, notebook conversion, cluster execution, and Google Sheets.

The **`pydatalake-cli`** skill triggers automatically for **CLI tasks** — setup, auth, running a one-off query, inspecting a table's schema, diagnostics — in both Claude Code and Cursor.

### Cursor rule

To make Cursor reliably reach for `pydatalake-cli` on data tasks, `install-skills` also drops a small Cursor **rule** at `.cursor/rules/pydatalake.mdc`, following the same scope as the skills — `~/.cursor/rules/` for a global install or `./.cursor/rules/` for a project install. It is a routing hint only; the skills own the actual workflows. The rule is removed by `uninstall-skills` (your own `.cursor/rules/` entries are left untouched).
