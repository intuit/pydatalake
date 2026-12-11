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

A user's own `~/.pydatalake.toml` and explicit arguments still take precedence.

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

### Credential helper

`pydatalake.auth.credential_refresher` is called when AWS credentials are missing or expired,
before pydatalake gives up. Use it to run a corporate login helper.

```python
import pydatalake.auth


def refresh(*, aws_profile, aws_account_id, aws_role, **_):
    ...  # obtain credentials for this profile


pydatalake.auth.credential_refresher = refresh
```

It is called with keyword arguments. `aws_account_id` and `aws_role` may be `None`. Accept
`**_` so that arguments added later do not break it.

### Query checks

Functions in `pydatalake._site.query_validators` run on every query, after the built-in
checks. Raise to refuse the query.

```python
from pydatalake import _site


def check_access(query, dialect, fetcher):
    if touches_restricted_data(query, dialect):
        raise PermissionError("This query reads restricted data.")


_site.query_validators.append(check_access)
```

- `dialect` is the SQL dialect the query is written in.
- `fetcher` is the `DataFetcher` or `DataModifier` running it, or `None` for
  `%%pdl_remote_sql`.
- The checks apply to the library, the `pdl query` command and the notebook magics. They do
  not apply to `read_parquet`, which reads S3 files directly.

### CLI commands

In `pydatalake_site/cli.py`, register commands on the pydatalake Typer app. A command with
the name of a built-in one replaces it.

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

### Help links

The docs and support links at the bottom of `pdl --help`:

```python
from pydatalake import _constants

_constants.DOCS_URL = "https://docs.acme.example/pydatalake"
_constants.SUPPORT_URL = "#acme-data-help"
```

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
