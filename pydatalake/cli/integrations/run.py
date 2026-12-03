"""CLI command for executing Python code on a Databricks cluster.

Exposes ``pydatalake run`` which executes a ``.py`` file, inline code string,
or stdin via the Databricks command execution API, streaming stdout/stderr back
to the terminal.
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import Annotated

import typer

from pydatalake.cli import app, console
from pydatalake.cli._internal.helpers import maybe_print_exception
from pydatalake.dbx._config import load_config
from pydatalake.dbx._convert import local_to_dbx
from pydatalake.dbx._remote_exec import run_with_fallback


def _fail(msg: str, *, is_json: bool, exit_code: int = 1) -> None:
    """Print an error (Rich or JSON) and exit."""
    if is_json:
        sys.stdout.write(
            json.dumps({"status": "FAILED", "error": msg, "exit_code": exit_code}, indent=2)
        )
    else:
        console.print(f"[bold red]Error:[/] {msg}")
    raise typer.Exit(exit_code)


@app.command(rich_help_panel="execution")
def run(
    file: Annotated[
        str | None, typer.Argument(help="Local .py file to execute (use '-' for stdin)")
    ] = None,
    code: Annotated[
        str | None, typer.Option("--code", help="Inline Python code to execute")
    ] = None,
    cluster_id: Annotated[
        str | None, typer.Option("-c", "--cluster-id", help="Databricks cluster ID")
    ] = None,
    host: Annotated[str | None, typer.Option(help="Databricks workspace URL")] = None,
    token: Annotated[str | None, typer.Option(help="Databricks access token")] = None,
    profile: Annotated[str | None, typer.Option(help="Databricks config profile")] = None,
    timeout: Annotated[int, typer.Option(help="Execution timeout in seconds")] = 600,
    convert: Annotated[
        bool, typer.Option(help="Apply local_to_dbx() conversion before sending")
    ] = False,
    output_format: Annotated[
        str, typer.Option("--format", help="Output format (text, json)")
    ] = "text",
) -> None:
    """Run Python code on a Databricks cluster.

    Accepts a file path, ``--code`` for inline strings, or ``-`` to read from
    stdin. The cluster ID is resolved in order: ``--cluster-id`` flag, the
    ``DATABRICKS_CLUSTER_ID`` environment variable, then
    ``~/.pydatalake.toml``.
    """
    is_json = output_format == "json"
    cfg = load_config()
    dbx = cfg.get("databricks", {})

    # --- Resolve cluster ID: flag > env var > config ----------------------
    resolved_cluster_id = (
        cluster_id or os.environ.get("DATABRICKS_CLUSTER_ID") or dbx.get("cluster_id")
    )
    if not resolved_cluster_id:
        _fail(
            "No cluster ID configured. Set with: pydatalake config -c <cluster-id>",
            is_json=is_json,
        )

    # --- Resolve profile: flag > config -----------------------------------
    resolved_profile = profile or dbx.get("profile")

    # --- Resolve code source: file XOR --code XOR stdin -------------------
    if file is not None and code is not None:
        _fail("Provide a file or --code, not both.", is_json=is_json)

    if code is not None:
        source_code = code
    elif file == "-":
        source_code = sys.stdin.read()
    elif file is not None:
        file_path = Path(file)
        if not file_path.is_file():
            _fail(f"File not found: {file}", is_json=is_json)
        source_code = local_to_dbx(file_path) if convert else file_path.read_text()
    else:
        _fail("Provide a file, --code, or pipe to stdin with '-'.", is_json=is_json)

    # --- Execute on cluster -----------------------------------------------
    start = time.monotonic()
    try:
        with console.status("[bold blue]Resolving cluster…[/]", spinner="dots") as status:
            result = run_with_fallback(
                source_code,
                resolved_cluster_id,
                host=host,
                token=token,
                profile=resolved_profile,
                timeout=timeout,
                on_cluster_resolved=lambda name, state: status.update(
                    f"[bold blue]Running on {name} ({state})…[/]"
                ),
                on_fallback=lambda orig, fb_id, fb_name: console.print(
                    f"[yellow]⚠ Cluster {orig} not running, "
                    f"falling back to {fb_name} ({fb_id})[/]"
                ),
            )
    except Exception as exc:
        maybe_print_exception()
        _fail(str(exc), is_json=is_json)
    elapsed = round(time.monotonic() - start, 1)

    # --- Output -----------------------------------------------------------
    if is_json:
        envelope = {
            "status": "SUCCESS" if result.exit_code == 0 else "FAILED",
            "stdout": result.stdout,
            "stderr": result.stderr,
            "exit_code": result.exit_code,
            "execution_time_seconds": elapsed,
        }
        if result.error_message:
            envelope["error"] = result.error_message
        sys.stdout.write(json.dumps(envelope, indent=2))
        raise typer.Exit(result.exit_code)

    if result.stdout:
        print(result.stdout)
    if result.stderr:
        print(result.stderr, file=sys.stderr)
    raise typer.Exit(result.exit_code)
