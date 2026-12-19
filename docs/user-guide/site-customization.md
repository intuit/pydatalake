# Site Customization

An organization can adapt pydatalake to its own lake without forking it: ship a small
package next to pydatalake that sets defaults, adds checks, and adds or replaces CLI commands.
Users keep `import pydatalake` and the `pdl` command.

## How it works

If a module named `pydatalake_site` is installed, pydatalake imports it:

- `pydatalake_site` is imported at the end of `import pydatalake`.
- `pydatalake_site.cli` is imported when the CLI loads, after the built-in commands.

Both are optional, and nothing happens when they are absent. This is the same idea as Python's
`sitecustomize`. An error raised inside an installed site module is not swallowed.

Only one `pydatalake_site` can be installed in an environment.

## Packaging

The site package depends on `pydatalake` and ships the `pydatalake_site` module. It declares no
console scripts, because `pdl` comes from pydatalake.

```toml
[project]
name = "acme-pydatalake"
version = "1.0.0"
dependencies = ["pydatalake"]

[tool.poetry]
packages = [{include = "pydatalake_site"}]
```

```text
pydatalake_site/
├── __init__.py   # defaults, credential helper, query checks
├── cli.py        # CLI commands, help links, skills
├── teams.toml    # optional team presets
└── skills/       # optional agent skills
```

## What a site module can set

Everything below is supported. Anything else in pydatalake is internal and may change.

### Defaults

Set these in `pydatalake_site/__init__.py`. It runs before the rest of pydatalake is imported,
so every later reader sees the new values.

```python
from pydatalake import _constants

_constants.PACKAGE_NAME = "acme-pydatalake"  # `pdl version` and skill sync use its version
_constants.DEFAULT_DBX_HOST = "https://acme.cloud.databricks.com"
_constants.DEFAULT_DBX_SERVER_HOSTNAME = "acme.cloud.databricks.com"
_constants.DEFAULT_DBX_HTTP_PATH = "/sql/1.0/warehouses/abc123"
_constants.DEFAULT_WORKGROUP = "acme"
_constants.DEFAULT_AWS_ACCOUNT_ID = "111122223333"
_constants.DEFAULT_AWS_ROLE = "acme_analyst"
```

`DEFAULT_DATABASE`, `DEFAULT_REGION` and `DEFAULT_BIGQUERY_PROJECT` can be set the same way.

A user's own `~/.pydatalake.toml` and explicit arguments still take precedence.

### Package index

