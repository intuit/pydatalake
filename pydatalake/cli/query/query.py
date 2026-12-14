"""CLI command for running ad-hoc SQL queries.

Exposes ``pydatalake query`` which sends a SQL string (or file) to the
configured backend and prints the result as CSV, TSV, JSON, Parquet, a Google Sheet,
or a plain table.
"""

import json
import sys
import time
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

import typer
from rich.box import SIMPLE_HEAD
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from pydatalake._constants import DEFAULT_DATABASE
from pydatalake._lazy import lazy_import
from pydatalake.cli import app, console
from pydatalake.cli._internal.helpers import (
    build_fetcher_kwargs,
    handle_error,
    status_from_logs,
    surfaced_warnings,
    validate_backend_config,
)

DataFetcher = lazy_import("pydatalake.core._fetcher", "DataFetcher")
to_pandas = lazy_import("pydatalake.core._dataframe", "to_pandas")
to_gsheet = lazy_import("pydatalake.gsheet", "to_gsheet")

OutputFormat = Literal["auto", "csv", "gsheet", "json", "parquet", "table", "tsv"]
_OUTPUT_FORMAT_HELP = "Output format (auto, csv, gsheet, json, parquet, table, tsv)"

if TYPE_CHECKING:
    import pandas

warnings.filterwarnings("ignore")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_MAX_CELL_WIDTH = 50
_MAX_COLUMNS = 8
_MIN_COL_WIDTH = 12


def _render_gsheet_success(url: str) -> None:
    """Render a success message while keeping the raw URL on stdout."""
    console.print(
        Panel.fit(
            f"[bold green]Google Sheet created[/]\n[link={url}]{url}[/link]\n"
            "[dim]Raw URL written to stdout for piping and redirects.[/]",
            title="Google Sheets",
            border_style="green",
        )
    )


def _render_table(df: "pandas.DataFrame") -> None:
    """Render a pandas DataFrame as a Rich table to stdout."""
    import pandas

    columns = list(df.columns)
    hidden = max(0, len(columns) - _MAX_COLUMNS)
    visible = columns[:_MAX_COLUMNS]

    caption = f"{len(df)} rows"
    if hidden:
        caption += f" | {hidden} more column(s) hidden, use --format csv to see all"

    stdout_console = Console()  # stdout; parent console uses stderr
    table = Table(box=SIMPLE_HEAD, caption=caption, show_lines=False)

    for col in visible:
        is_numeric = pandas.api.types.is_numeric_dtype(df[col])
        table.add_column(
            col,
            justify="right" if is_numeric else "left",
            min_width=_MIN_COL_WIDTH,
            overflow="ellipsis",
            no_wrap=True,
        )

    for _, row in df.iterrows():
        cells: list[str] = []
        for col in visible:
            val = row[col]
            if isinstance(val, float):
                cell = f"{val:.4f}"
            else:
                cell = str(val)
            if len(cell) > _MAX_CELL_WIDTH:
                cell = cell[: _MAX_CELL_WIDTH - 1] + "\u2026"
            cells.append(cell)
        table.add_row(*cells)

    stdout_console.print(table)


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------


