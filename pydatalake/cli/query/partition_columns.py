"""CLI command for listing table partition columns."""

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
from pydatalake.cli._internal.connection_status import ATHENA, _is_configured
from pydatalake.cli._internal.helpers import (
    build_fetcher_kwargs,
    handle_error,
    status_from_logs,
    validate_backend_config,
)
from pydatalake.dbx._config import load_config

DataFetcher = lazy_import("pydatalake.core._fetcher", "DataFetcher")

PartitionColumnsFormat = Literal["auto", "csv", "json", "table"]
PartitionBackend = Literal["auto", "sqlwarehouse", "athena", "sparkremote", "duckdb", "bigquery"]

warnings.filterwarnings("ignore")


def _duckdb_metadata_available() -> bool:
    """Return True when DuckDB partition metadata path is likely usable."""
    try:
        import boto3  # noqa: F401
        import duckdb  # noqa: F401
    except ImportError:
        return False

    config = load_config()
    return _is_configured(config, ATHENA)


def _resolve_backend(backend_name: PartitionBackend) -> str:
    """Resolve auto backend to the fastest available metadata path."""
    if backend_name != "auto":
        return backend_name
    if _duckdb_metadata_available():
        return "duckdb"
    return "sqlwarehouse"


@app.command(name="part-cols", rich_help_panel="execution")
def partition_columns(
    table: Annotated[str, typer.Argument(help="Fully-qualified table name (schema.table)")],
    output_format: Annotated[
        PartitionColumnsFormat,
        typer.Option("--format", help="Output format (auto, csv, json, table)"),
    ] = "auto",
    backend_name: Annotated[
        PartitionBackend,
        typer.Option(
            "-b",
            "--backend",
            help="Backend: auto, sqlwarehouse, athena, sparkremote, duckdb, or bigquery",
        ),
    ] = "auto",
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
    """List partition column names for a table."""
    is_json = output_format == "json"
    resolved_backend = _resolve_backend(backend_name)
    validate_backend_config(resolved_backend)

    fallback_backend: str | None = None
    if resolved_backend == "sqlwarehouse":
        fallback_backend = "athena"
    elif resolved_backend == "duckdb":
        fallback_backend = "sqlwarehouse"

    fetcher_kwargs = build_fetcher_kwargs(
        resolved_backend,
        database,
        sql_dialect,
        fallback_backend=fallback_backend,
        workgroup=workgroup,
        aws_profile=aws_profile,
        region=region,
        data_source=data_source,
    )

    fetcher = None
    start = time.monotonic()
    try:
        with status_from_logs(console, "Initializing..."):
            fetcher = DataFetcher(**fetcher_kwargs)
            result = fetcher.partition_columns(table)
    except Exception as exc:
        handle_error(
            exc,
            is_json=is_json,
            backend_name=fetcher.last_backend_name if fetcher is not None else None,
            fallback_name=resolved_backend,
        )
    elapsed_ms = round((time.monotonic() - start) * 1000)

    if output_format == "auto":
        output_format = "table" if sys.stdout.isatty() else "csv"

    if output_format == "json":
        envelope: dict[str, object] = {
            "status": "SUCCESS",
            "table": table,
            "partition_columns": result,
            "partition_column_count": len(result),
            "backend": fetcher.last_backend_name,
            "execution_time_ms": elapsed_ms,
        }
        sys.stdout.write(json.dumps(envelope, indent=2))
    elif output_format == "csv":
        for col_name in result:
            sys.stdout.write(f"{col_name}\n")
    else:
        stdout_console = Console()
        rich_table = Table(
            box=SIMPLE_HEAD, caption=f"{len(result)} partition columns", show_lines=False
        )
        rich_table.add_column("Partition Column", justify="left", min_width=20)
        for col_name in result:
            rich_table.add_row(col_name)
        stdout_console.print(rich_table)


@app.command(name="partition-columns", hidden=True)
def part_cols(
    table: Annotated[str, typer.Argument(help="Fully-qualified table name (schema.table)")],
    output_format: Annotated[
        PartitionColumnsFormat,
        typer.Option("--format", help="Output format (auto, csv, json, table)"),
    ] = "auto",
    backend_name: Annotated[
        PartitionBackend,
        typer.Option(
            "-b",
            "--backend",
            help="Backend: auto, sqlwarehouse, athena, sparkremote, duckdb, or bigquery",
        ),
    ] = "auto",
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
    """List partition columns (alias for 'part-cols')."""
    partition_columns(
        table=table,
        output_format=output_format,
        backend_name=backend_name,
        database=database,
        sql_dialect=sql_dialect,
        workgroup=workgroup,
        aws_profile=aws_profile,
        region=region,
        data_source=data_source,
    )
