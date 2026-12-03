"""CLI command for checking backend connectivity status."""

import json
import sys
from typing import Annotated

import typer

from pydatalake.cli import app, console
from pydatalake.cli._internal.connection_status import (
    ConnectionStatus,
    load_statuses,
    print_info_footer,
    print_status_panel,
    status_payload,
)


@app.command(rich_help_panel="Diagnostics")
def status(
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: table or json"),
    ] = "table",
) -> None:
    """Check backend connectivity status."""
    statuses = load_statuses()
    if output_format == "json":
        sys.stdout.write(json.dumps(status_payload(statuses), indent=2) + "\n")
    else:
        print_status_panel(console, force=True)
        print_info_footer(console)

    if any(s == ConnectionStatus.failed for s in statuses.values()):
        raise typer.Exit(1)
