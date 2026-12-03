"""Conversion commands for pydatalake CLI."""

import sys
from typing import Annotated

import typer

from pydatalake.cli import app, console
from pydatalake.dbx._convert import dbx_to_local, local_to_dbx


@app.command(name="to-dbx", rich_help_panel="Conversion")
def to_dbx(
    source: Annotated[str, typer.Argument(help="Source .py file")],
    output: Annotated[
        str | None, typer.Option("-o", "--output", help="Output path (default: stdout)")
    ] = None,
) -> None:
    """Convert local script to Databricks notebook."""
    result = local_to_dbx(source, dest=output)
    if not output:
        sys.stdout.write(result)
    else:
        console.print(f"[green]✓[/] Wrote {output}")


@app.command(name="to-local", rich_help_panel="Conversion")
def to_local(
    source: Annotated[str, typer.Argument(help="Source .py file")],
    output: Annotated[
        str | None, typer.Option("-o", "--output", help="Output path (default: stdout)")
    ] = None,
) -> None:
    """Convert Databricks notebook to local script."""
    result = dbx_to_local(source, dest=output)
    if not output:
        sys.stdout.write(result)
    else:
        console.print(f"[green]✓[/] Wrote {output}")
