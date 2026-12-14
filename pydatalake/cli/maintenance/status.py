"""CLI command for checking backend connectivity status."""

import json
import sys
from contextlib import nullcontext
from datetime import datetime
from typing import Annotated

import typer

from pydatalake.cli import app, console
from pydatalake.cli._internal.connection_status import (
    load_statuses,
    overall_status,
    print_info_footer,
    print_status_panel,
    status_payload,
)
from pydatalake.cli._internal.helpers import format_error
from pydatalake.cli._internal.live_status import probe_connections
from pydatalake.cli._internal.swiftbar import (
    pdl_executable,
    render_swiftbar,
    render_swiftbar_error,
)
from pydatalake.dbx._config import load_config


@app.command(rich_help_panel="Diagnostics")
def status(
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: table, json, or swiftbar"),
    ] = "table",
    live: Annotated[
        bool,
        typer.Option(
            "--live",
            help="Probe each connection's credentials now instead of showing the "
            "last known status.",
        ),
    ] = False,
) -> None:
    """Check backend connectivity status.

    Exits 1 when any configured connection is not connected (failed, or
    unreachable with --live). ``--format swiftbar`` always checks live and
    always exits 0, since SwiftBar treats a non-zero exit as a plugin error.
    """
    if output_format == "swiftbar":
        _print_swiftbar()
        return

    probes = None
    if live:
        show_spinner = output_format != "json" and console.is_terminal
        with console.status("Checking connections…") if show_spinner else nullcontext():
            probes = probe_connections(load_config())
        statuses = {name: result.state for name, result in probes.items()}
    else:
        statuses = load_statuses()

    if output_format == "json":
        sys.stdout.write(json.dumps(status_payload(statuses, live=probes), indent=2) + "\n")
    else:
        print_status_panel(console, force=True, live=probes)
        print_info_footer(console)

    if overall_status(statuses) not in ("ok", "not_configured"):
        raise typer.Exit(1)


def _print_swiftbar() -> None:
    """Probe live and print the SwiftBar menu, or an error menu if probing fails."""
    checked_at = datetime.now()
    try:
        results = probe_connections(load_config())
        menu = render_swiftbar(results, pdl=pdl_executable(), checked_at=checked_at)
    except Exception as exc:  # noqa: BLE001 - SwiftBar needs a menu, not a traceback
        menu = render_swiftbar_error(format_error(exc), checked_at=checked_at)
    sys.stdout.write(menu)