@app.command(rich_help_panel="execution")
def query(
    sql: Annotated[str | None, typer.Argument(help="SQL query string")] = None,
    file: Annotated[str | None, typer.Option("-f", "--file", help="Read SQL from file")] = None,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help=_OUTPUT_FORMAT_HELP),
    ] = "auto",
    output_file: Annotated[
        str | None,
        typer.Option("-o", "--output", help="Output file path (required for parquet)"),
    ] = None,
    limit: Annotated[int, typer.Option(help="Max rows returned (0 for no limit)")] = 100,
    database: Annotated[
        str, typer.Option("-d", "--database", help="Database/schema")
    ] = DEFAULT_DATABASE,
    sql_dialect: Annotated[
        str | None, typer.Option("--sql-dialect", help="SQL dialect for transpilation")
    ] = None,
    backend_name: Annotated[
        str,
        typer.Option(
            "-b",
            "--backend",
            help="Backend: sqlwarehouse, sparkremote, athena, duckdb, or bigquery",
        ),
    ] = "sqlwarehouse",
    workgroup: Annotated[str | None, typer.Option(help="Athena workgroup")] = None,
    aws_profile: Annotated[str | None, typer.Option(help="AWS profile name")] = None,
    region: Annotated[str | None, typer.Option(help="AWS region")] = None,
    data_source: Annotated[str | None, typer.Option(help="Athena data source")] = None,
    no_cache: Annotated[bool, typer.Option("--no-cache", help="Bypass all caches")] = False,
    time_: Annotated[bool, typer.Option("--time", help="Print execution time to stderr")] = False,
    explain: Annotated[
        bool, typer.Option("--explain", help="Show query execution plan instead of running")
    ] = False,
    timeout: Annotated[
        int | None,
        typer.Option(
            "--timeout",
            help="Query timeout in seconds. Only supported with the sparkremote backend.",
        ),
    ] = None,
) -> None:
    """Run a SQL query via Databricks or Athena and print results."""
    is_json = output_format == "json"

    if explain and output_format == "parquet":
        console.print("[bold red]Error:[/] --explain cannot be used with --format parquet.")
        raise typer.Exit(1)
    if output_format == "gsheet" and output_file:
        console.print("[bold red]Error:[/] --output / -o cannot be used with gsheet format.")
        raise typer.Exit(1)

    # --- Resolve SQL source (positional arg XOR --file XOR stdin) ---------
    if sql is not None and file is not None:
        console.print("[bold red]Error:[/] provide either a SQL string or --file, not both.")
        raise typer.Exit(1)

    if file:
        sql_path = Path(file)
        if not sql_path.is_file():
            console.print(f"[bold red]Error:[/] file not found: {file}")
            raise typer.Exit(1)
        sql_text = sql_path.read_text()
    elif sql == "-":
        sql_text = sys.stdin.read()
        if not sql_text.strip():
            console.print("[bold red]Error:[/] no SQL received on stdin.")
            raise typer.Exit(1)
    elif sql:
        sql_text = sql
    else:
        console.print("[bold red]Error:[/] provide a SQL query string, --file, or - for stdin.")
        raise typer.Exit(1)

    if explain:
        from pydatalake.exceptions import MutationNotAllowedError
        from pydatalake.sql._validate import validate_read_only

        try:
            validate_read_only(sql_text)
        except MutationNotAllowedError:
            console.print("[bold red]Error:[/] --explain cannot be used with DDL/DML statements.")
            raise typer.Exit(1) from None
        sql_text = f"EXPLAIN {sql_text}"

    # --- Validate backend-specific config ---------------------------------
    validate_backend_config(backend_name)

    if timeout is not None and backend_name != "sparkremote":
        console.print(
            f"[bold red]Error:[/] --timeout is only supported with the sparkremote "
            f"backend (got '{backend_name}')."
        )
        raise typer.Exit(1)

    effective_limit = None if explain else (limit if limit != 0 else None)

    # --- Build DataFetcher kwargs (only non-None overrides) ---------------
    fetcher_kwargs = build_fetcher_kwargs(
        backend_name,
        database,
        sql_dialect,
        fallback_backend=None,
        no_cache=no_cache,
        workgroup=workgroup,
        aws_profile=aws_profile,
        region=region,
        data_source=data_source,
    )

    # --- Execute query ----------------------------------------------------
    fetcher = None
    start = time.monotonic()
    try:
        with surfaced_warnings(console), status_from_logs(console, "Initializing…"):
            fetcher = DataFetcher(**fetcher_kwargs)
            sql_kwargs = {"timeout_seconds": timeout} if timeout is not None else {}
            result = fetcher.sql(sql_text, limit=effective_limit, **sql_kwargs)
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

    # --- Parquet: narwhals → Arrow directly (skip pandas roundtrip) -------
    if output_format == "parquet":
        if not output_file:
            console.print("[bold red]Error:[/] --output / -o is required for parquet format.")
            raise typer.Exit(1)
        import pyarrow.parquet as pq

        arrow_table = (
            result.collect().to_arrow() if hasattr(result, "collect") else result.to_arrow()
        )
        pq.write_table(arrow_table, output_file)
        console.print(f"[green]✓[/] {arrow_table.num_rows} rows written to {output_file}")
        if time_:
            console.print(f"[dim]{elapsed_ms}ms[/dim]")
        return

    if output_format == "gsheet":
        title = f"pydatalake query {time.strftime('%Y-%m-%d %H%M%S')}"
        try:
            url = to_gsheet(result, title=title)
        except Exception as exc:
            handle_error(
                exc,
                is_json=is_json,
                backend_name=fetcher.last_backend_name,
                fallback_name=backend_name,
            )
        _render_gsheet_success(url)
        sys.stdout.write(f"{url}\n")
        if time_:
            console.print(f"[dim]{elapsed_ms}ms[/dim]")
        return

    # --- All other formats need pandas ------------------------------------
    df = to_pandas(result)

    if output_format == "table":
        _render_table(df)
        if time_:
            console.print(f"[dim]{elapsed_ms}ms[/dim]")
        return

    if output_format == "csv":
        content = df.to_csv(index=False)
    elif output_format == "tsv":
        content = df.to_csv(sep="\t", index=False)
    else:  # json
        envelope: dict[str, object] = {
            "status": "SUCCESS",
            "columns": list(df.columns),
            # A missing value would serialise as the non-standard JSON token ``NaN``.
            "rows": df.astype(object).where(df.notna(), None).to_dict(orient="records"),
            "row_count": len(df),
            "backend": fetcher.last_backend_name,
            "execution_time_ms": elapsed_ms,
            "cache_hit": fetcher.last_cache_hit,
        }
        content = json.dumps(envelope, indent=2, default=str)

    if output_file:
        Path(output_file).write_text(content)
        console.print(f"[green]✓[/] {len(df)} rows written to {output_file}")
    else:
        sys.stdout.write(content)
        if not is_json:
            console.print(f"[dim]{len(df)} rows[/]")

    if time_ and not is_json:
        console.print(f"[dim]{elapsed_ms}ms[/dim]")


