"""CLI command for listing tables within a database (BigQuery only)."""

import json
import sys
import time
import warnings
from typing import Annotated, Literal

import typer
from rich.box import SIMPLE_HEAD
from rich.console import Console
from rich.table import Table

from pydatalake._constants import DEFAULT_DATABASE
from pydatalake._lazy import lazy_import
from pydatalake.cli import app, console
from pydatalake.cli._internal.helpers import (
    build_fetcher_kwargs,
    handle_error,
    status_from_logs,
    validate_backend_config,
)

DataFetcher = lazy_import("pydatalake.core._fetcher", "DataFetcher")

ListTablesFormat = Literal["auto", "csv", "json", "table"]
ListBackend = Literal["bigquery", "sqlwarehouse", "athena", "sparkremote", "duckdb"]

warnings.filterwarnings("ignore")


@app.command(name="ls-tables", rich_help_panel="execution")
def list_tables(
    dataset: Annotated[
        str, typer.Argument(help="Database/dataset to list tables from (BigQuery dataset)")
    ],
    output_format: Annotated[
        ListTablesFormat,
        typer.Option("--format", help="Output format (auto, csv, json, table)"),
    ] = "auto",
    backend_name: Annotated[
        ListBackend,
        typer.Option(
            "-b",
            "--backend",
            help="Backend (only BigQuery today): bigquery",
        ),
    ] = "bigquery",
) -> None:
    """List table names within a database — BigQuery backend only.

    Only the ``bigquery`` backend supports this today; the
    ``dataset`` argument is a BigQuery dataset. Other backends raise an error.
    """
    is_json = output_format == "json"
    validate_backend_config(backend_name)

    fetcher_kwargs = build_fetcher_kwargs(
        backend_name,
        DEFAULT_DATABASE,
        None,
        fallback_backend=None,
    )

    fetcher = None
    start = time.monotonic()
    try:
        with status_from_logs(console, "Initializing..."):
            fetcher = DataFetcher(**fetcher_kwargs)
            result = fetcher.list_tables(dataset)
    except Exception as exc:
        handle_error(
            exc,
            is_json=is_json,
            backend_name=fetcher.last_backend_name if fetcher is not None else None,
            fallback_name=backend_name,
        )
    elapsed_ms = round((time.monotonic() - start) * 1000)

    if output_format == "auto":
        output_format = "table" if sys.stdout.isatty() else "csv"

    if output_format == "json":
        envelope: dict[str, object] = {
            "status": "SUCCESS",
            "database": dataset,
            "tables": result,
            "table_count": len(result),
            "backend": fetcher.last_backend_name,
            "execution_time_ms": elapsed_ms,
        }
        sys.stdout.write(json.dumps(envelope, indent=2))
    elif output_format == "csv":
        for table_name in result:
            sys.stdout.write(f"{table_name}\n")
    else:
        stdout_console = Console()
        rich_table = Table(box=SIMPLE_HEAD, caption=f"{len(result)} tables", show_lines=False)
        rich_table.add_column("Table", justify="left", min_width=20)
        for table_name in result:
            rich_table.add_row(table_name)
        stdout_console.print(rich_table)


@app.command(name="list-tables", hidden=True)
def ls_tables(
    dataset: Annotated[
        str, typer.Argument(help="Database/dataset to list tables from (BigQuery dataset)")
    ],
    output_format: Annotated[
        ListTablesFormat,
        typer.Option("--format", help="Output format (auto, csv, json, table)"),
    ] = "auto",
    backend_name: Annotated[
        ListBackend,
        typer.Option(
            "-b",
            "--backend",
            help="Backend (only BigQuery today): bigquery",
        ),
    ] = "bigquery",
) -> None:
    """List tables within a database (alias for 'ls-tables')."""
    list_tables(dataset=dataset, output_format=output_format, backend_name=backend_name)
