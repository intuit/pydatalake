"""CLI command for checking backend connectivity status."""

import json
import sys
from contextlib import nullcontext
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
from pydatalake.cli._internal.live_status import probe_connections
from pydatalake.dbx._config import load_config


@app.command(rich_help_panel="Diagnostics")
def status(
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: table or json"),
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
    unreachable with --live).
    """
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
