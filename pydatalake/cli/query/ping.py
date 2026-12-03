"""CLI command for testing backend connectivity with latency."""

import json
import logging
import sys
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from concurrent.futures import as_completed
from typing import Annotated, Literal

import typer
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.spinner import Spinner
from rich.table import Table

from pydatalake._constants import DEFAULT_DATABASE
from pydatalake._lazy import lazy_import
from pydatalake.cli import app, console
from pydatalake.cli._internal.connection_status import (
    _DISPLAY_NAMES,
    _STATUS_ICON,
    ATHENA,
    DATABRICKS,
    ConnectionStatus,
    save_status,
)
from pydatalake.cli._internal.helpers import (
    build_fetcher_kwargs,
    format_error,
    is_auth_failure,
    validate_backend_config,
)
from pydatalake.dbx._config import load_config
from pydatalake.dbx._warehouse import _WH_PATH_PREFIX, resolve_warehouse

DataFetcher = lazy_import("pydatalake.core._fetcher", "DataFetcher")

_BACKEND_TO_CONNECTION: dict[str, str] = {"sqlwarehouse": DATABRICKS, "athena": ATHENA}
_BACKENDS_TO_TEST: tuple[str, ...] = ("sqlwarehouse", "athena")
_PING_TIMEOUT_SECONDS: int = 30
_PING_SQL = "SELECT 1 AS ping"
_MAX_ERROR_WIDTH = 60

err_console = Console(stderr=True)

PingState = Literal["ok", "failed", "not_configured"]
RowState = Literal["ok", "failed", "not_configured", "running"]


def _timeout_result(timeout: int) -> tuple[PingState, float, str]:
    """Canonical result for a backend that did not respond within *timeout*.

    Shared by the live and blocking wait paths so the timeout message stays in
    one place.
    """
    return (
        "failed",
        float(timeout),
        f"timed out after {timeout}s — backend may still be starting, retry shortly",
    )


_PING_ICON: dict[PingState, str] = {
    "ok": _STATUS_ICON[ConnectionStatus.connected],
    "failed": _STATUS_ICON[ConnectionStatus.failed],
    "not_configured": _STATUS_ICON[ConnectionStatus.not_configured],
}
_PING_LABEL: dict[PingState, str] = {
    "ok": "",  # replaced with elapsed time at render time
    "failed": "[red]failed[/red]",
    "not_configured": "[yellow]not configured[/yellow]",
}


def _render_ping_grid(
    rows: Mapping[str, tuple[RowState, float, str | None]],
    *,
    verbose: bool,
    spinner: Spinner | None = None,
) -> Table:
    """Build the ping result grid for one render pass.

    Parameters
    ----------
    rows : Mapping[str, tuple[RowState, float, str | None]]
        Backend name -> (state, elapsed_seconds, error). ``"running"`` rows
        render the live spinner and a dim elapsed; terminal states render
        exactly as the final panel.
    verbose : bool
        When ``True``, append a dim, truncated error column.
    spinner : rich.spinner.Spinner or None
        Live spinner placed in the icon column of ``"running"`` rows so that
        ``rich.live.Live`` animates it on each refresh. When ``None`` (the
        final static panel), ``"running"`` rows fall back to a blank icon.

    Returns
    -------
    rich.table.Table
        A ``Table.grid`` ready to print or wrap in a ``Panel``.
    """
    grid = Table.grid(padding=(0, 1))
    grid.add_column()
    grid.add_column()
    grid.add_column()
    if verbose:
        grid.add_column()

    for b, (state, elapsed, error) in rows.items():
        conn_key = _BACKEND_TO_CONNECTION.get(b, b)
        display = _DISPLAY_NAMES.get(conn_key, b)
        icon: str | Spinner
        if state == "running":
            icon = spinner if spinner is not None else ""
            label = f"[dim]{elapsed:.1f}s[/dim]"
        else:
            icon = _PING_ICON[state]
            label = f"[green]{elapsed:.1f}s[/green]" if state == "ok" else _PING_LABEL[state]
        row: list[str | Spinner] = [icon, display, label]
        if verbose:
            if error is not None:
                msg = error[:_MAX_ERROR_WIDTH] + "…" if len(error) > _MAX_ERROR_WIDTH else error
                row.append(f"[dim]{msg}[/dim]")
            else:
                row.append("")
        grid.add_row(*row)
    return grid


