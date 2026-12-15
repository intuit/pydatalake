"""CLI command to list available login presets."""

from rich.table import Table

from pydatalake import _constants
from pydatalake._constants import TEAM_PRESETS, TEAMS_FILE_ENV_VAR, _teams_file
from pydatalake.cli import app, console

_EMPTY_HELP = """\
No presets are defined.

A preset bundles one team's Databricks workspace and AWS account so members can
run [bold]pydatalake login --{word} <name>[/bold] with no prompts. None ship with
pydatalake, since those values are specific to your deployment.

Create [bold]{path}[/bold] (or point [bold]{env_var}[/bold] at a shared copy):

  [dim]\\[my-team.databricks][/dim]
  [dim]host = "https://example.cloud.databricks.com"[/dim]
  [dim]profile = "pydatalake"[/dim]
  [dim]http_path = "/sql/1.0/warehouses/abc123"[/dim]

  [dim]\\[my-team.aws][/dim]
  [dim]account_id = "000000000000"[/dim]
  [dim]role = "my_analyst_role"[/dim]

Both sub-tables are optional -- omit [dim]\\[my-team.aws][/dim] for a
Databricks-only team. Without a preset, plain [bold]pydatalake login[/bold]
configures the same things interactively."""


@app.command(name="presets", rich_help_panel="Auth & Setup")
def presets() -> None:
    """List available presets for use with ``pydatalake login --preset``. (alias: teams)"""
    word = _constants.PRESET_NAME
    if not TEAM_PRESETS:
        help_text = _EMPTY_HELP.format(path=_teams_file(), env_var=TEAMS_FILE_ENV_VAR, word=word)
        console.print(f"\n{help_text}\n")
        return

    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column(style="bold cyan")
    table.add_column()

    for name, preset in sorted(TEAM_PRESETS.items()):
        if preset.has_databricks and preset.has_aws:
            details = f"Databricks + AWS {preset.aws_account_id}"
        elif preset.has_databricks:
            details = "Databricks-only"
        elif preset.has_aws:
            details = f"AWS {preset.aws_account_id}"
        else:
            details = "not configured"
        table.add_row(name, details)

    console.print(f"\n[bold]Available {word}s[/]  [dim]({_teams_file()})[/dim]\n")
    console.print(table)
    console.print(f"\n[dim]Use:[/dim] pydatalake login --{word} [bold cyan]<name>[/bold cyan]\n")


@app.command(name="teams", hidden=True)
def teams() -> None:
    """Alias for presets."""
    presets()