Set the [simple index](https://peps.python.org/pep-0503/) URL of a private package. The
update check and `pdl upgrade` read the latest version of `PACKAGE_NAME` from it. It must be
readable without credentials. A package under a name other than `pydatalake` is never looked
up on PyPI, so without this setting it gets no update notice.

```python
_constants.PACKAGE_INDEX_URL = "https://pkgs.example.com/simple"
```

### Upgrade

`pdl upgrade` upgrades only `PACKAGE_NAME`, using the user's pip configuration. To move users
to a newer pydatalake, raise the minimum version in the site package's dependencies.

To run more commands after a successful upgrade, append to `post_upgrade_steps` in
`pydatalake_site/cli.py`. Each runs as `pdl <subcommand>` in a fresh interpreter. A step
added in a release first runs on the upgrade after it.

```python
from pydatalake.cli.maintenance import upgrade

upgrade.post_upgrade_steps.append(
    ("Refreshing ACME tools...", "acme-refresh", "refresh failed. Run `pdl acme-refresh`.")
)
```

A step is stopped after 30 seconds. To allow more, add the number of seconds as a fourth item.

### Team presets and sensitive UDFs

Both are read from environment variables, so set a default before importing anything else
from pydatalake:

```python
import os
from pathlib import Path

os.environ.setdefault("PYDATALAKE_TEAMS_FILE", str(Path(__file__).with_name("teams.toml")))
os.environ.setdefault("PYDATALAKE_SENSITIVE_UDFS", "acme_decrypt")
```

See [Sensitive data and AI agents](backends.md#sensitive-data-and-ai-agents) for what the
second one does.

Presets are loaded when `_constants` is first imported, and a preset that leaves out a
value takes the default from `_constants`. After setting those defaults, reload the presets:

```python
_constants.reload_team_presets()
```

### Credential helper

`pydatalake.auth.credential_refresher` is called when AWS credentials are missing or expired,
before pydatalake gives up. Use it to run a corporate login helper.

```python
import pydatalake.auth


def refresh(*, aws_profile, aws_account_id, aws_role, force, **_):
    ...  # obtain credentials for this profile


pydatalake.auth.credential_refresher = refresh
```

It is called with keyword arguments. `aws_account_id` and `aws_role` may be `None`. `force`
is `True` when a refresh is requested even though the credentials look valid. Accept `**_`
so that arguments added later do not break it.

To run the helper on every call to `validate_credentials` instead, set
`pydatalake.auth.credential_validator`. It takes the same keyword arguments and replaces the
check: `validate_credentials` calls it and returns, without probing AWS before or after. If
both are set, the refresher is ignored.

```python
def validate(*, aws_profile, aws_account_id, aws_role, force, **_):
    ...  # obtain credentials for this account and role, every time


pydatalake.auth.credential_validator = validate
```

The backends re-raise its errors as `AuthenticationError`. The CLI reports
`AuthenticationError`, `BinaryNotFoundError` and `subprocess.CalledProcessError` cleanly, so
raise one of those for a failure the user can act on. The Athena backend still probes AWS
before each query and validates only when that probe fails; `pdl status` and `pdl ping`
report what the probe finds.

The `default` profile normally means boto3's credential chain (environment variables,
`AWS_PROFILE`). If the helper writes the `default` profile and nothing else should be used,
set `_constants.DEFAULT_PROFILE_USES_CREDENTIAL_CHAIN = False`.

### Query checks

Functions in `pydatalake._site.query_validators` run on every query, after the built-in
checks. Raise `QueryRefusedError` (or a subclass) to refuse the query.

```python
from pydatalake import _site
from pydatalake.exceptions import QueryRefusedError


def check_access(query, dialect, fetcher):
    if touches_restricted_data(query, dialect):
        raise QueryRefusedError("This query reads restricted data.")


_site.query_validators.append(check_access)
```

- `dialect` is the SQL dialect the query is written in.
- `fetcher` is the `DataFetcher` or `DataModifier` running it, or `None` for
  `%%pdl_remote_sql`.
- The checks apply to the library, the `pdl query` command and the notebook magics. They do
  not apply to `read_parquet`, which reads S3 files directly.
- Any exception refuses the query, but only a `QueryRefusedError` is shown to the user as
  written. Pass `findings=...` to include details in `pdl query --format json` error output.

### Fetcher options

To let users switch a check on or off per `DataFetcher`, register the option and its default
in `pydatalake._site.fetcher_options`. `DataFetcher` and `DataModifier` then accept it as a
keyword argument, and a query check reads it from `fetcher.site_options`.

```python
_site.fetcher_options["check_access"] = True


def check_access(query, dialect, fetcher):
    if fetcher is not None and not fetcher.site_options["check_access"]:
        return
    ...
```

```python
DataFetcher(check_access=False)
```

Register options in `pydatalake_site`, not `pydatalake_site.cli`, so they exist outside the
CLI too. An option cannot share a name with an existing `DataFetcher` parameter.

### Warnings in the CLI

The CLI silences warnings. To have `pdl query`, `pdl table` and `pdl describe` print a
warning category, add it to `pydatalake._site.surfaced_warnings`.

```python
class RestrictedDataWarning(UserWarning): ...


_site.surfaced_warnings.append(RestrictedDataWarning)
```

### Direct S3 reads

Functions in `pydatalake._site.direct_read_hooks` are called as `hook(table, backend)`
before the DuckDB backend runs a query that reads a catalog table's files straight from S3,
once for each such table. Use it to warn or log. An exception from the hook stops the query.

```python
class DirectReadWarning(UserWarning): ...


def warn_direct_read(table, backend):
    warnings.warn(DirectReadWarning(f"{table} is read directly from S3"))


_site.direct_read_hooks.append(warn_direct_read)
_site.surfaced_warnings.append(DirectReadWarning)
```

### Cluster ranking

`pydatalake._site.cluster_rank(cluster)` returns an int; lower is preferred. It orders the
clusters offered at login, and a cluster that is not running is never replaced by a running
one with a higher rank. `cluster` has `cluster_id`, `name`, `state` and `data_security_mode`.

```python
_site.cluster_rank = lambda cluster: 0 if cluster.data_security_mode == "USER_ISOLATION" else 1
```

To add a column to the cluster table shown at login, map its header to a function that
returns the cell text (Rich markup):

```python
_site.cluster_columns["Access mode"] = lambda cluster: cluster.data_security_mode or "-"
```

### Cluster query code

Functions in `pydatalake._site.cluster_query_builders` replace the code that runs a query on
a cluster for the `sparkremote` backend. Each is called as `build(sql, max_rows)` and returns
Python source, or `None` to leave the query to the next builder or the default.

```python
def bind_token(sql, max_rows):
    if ":token" not in sql:
        return None
    # get_token is defined on the cluster.
    return (
        "_df = spark.sql(_sql, args={'token': get_token()})\n"
        f"_pdf = _df.limit({max_rows}).toPandas()\n"
    )


_site.cluster_query_builders.append(bind_token)
```

The source runs at the top level of the cluster's Python session. It must:

- read the query from the variable `_sql`; do not paste `sql` into the source
- leave a pandas DataFrame of at most `max_rows` rows in `_pdf`
- print nothing that starts with `ROWS:`

### Before a cluster query

Functions in `pydatalake._site.cluster_query_preparers` are called as
`prepare(sql, executor)` before each `sparkremote` query. To start something the query
needs, call `executor.ensure_context_setup(code, language)`; `language` is `"python"`
(default) or `"scala"`. The code runs once per execution context, and again whenever a new
context is created.

```python
def start_session(sql, executor):
    if "acme_fn(" in sql:
        executor.ensure_context_setup("import com.acme.Session\nSession.start()", "scala")


_site.cluster_query_preparers.append(start_session)
```

An exception from a preparer, or from the setup code it runs, stops the query. Setup that
fails while a context is being recreated mid-query is only logged; the next query runs it
again and raises the error. The `%%pdl_remote_sql` magic does not use builders or preparers.

### CLI commands

In `pydatalake_site/cli.py`, register commands on the pydatalake Typer app. A command or
command group with the name of a built-in command replaces it.

```python
import typer

from pydatalake.cli import app, console


@app.command()
def teams() -> None:
    """List ACME teams."""
    console.print("...")


discovery = typer.Typer(help="Search the ACME data catalog.")
app.add_typer(discovery, name="discovery")
```

### Help links and messages

The docs and support links at the bottom of `pdl --help`:

```python
from pydatalake import _constants

_constants.DOCS_URL = "https://docs.acme.example/pydatalake"
_constants.SUPPORT_URL = "#acme-data-help"
```

Two messages can be reworded for your deployment:

```python
# Appended to every Google sign-in error.
_constants.GOOGLE_AUTH_HELP = "Run `acme-google login` to sign in."
# Shown when S3 refuses the DuckDB backend's direct read of a catalog table.
_constants.DIRECT_S3_DENIED_MESSAGE = "Access denied. Use backend='athena' for lake tables."
```

CLI messages call a login preset a "preset" and point at `login --preset` and `pdl presets`.
If your users know presets by another name, set it. `--team` and `pdl teams` are always
accepted, so `"team"` is the other value that makes sense. `pdl --help` still lists
`presets` and hides `teams`; register your own `teams` command to list it.

```python
_constants.PRESET_NAME = "team"
```

"Install this extra" hints name `PACKAGE_NAME`, so the package must offer the same extras
as pydatalake (`athena`, `duckdb`, `dbx`, `bigquery`, `local`).

### Agent skills

`pdl` keeps agent skills up to date in the Claude Code and Cursor folders. A site module can
replace a skill's source directory or add skills, per tool:

```python
from pathlib import Path

from pydatalake import _skill_sync

SKILLS = Path(__file__).parent / "skills"

for tool_skills in _skill_sync.skills.values():  # keys: "Claude Code", "Cursor"
    tool_skills["pydatalake-cli"] = SKILLS / "pydatalake-cli"  # replace
    tool_skills["acme-catalog"] = SKILLS / "acme-catalog"  # add

_skill_sync.cursor_rule = SKILLS / "acme.mdc"  # optional
```

Set these in `pydatalake_site/cli.py`, since only the CLI syncs skills.

- Skills are re-synced when the version of the package named in `PACKAGE_NAME` changes. Set
  `PACKAGE_NAME` to the site package so a new site release refreshes them.
- A skill the site added stays installed after the site package is removed. Run
  `pdl uninstall-skills` first to remove it.

## What a site module can call

Besides pydatalake's public API, a site module can import the names below. Removing or
renaming one is a breaking change.

| Import from | Names | For |
|---|---|---|
| `pydatalake.cli` | `app`, `console`, `main` | The Typer app, the Rich console and the `pdl` entry point |
| `pydatalake.cli.auth.login` | `login`, `resolve_login_connection`, `check_databricks_cli`, `login_databricks`, `login_athena`, `print_config` | The `login` command and its steps, for a site's own `login` |
| `pydatalake.cli.maintenance.upgrade` | `InstallMethod`, `detect_install_method`, `run_post_upgrade_step` | A site's own `upgrade` |
| `pydatalake.cli.integrations.skills` | `uninstall_skills` | The `uninstall-skills` command |
| `pydatalake.cli._internal.helpers` | `handle_error`, `format_error`, `maybe_print_exception` | Reporting an error the way the built-in commands do |
| `pydatalake.cli._internal.connection_status` | `ConnectionStatus`, `ATHENA`, `save_status`, `mark_authenticated` | Recording what `pdl status` shows for a connection |
| `pydatalake.cli._internal.update_check` | `fetch_latest_version` | The newest version of `PACKAGE_NAME` on its index |
| `pydatalake.cli._internal.token_expiry` | `humanize` | Seconds as text, such as `1h 5m` |
| `pydatalake.dbx._config` | `update`, `replace_sections`, `get_athena_config`, `get_team`, `set_team`, `dump_toml` | Reading and writing `~/.pydatalake.toml` |
| `pydatalake._constants` | `TeamPreset`, `TEAM_PRESETS` and the defaults listed below | The loaded presets and the current defaults |
| `pydatalake._skill_sync` | `ScopeStr` | The type of a skill scope option |
| `pydatalake._lazy` | `lazy_import` | Deferring an import until first use |
| `pydatalake.sql._env` | `is_databricks` | Whether the code is running on Databricks |

The defaults are `DEFAULT_DBX_HOST`, `DEFAULT_DBX_PROFILE`, `DEFAULT_DBX_SERVER_HOSTNAME`,
`DEFAULT_DBX_HTTP_PATH`, `DEFAULT_DATABASE`, `DEFAULT_DATA_SOURCE`, `DEFAULT_WORKGROUP`,
`DEFAULT_REGION`, `DEFAULT_AWS_PROFILE`, `DEFAULT_AWS_ACCOUNT_ID`, `DEFAULT_AWS_ROLE`,
`DEFAULT_BIGQUERY_PROJECT` and `DEFAULT_BIGQUERY_DATASET`.

Do not import a `pydatalake.cli` module at the top of `pydatalake_site/__init__.py` or of a
module it imports: `import pydatalake` would then load the CLI.