def _check_sqlwarehouse_state() -> tuple[PingState, float, str | None] | None:
    """Check SQL warehouse state before attempting a connection.

    Calls ``resolve_warehouse`` which also fires a background start request
    for STOPPED warehouses. Returns a failed result immediately if the
    warehouse is not running and no running alternative was found, avoiding
    a full 20s timeout wait. Returns ``None`` if the warehouse is running or
    state is unknown (proceed with normal connection attempt).

    Returns
    -------
    tuple or None
        A ``(state, elapsed, error)`` tuple if we can short-circuit, else ``None``.
    """
    config = load_config()
    sql_cfg = config.get("databricks_sql", {})
    http_path: str = sql_cfg.get("http_path", "")
    server_hostname: str = sql_cfg.get("server_hostname", "")
    if not http_path or not server_hostname:
        return None

    warehouse_id = http_path.removeprefix(_WH_PATH_PREFIX)
    profile: str | None = config.get("databricks", {}).get("profile")

    t = time.monotonic()
    resolved = resolve_warehouse(warehouse_id, server_hostname, profile)
    elapsed = time.monotonic() - t

    if not resolved.was_redirected and resolved.original_state not in ("RUNNING", "UNKNOWN"):
        state_label = resolved.original_state.capitalize()
        return (
            "failed",
            elapsed,
            f"warehouse '{resolved.original_name}' is {state_label} — "
            "background start requested, retry in ~2 minutes",
        )
    return None


def _ping_one(backend_name: str) -> tuple[PingState, float, str | None]:
    """Run SELECT 1 against a single backend.

    Parameters
    ----------
    backend_name : str
        The backend to test (e.g. ``"sqlwarehouse"`` or ``"athena"``).

    Returns
    -------
    tuple[PingState, float, str | None]
        State is ``"ok"``, ``"failed"``, or ``"not_configured"``.
        Float is elapsed seconds (0.0 when not configured).
        String is the error message on failure, ``None`` otherwise.
    """
    try:
        validate_backend_config(backend_name)
    except typer.Exit:
        return "not_configured", 0.0, None

    if backend_name == "sqlwarehouse":
        result = _check_sqlwarehouse_state()
        if result is not None:
            return result

    kwargs = build_fetcher_kwargs(
        backend_name, DEFAULT_DATABASE, None, fallback_backend=None, no_cache=True
    )
    connection_key = _BACKEND_TO_CONNECTION.get(backend_name)
    t = time.monotonic()
    try:
        logger = logging.getLogger("pydatalake")
        prev_level = logger.level
        logger.setLevel(logging.WARNING)
        try:
            fetcher = DataFetcher(**kwargs)
            fetcher.sql(_PING_SQL, limit=1)
        finally:
            logger.setLevel(prev_level)
        elapsed = time.monotonic() - t
        if connection_key:
            save_status(connection_key, ConnectionStatus.connected)
        return "ok", elapsed, None
    except Exception as exc:
        elapsed = time.monotonic() - t
        # Persist "failed" only for genuine auth/credential failures. A non-auth
        # ping failure (cold-start, network blip, query error) still reports
        # "failed" for this run but must not overwrite the persisted status that
        # `pdl status` reads -- the credentials are still fine.
        if connection_key and is_auth_failure(exc):
            save_status(connection_key, ConnectionStatus.failed)
        return "failed", elapsed, format_error(exc)


