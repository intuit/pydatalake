"""CLI command for listing table columns.

Exposes ``pydatalake columns`` which uses each backend's native metadata
query and prints column names (and optionally types) for a given table.
"""

import json
import sys
import time
import warnings
from typing import Annotated, Literal, cast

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

ColumnsFormat = Literal["auto", "csv", "json", "table"]

warnings.filterwarnings("ignore")


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------


@app.command(rich_help_panel="execution")
def columns(
    table: Annotated[str, typer.Argument(help="Fully-qualified table name (schema.table)")],
    output_format: Annotated[
        ColumnsFormat,
        typer.Option("--format", help="Output format (auto, csv, json, table)"),
    ] = "auto",
    types: Annotated[bool, typer.Option("--types", help="Include column data types")] = False,
    backend_name: Annotated[
        str,
        typer.Option(
            "-b",
            "--backend",
            help="Backend: sqlwarehouse, athena, sparkremote, duckdb, or bigquery",
        ),
    ] = "sqlwarehouse",
    database: Annotated[
        str, typer.Option("-d", "--database", help="Database/schema")
    ] = DEFAULT_DATABASE,
    sql_dialect: Annotated[
        str | None, typer.Option("--sql-dialect", help="SQL dialect for transpilation")
    ] = None,
    workgroup: Annotated[str | None, typer.Option(help="Athena workgroup")] = None,
    aws_profile: Annotated[str | None, typer.Option(help="AWS profile name")] = None,
    region: Annotated[str | None, typer.Option(help="AWS region")] = None,
    data_source: Annotated[str | None, typer.Option(help="Athena data source")] = None,
) -> None:
    """List column names (and optionally types) for a table."""
    is_json = output_format == "json"

    # --- Validate backend-specific config ---------------------------------
    validate_backend_config(backend_name)

    # --- Build DataFetcher kwargs -----------------------------------------
    fallback = "athena" if backend_name == "sqlwarehouse" else None
    fetcher_kwargs = build_fetcher_kwargs(
        backend_name,
        database,
        sql_dialect,
        fallback_backend=fallback,
        workgroup=workgroup,
        aws_profile=aws_profile,
        region=region,
        data_source=data_source,
    )

    # --- Fetch columns ----------------------------------------------------
    fetcher = None
    start = time.monotonic()
    try:
        with status_from_logs(console, "Initializing…"):
            fetcher = DataFetcher(**fetcher_kwargs)
            result = fetcher.columns(table, include_types=types)
    except Exception as exc:
        handle_error(
            exc,
            is_json=is_json,
            backend_name=fetcher.last_backend_name if fetcher is not None else None,
            fallback_name=backend_name,
        )
    elapsed_ms = round((time.monotonic() - start) * 1000)

    # --- Resolve auto format ----------------------------------------------
    if output_format == "auto":
        output_format = "table" if sys.stdout.isatty() else "csv"

    # --- Narrow the union once so individual branches stay clean -----------
    typed_cols: list[tuple[str, str]] | None = None
    name_cols: list[str] | None = None
    if types:
        typed_cols = cast(list[tuple[str, str]], result)
    else:
        name_cols = cast(list[str], result)

    # --- Render output ----------------------------------------------------
    if output_format == "json":
        col_list: object
        if typed_cols is not None:
            col_list = [{"name": n, "type": t} for n, t in typed_cols]
        else:
            col_list = name_cols
        envelope: dict[str, object] = {
            "status": "SUCCESS",
            "table": table,
            "columns": col_list,
            "column_count": len(result),
            "backend": fetcher.last_backend_name,
            "execution_time_ms": elapsed_ms,
        }
        sys.stdout.write(json.dumps(envelope, indent=2))

    elif output_format == "csv":
        if typed_cols is not None:
            for name, dtype in typed_cols:
                sys.stdout.write(f"{name},{dtype}\n")
        else:
            assert name_cols is not None
            for col_name in name_cols:
                sys.stdout.write(f"{col_name}\n")

    else:  # table
        stdout_console = Console()
        rich_table = Table(box=SIMPLE_HEAD, caption=f"{len(result)} columns", show_lines=False)
        rich_table.add_column("Column", justify="left", min_width=20)
        if typed_cols is not None:
            rich_table.add_column("Type", justify="left", min_width=12)
            for name, dtype in typed_cols:
                rich_table.add_row(name, dtype)
        else:
            assert name_cols is not None
            for col_name in name_cols:
                rich_table.add_row(col_name)
        stdout_console.print(rich_table)


@app.command(name="cols", hidden=True)
def cols(
    table: Annotated[str, typer.Argument(help="Fully-qualified table name (schema.table)")],
    output_format: Annotated[
        ColumnsFormat,
        typer.Option("--format", help="Output format (auto, csv, json, table)"),
    ] = "auto",
    types: Annotated[bool, typer.Option("--types", help="Include column data types")] = False,
    backend_name: Annotated[
        str,
        typer.Option(
            "-b",
            "--backend",
            help="Backend: sqlwarehouse, athena, sparkremote, duckdb, or bigquery",
        ),
    ] = "sqlwarehouse",
    database: Annotated[
        str, typer.Option("-d", "--database", help="Database/schema")
    ] = DEFAULT_DATABASE,
    sql_dialect: Annotated[
        str | None, typer.Option("--sql-dialect", help="SQL dialect for transpilation")
    ] = None,
    workgroup: Annotated[str | None, typer.Option(help="Athena workgroup")] = None,
    aws_profile: Annotated[str | None, typer.Option(help="AWS profile name")] = None,
    region: Annotated[str | None, typer.Option(help="AWS region")] = None,
    data_source: Annotated[str | None, typer.Option(help="Athena data source")] = None,
) -> None:
    """List table columns (alias for 'columns')."""
    columns(
        table=table,
        output_format=output_format,
        types=types,
        backend_name=backend_name,
        database=database,
        sql_dialect=sql_dialect,
        workgroup=workgroup,
        aws_profile=aws_profile,
        region=region,
        data_source=data_source,
    )
