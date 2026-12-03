"""Connection status display for CLI backends (Rich rendering).

The status data primitives -- the ``ConnectionStatus`` enum, backend-name
constants, and ``save_status``/``load_statuses`` -- live in the backend-neutral
:mod:`pydatalake._internal.connection_status` so library code can use them
without importing ``rich``. They are re-exported here so existing CLI consumers
keep importing them from this module.
"""

from __future__ import annotations

import sys

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table

from pydatalake._internal.connection_status import (
    _CLI_CONNECTION_NAMES,
    _DISPLAY_NAMES,
    ALL_CONNECTIONS,
    ATHENA,
    BIGQUERY,
    DATABRICKS,
    ConnectionStatus,
    _is_configured,
    load_statuses,
    mark_authenticated,
    save_status,
)
from pydatalake.cli._internal.token_expiry import (
    databricks_expiry,
    format_authed_ago,
    format_expires_in,
)
from pydatalake.dbx._config import get_section

__all__ = [
    "ALL_CONNECTIONS",
    "ATHENA",
    "BIGQUERY",
    "DATABRICKS",
    "ConnectionStatus",
    "all_connected",
    "load_statuses",
    "mark_authenticated",
    "print_info_footer",
    "print_status_panel",
    "save_status",
    "status_payload",
    # Re-exported for cli-layer consumers (helpers, partition_columns):
    "_is_configured",
    "_is_help_invocation",
]

_STATUS_ICON: dict[ConnectionStatus, str] = {
    ConnectionStatus.connected: "[bold green]✔[/bold green]",
    ConnectionStatus.failed: "[bold red]✘[/bold red]",
    ConnectionStatus.not_configured: "[yellow]➖[/yellow]",
}

_STATUS_LABEL: dict[ConnectionStatus, str] = {
    ConnectionStatus.connected: "[green]connected[/green]",
    ConnectionStatus.failed: "[red]failed[/red]",
    ConnectionStatus.not_configured: "[yellow]not configured[/yellow]",
}


def all_connected() -> bool:
    """Return ``True`` if no connection has ``failed`` status.

    Treats ``not_configured`` as acceptable (e.g. Databricks-only teams
    intentionally have no AWS config).
    """
    return all(s != ConnectionStatus.failed for s in load_statuses().values())


def _build_hint(statuses: dict[str, ConnectionStatus]) -> str | None:
    """Return a context-sensitive hint based on the current connection statuses.

    Failed connections take priority over not-configured ones: if any backend
    has ``failed`` status, the hint always directs the user to re-authenticate
    that backend — even when other backends (e.g. BigQuery) are merely
    ``not_configured``. A ``not_configured``-only hint fires only when there
    are no failures.

    Parameters
    ----------
    statuses : dict[str, ConnectionStatus]
        Mapping of connection name to its current status.

    Returns
    -------
    str | None
        A hint string suggesting the appropriate CLI command to fix issues,
        or ``None`` if everything is connected.
    """
    broken = {name: s for name, s in statuses.items() if s != ConnectionStatus.connected}
    if not broken:
        return None

    not_configured = [n for n, s in broken.items() if s == ConnectionStatus.not_configured]
    failed = [n for n, s in broken.items() if s == ConnectionStatus.failed]

    if failed:
        names = " and ".join(_DISPLAY_NAMES[n] for n in failed)
        cli_name = _CLI_CONNECTION_NAMES[failed[0]]
        flag = f" --connection {cli_name}" if len(failed) == 1 else ""
        return f"Run [bold]pydatalake auth{flag}[/bold] to re-authenticate {names}"

    names = " and ".join(_DISPLAY_NAMES[n] for n in not_configured)
    cli_name = _CLI_CONNECTION_NAMES[not_configured[0]]
    flag = f" --connection {cli_name}" if len(not_configured) == 1 else ""
    return f"Run [bold]pydatalake login{flag}[/bold] to configure {names}"


def _expiry_for(name: str):
    """Return the token-expiry ``datetime`` for a backend, or ``None``.

    Only Databricks exposes a usable local expiry (its access-token refresh
    countdown). AWS STS expiry is not knowable locally and BigQuery ADC has no
    surfaced horizon, so both fall through to ``None`` (no countdown shown).
    """
    if name == DATABRICKS:
        host = get_section("databricks").get("host")
        return databricks_expiry(host) if host else None
    return None


