"""CLI for pydatalake utilities."""

import logging

import typer
from rich.console import Console

from pydatalake import _site

app = typer.Typer(name="pydatalake", no_args_is_help=True, rich_markup_mode="rich")
console = Console(stderr=True)

DEBUG: bool = False


def _version_callback(value: bool) -> None:
    if value:
        from pydatalake.cli.maintenance.version import _print_version

        _print_version()
        raise typer.Exit()


@app.callback()
def _callback(
    debug: bool = typer.Option(
        False,
        "--debug",
        envvar="PYDATALAKE_DEBUG",
        help="Show full tracebacks and enable debug logging.",
    ),
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show the installed pydatalake version and exit.",
    ),
) -> None:
    """PyDataLake CLI — query Databricks and Athena from the terminal."""
    global DEBUG  # noqa: PLW0603
    DEBUG = debug
    if debug:
        logging.getLogger("pydatalake").setLevel(logging.DEBUG)


# Import submodules to register commands (side-effect imports)
from pydatalake.cli import (  # noqa: E402, F401
    auth,
    integrations,
    maintenance,
    query,
)


def main():
    import sys

    from pydatalake._skill_sync import _auto_scope, sync_skills
    from pydatalake.cli._internal.connection_status import (
        _is_help_invocation,
        print_info_footer,
        print_status_panel,
    )

    sync_skills(scope=_auto_scope())
    is_help = _is_help_invocation()
    _quiet = {"status", "ping", "version", "--version", "-V"}
    is_status_cmd = len(sys.argv) > 1 and sys.argv[1] in _quiet

    if is_help:
        print_status_panel(console, force=True)
        print_info_footer(console)

    try:
        app()
    except SystemExit:
        if not is_help and not is_status_cmd:
            print_status_panel(console)
        raise
    else:
        if not is_help and not is_status_cmd:
            print_status_panel(console)


# Must stay last: the site module may add or replace commands.
_site.load("cli")