@app.command(rich_help_panel="execution")
def table(
    table_name: Annotated[str, typer.Argument(help="Table name (schema.table or table)")],
    limit: Annotated[int, typer.Option("-n", "--limit", help="Max rows returned")] = 10,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help=_OUTPUT_FORMAT_HELP),
    ] = "auto",
    backend_name: Annotated[
        str,
        typer.Option(
            "-b",
            "--backend",
            help="Backend: sqlwarehouse, sparkremote, athena, duckdb, or bigquery",
        ),
    ] = "sqlwarehouse",
    no_cache: Annotated[bool, typer.Option("--no-cache", help="Bypass all caches")] = False,
    time_: Annotated[bool, typer.Option("--time", help="Print execution time to stderr")] = False,
    explain: Annotated[
        bool, typer.Option("--explain", help="Show query execution plan instead of running")
    ] = False,
) -> None:
    """Preview a table by running SELECT * FROM <table> LIMIT <n>."""
    query(
        sql=f"SELECT * FROM {table_name}",
        file=None,
        output_format=output_format,
        output_file=None,
        limit=limit,
        database=DEFAULT_DATABASE,
        sql_dialect=None,
        backend_name=backend_name,
        workgroup=None,
        aws_profile=None,
        region=None,
        data_source=None,
        no_cache=no_cache,
        time_=time_,
        explain=explain,
    )


@app.command(rich_help_panel="execution")
def describe(
    table_name: Annotated[str, typer.Argument(help="Fully-qualified table name (schema.table)")],
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help=_OUTPUT_FORMAT_HELP),
    ] = "auto",
    output_file: Annotated[
        str | None,
        typer.Option("-o", "--output", help="Output file path (required for parquet)"),
    ] = None,
    backend_name: Annotated[
        str,
        typer.Option(
            "-b",
            "--backend",
            help="Backend: sqlwarehouse, sparkremote, athena, duckdb, or bigquery",
        ),
    ] = "sqlwarehouse",
    time_: Annotated[bool, typer.Option("--time", help="Print execution time to stderr")] = False,
) -> None:
    """Show the schema of a table (DESCRIBE <table>)."""
    import re

    if not re.fullmatch(r"[\w]+(\.[\w]+)+", table_name):
        console.print(
            "[bold red]Error:[/] invalid table name — expected schema.table or catalog.schema.table"
        )
        raise typer.Exit(1)
    query(
        sql=f"DESCRIBE {table_name}",
        file=None,
        output_format=output_format,
        output_file=output_file,
        limit=0,
        database=DEFAULT_DATABASE,
        sql_dialect=None,
        backend_name=backend_name,
        workgroup=None,
        aws_profile=None,
        region=None,
        data_source=None,
        no_cache=False,
        time_=time_,
        explain=False,
    )


@app.command(name="q", hidden=True)
def q(
    sql: Annotated[str | None, typer.Argument(help="SQL query string")] = None,
    file: Annotated[str | None, typer.Option("-f", "--file", help="Read SQL from file")] = None,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help=_OUTPUT_FORMAT_HELP),
    ] = "auto",
    output_file: Annotated[
        str | None,
        typer.Option("-o", "--output", help="Output file path (required for parquet)"),
    ] = None,
    limit: Annotated[int, typer.Option(help="Max rows returned (0 for no limit)")] = 100,
    database: Annotated[
        str, typer.Option("-d", "--database", help="Database/schema")
    ] = DEFAULT_DATABASE,
    sql_dialect: Annotated[
        str | None, typer.Option("--sql-dialect", help="SQL dialect for transpilation")
    ] = None,
    backend_name: Annotated[
        str,
        typer.Option(
            "-b",
            "--backend",
            help="Backend: sqlwarehouse, sparkremote, athena, duckdb, or bigquery",
        ),
    ] = "sqlwarehouse",
    workgroup: Annotated[str | None, typer.Option(help="Athena workgroup")] = None,
    aws_profile: Annotated[str | None, typer.Option(help="AWS profile name")] = None,
    region: Annotated[str | None, typer.Option(help="AWS region")] = None,
    data_source: Annotated[str | None, typer.Option(help="Athena data source")] = None,
    no_cache: Annotated[bool, typer.Option("--no-cache", help="Bypass all caches")] = False,
    time_: Annotated[bool, typer.Option("--time", help="Print execution time to stderr")] = False,
    explain: Annotated[
        bool, typer.Option("--explain", help="Show query execution plan instead of running")
    ] = False,
    timeout: Annotated[
        int | None,
        typer.Option(
            "--timeout",
            help="Query timeout in seconds. Only supported with the sparkremote backend.",
        ),
    ] = None,
) -> None:
    """Run a SQL query (alias for 'query')."""
    query(
        sql=sql,
        file=file,
        output_format=output_format,
        output_file=output_file,
        limit=limit,
        database=database,
        sql_dialect=sql_dialect,
        backend_name=backend_name,
        workgroup=workgroup,
        aws_profile=aws_profile,
        region=region,
        data_source=data_source,
        no_cache=no_cache,
        time_=time_,
        explain=explain,
        timeout=timeout,
    )