def overall_status(statuses: dict[str, ConnectionStatus]) -> str:
    """Roll connection statuses into one summary word (mirrors ``ping``).

    Returns ``"not_configured"`` when nothing is configured, ``"ok"`` when no
    configured connection has failed, ``"failed"`` when every configured
    connection failed, and ``"partial"`` otherwise.
    """
    configured = [s for s in statuses.values() if s != ConnectionStatus.not_configured]
    if not configured:
        return "not_configured"
    failed = [s for s in configured if s == ConnectionStatus.failed]
    if not failed:
        return "ok"
    if len(failed) == len(configured):
        return "failed"
    return "partial"


def status_payload(statuses: dict[str, ConnectionStatus]) -> dict:
    """Build the agent-readable payload for ``pydatalake status --format json``.

    The top-level ``status`` uses the ``ping`` rollup vocabulary
    (``ok``/``partial``/``failed``/``not_configured``); each connection's
    ``state`` keeps the native ``connected``/``failed``/``not_configured``
    wording. Connected backends also carry ``authed_ago`` (time since last real
    auth), and Databricks additionally carries ``expires_in`` (its access-token
    refresh countdown).
    """
    connections: dict[str, dict] = {}
    for name in ALL_CONNECTIONS:
        status = statuses[name]
        entry: dict[str, str] = {"state": status.value}
        if status == ConnectionStatus.connected:
            expires_in = format_expires_in(_expiry_for(name))
            if expires_in:
                entry["expires_in"] = expires_in
            authed_ago = format_authed_ago(name)
            if authed_ago:
                entry["authed_ago"] = authed_ago
        connections[name] = entry
    return {"status": overall_status(statuses), "connections": connections}


def print_status_panel(console: Console, *, force: bool = False) -> None:
    """Print a Rich panel showing the connectivity status of each backend.

    Parameters
    ----------
    console : Console
        The Rich console to print to.
    force : bool, optional
        When ``True``, print the panel even if all backends are connected.
        When ``False`` (default), skip output if everything is healthy.
    """
    statuses = load_statuses()

    any_failed = any(s == ConnectionStatus.failed for s in statuses.values())
    if not any_failed and not force:
        return

    table = Table.grid(padding=(0, 1))
    table.add_column()  # icon
    table.add_column()  # display name
    table.add_column()  # status label

    for name in ALL_CONNECTIONS:
        status = statuses[name]
        authed_ago = format_authed_ago(name) if status == ConnectionStatus.connected else None
        label = _STATUS_LABEL[status]
        if authed_ago:
            label = f"{label} [dim](authed {authed_ago})[/dim]"
        table.add_row(
            _STATUS_ICON[status],
            _DISPLAY_NAMES[name],
            label,
        )

    hint = _build_hint(statuses)
    body: Table | Group = table
    if hint:
        body = Group(table, "", hint)

    console.print(
        Panel(
            body,
            title="[bold]🔌 Connections[/bold]",
            border_style="blue",
            expand=False,
        )
    )


def _is_help_invocation() -> bool:
    """Return True when the CLI was invoked with no subcommand (help/dashboard view)."""
    args = sys.argv[1:]
    if not args:
        return True
    return all(a in ("--help", "-h") for a in args)


_DOCS_URL = "https://github.com/intuit/pydatalake"


def print_info_footer(console: Console) -> None:
    """Render static info footer with usage hints, docs link, and support channel."""
    console.print()
    console.print(
        "[dim]📖  How it works:[/dim]\n"
        "[dim]    Your AI sends SQL → pydatalake tries SQL Warehouse[/dim]\n"
        "[dim]    first (sees more tables) → falls back to Athena[/dim]\n"
        "[dim]    automatically if needed. Results are cached locally[/dim]\n"
        "[dim]    so repeated queries return instantly.[/dim]"
    )
    console.print()
    console.print(f"[dim]📄  Docs & User Guide[/dim]\n" f"[dim]    {_DOCS_URL}[/dim]")
    console.print()
    console.print(f"[dim]💬  Need help?  →  {_DOCS_URL}/issues[/dim]")