def _run_pings_live(
    futures: dict,
    *,
    timeout: int,
    verbose: bool,
    err_console: Console,
) -> dict[str, tuple[PingState, float, str | None]]:
    """Resolve ping futures while showing a live per-backend spinner.

    Rows start as ``"running"`` and flip to their terminal state in the order
    backends actually finish. Any backend unresolved when *timeout* fires is
    marked failed with the standard timeout message. The live display renders
    to *err_console* and clears on exit; callers print the final panel after.
    The caller retains ownership of the executor and its shutdown.

    Parameters
    ----------
    futures : dict
        Mapping of ``Future -> backend_name``.
    timeout : int
        Overall wait budget in seconds.
    verbose : bool
        Passed through to the row renderer.
    err_console : rich.console.Console
        Stderr console used for the transient live display.

    Returns
    -------
    dict[str, tuple[PingState, float, str | None]]
        Backend name -> (state, elapsed, error).
    """
    backends = list(futures.values())
    t0 = time.monotonic()
    results: dict[str, tuple[PingState, float, str | None]] = {}
    spinner = Spinner("dots")

    class _LiveGrid:
        """Renderable rebuilt on every ``Live`` refresh.

        Reading ``results`` and recomputing elapsed at draw time is what makes
        the spinner spin and the running timers tick between future
        completions — a static grid handed to ``live.update`` would freeze.
        """

        def __rich__(self) -> Table:
            now = time.monotonic() - t0
            rows: dict[str, tuple[RowState, float, str | None]] = {
                b: results.get(b, ("running", now, None)) for b in backends
            }
            return _render_ping_grid(rows, verbose=verbose, spinner=spinner)

    with Live(_LiveGrid(), console=err_console, refresh_per_second=12, transient=True):
        try:
            for future in as_completed(futures, timeout=timeout):
                results[futures[future]] = future.result()
        except FuturesTimeoutError:
            pass

    for b in backends:
        if b not in results:
            results[b] = _timeout_result(timeout)
    # Return in submit order so the final panel row order is stable and matches
    # the live animation (which renders rows in ``backends`` order), regardless
    # of the finish order ``as_completed`` populated ``results`` in.
    return {b: results[b] for b in backends}


@app.command(rich_help_panel="Diagnostics")
def ping(
    backend: Annotated[
        str | None,
        typer.Option("-b", "--backend", help="Backend to test: sqlwarehouse or athena"),
    ] = None,
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: table or json"),
    ] = "table",
    verbose: Annotated[
        bool,
        typer.Option("-v", "--verbose", help="Show error details on failure"),
    ] = False,
    timeout: Annotated[
        int,
        typer.Option("-t", "--timeout", help="Per-backend timeout in seconds"),
    ] = _PING_TIMEOUT_SECONDS,
) -> None:
    """Test backend connectivity by running SELECT 1.

    not_configured is treated as intentional and never counts as a failure.
    Exit codes: 0 = no failures, 1 = partial (some ok, some failed), 2 = all configured failed.
    """
    backends = [backend] if backend else list(_BACKENDS_TO_TEST)
    results: dict[str, tuple[PingState, float, str | None]] = {}

    executor = ThreadPoolExecutor(max_workers=len(backends))
    futures = {executor.submit(_ping_one, b): b for b in backends}

    use_live = output_format != "json" and err_console.is_terminal
    if use_live:
        results = _run_pings_live(
            futures, timeout=timeout, verbose=verbose, err_console=err_console
        )
    else:
        # One shared deadline across all backends (matching the live path), so
        # total wait is ~timeout rather than len(backends) * timeout.
        resolved: dict[str, tuple[PingState, float, str | None]] = {}
        try:
            for future in as_completed(futures, timeout=timeout):
                resolved[futures[future]] = future.result()
        except FuturesTimeoutError:
            pass
        # Rebuild in submit order (as_completed yields in finish order) so the
        # panel row order stays stable and matches the live path.
        results = {b: resolved[b] if b in resolved else _timeout_result(timeout) for b in backends}
    # cancel_futures=True signals threads to stop; wait=False avoids blocking on slow backends.
    executor.shutdown(wait=False, cancel_futures=True)

    n_ok = sum(1 for state, _, __ in results.values() if state == "ok")
    n_configured = sum(1 for state, _, __ in results.values() if state != "not_configured")
    n_failed = sum(1 for state, _, __ in results.values() if state == "failed")

    if n_configured == 0:
        overall = "not_configured"
    elif n_failed == 0:
        overall = "ok"
    elif n_ok == 0:
        overall = "failed"
    else:
        overall = "partial"

    if output_format == "json":
        payload: dict = {
            "status": overall,
            "backends": {},
        }
        for b, (state, elapsed, error) in results.items():
            entry: dict = {"state": state, "elapsed_s": round(elapsed, 3)}
            if verbose and error is not None:
                entry["error"] = error
            payload["backends"][b] = entry
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
    else:
        # ``results`` is already in submit order in both paths (the live path
        # returns it ordered; the blocking loop iterates submit-ordered
        # ``futures``), so the panel row order is stable and identical.
        grid = _render_ping_grid(results, verbose=verbose)
        console.print(
            Panel(grid, title="[bold]🔌 Connections[/bold]", border_style="blue", expand=False)
        )

    if n_failed == 0:
        return
    raise typer.Exit(1 if n_ok > 0 else 2)
