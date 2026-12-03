"""CLI command to display the installed pydatalake version."""

from importlib.metadata import version as pkg_version

from rich.console import Console

from pydatalake._constants import PACKAGE_NAME
from pydatalake.cli import app, console


def _print_version() -> None:
    """Print the installed pydatalake version to stdout (for piping/capture)."""
    try:
        ver = pkg_version(PACKAGE_NAME)
    except Exception:
        console.print("[bold red]Error:[/] could not determine package version.")
        raise SystemExit(1) from None
    Console().print(ver)


@app.command(rich_help_panel="Maintenance")
def version() -> None:
    """Print the installed pydatalake version."""
    _print_version()
