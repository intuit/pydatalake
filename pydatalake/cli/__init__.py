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

_VERSION_FLAGS = frozenset({"--version", "-V"})


def _command_name(args: list[str]) -> str:
    """Return the command a CLI invocation runs.

    Global options can come before the command (``pdl --debug status``), so the
    command is the first argument that is not an option. ``--version`` / ``-V``
    are eager and exit before any command runs, so when one comes first it is
    returned as the command.

    Parameters
    ----------
    args : list[str]
        The CLI arguments, without the program name (``sys.argv[1:]``).

    Returns
    -------
    str
        The command name, the version flag, or ``""`` when there is neither.
    """
    for arg in args:
        if arg in _VERSION_FLAGS or not arg.startswith("-"):
            return arg
    return ""


def main():
    import sys

    from pydatalake._skill_sync import _auto_scope, sync_skills
    from pydatalake.cli._internal.connection_status import (
        _is_help_invocation,
        print_info_footer,
        print_status_panel,
    )
    from pydatalake.cli._internal.update_check import check_for_updates

    sync_skills(scope=_auto_scope())
    is_help = _is_help_invocation()
    command = _command_name(sys.argv[1:])
    is_status_cmd = command in {"status", "ping", "version", *_VERSION_FLAGS}

    if is_help:
        print_status_panel(console, force=True)
        print_info_footer(console)

    def after_command() -> None:
        if not is_help and not is_status_cmd:
            print_status_panel(console)
        if not is_status_cmd and command != "upgrade":
            check_for_updates(console)

    try:
        app()
    except SystemExit:
        after_command()
        raise
    else:
        after_command()


# Must stay last: the site module may add or replace commands.
_site.load("cli")
