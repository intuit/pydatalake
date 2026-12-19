"""Connection status display for CLI backends (Rich rendering).

The status data primitives -- the ``ConnectionStatus`` enum, backend-name
constants, and ``save_status``/``load_statuses`` -- live in the backend-neutral
:mod:`pydatalake._internal.connection_status` so library code can use them
without importing ``rich``. They are re-exported here so existing CLI consumers
keep importing them from this module.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal

from rich.console import Console, Group
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from pydatalake import _constants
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

if TYPE_CHECKING:
    from pydatalake.cli._internal.live_status import ProbeResult

__all__ = [
    "ALL_CONNECTIONS",
    "ATHENA",
    "BIGQUERY",
    "DATABRICKS",
    "UNREACHABLE",
    "ConnectionStatus",
    "DisplayState",
    "all_connected",
    "load_statuses",
    "mark_authenticated",
    "overall_status",
    "print_info_footer",
    "print_status_panel",
    "save_status",
    "status_payload",
    # Re-exported for cli-layer consumers (helpers, partition_columns):
    "_is_configured",
    "_is_help_invocation",
]

# Display-only: backend unreachable, credentials unknown. Never persisted.
UNREACHABLE: Literal["unreachable"] = "unreachable"
DisplayState = ConnectionStatus | Literal["unreachable"]

_STATUS_ICON: dict[DisplayState, str] = {
    ConnectionStatus.connected: "[bold green]✔[/bold green]",
    ConnectionStatus.failed: "[bold red]✘[/bold red]",
    ConnectionStatus.not_configured: "[yellow]➖[/yellow]",
    UNREACHABLE: "[yellow]⚠[/yellow]",
}

_STATUS_LABEL: dict[DisplayState, str] = {
    ConnectionStatus.connected: "[green]connected[/green]",
    ConnectionStatus.failed: "[red]failed[/red]",
    ConnectionStatus.not_configured: "[yellow]not configured[/yellow]",
    UNREACHABLE: "[yellow]unreachable[/yellow]",
}


def all_connected() -> bool:
    """Return ``True`` if no connection has ``failed`` status.

    Treats ``not_configured`` as acceptable (e.g. Databricks-only teams
    intentionally have no AWS config).
    """
    return all(s != ConnectionStatus.failed for s in load_statuses().values())


def _build_hint(
    statuses: Mapping[str, DisplayState],
    missing_extras: Mapping[str, str] | None = None,
) -> str | None:
    """Return a context-sensitive hint based on the current connection statuses.

    Priority: ``failed`` (install the missing client package and/or
    re-authenticate) > ``unreachable`` (check network) > ``not_configured`` (login).

    Parameters
    ----------
    statuses : Mapping[str, DisplayState]
        Mapping of connection name to its current state.
    missing_extras : Mapping[str, str] or None, optional
        For ``failed`` connections whose client package is not installed, the
        pydatalake extra that installs it. These get an install hint in place
        of the re-authenticate hint.

    Returns
    -------
    str | None
        A hint string suggesting the appropriate CLI command to fix issues,
        or ``None`` if everything is connected.
    """
    broken = {name: s for name, s in statuses.items() if s != ConnectionStatus.connected}
    if not broken:
        return None

    missing_extras = missing_extras or {}
    not_configured = [n for n, s in broken.items() if s == ConnectionStatus.not_configured]
    failed = [n for n, s in broken.items() if s == ConnectionStatus.failed]

    if failed:
        hints: list[str] = []
        missing = [n for n in ALL_CONNECTIONS if n in failed and n in missing_extras]
        if missing:
            extras = ",".join(missing_extras[n] for n in missing)
            command = escape(f'pip install "{_constants.PACKAGE_NAME}[{extras}]"')
            names = " and ".join(_DISPLAY_NAMES[n] for n in missing)
            hints.append(f"Run [bold]{command}[/bold] to install the client for {names}")
        auth_failed = [n for n in failed if n not in missing]
        if auth_failed:
            names = " and ".join(_DISPLAY_NAMES[n] for n in auth_failed)
            cli_name = _CLI_CONNECTION_NAMES[auth_failed[0]]
            flag = f" --connection {cli_name}" if len(auth_failed) == 1 else ""
            hints.append(f"Run [bold]pydatalake auth{flag}[/bold] to re-authenticate {names}")
        return "\n".join(hints)

    if UNREACHABLE in broken.values():
        return "Check your network connection, then retry [bold]pydatalake status --live[/bold]"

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


def overall_status(statuses: Mapping[str, DisplayState]) -> str:
    """Roll connection statuses into one summary word (mirrors ``ping``).

    Returns ``"not_configured"`` when nothing is configured, ``"ok"`` when every
    configured connection is connected, ``"failed"`` when none is, and
    ``"partial"`` otherwise. An ``unreachable`` connection counts as not ok.
    """
    configured = [s for s in statuses.values() if s != ConnectionStatus.not_configured]
    if not configured:
        return "not_configured"
    not_ok = [s for s in configured if s != ConnectionStatus.connected]
    if not not_ok:
        return "ok"
    if len(not_ok) == len(configured):
        return "failed"
    return "partial"


def status_payload(
    statuses: Mapping[str, DisplayState],
    *,
    live: Mapping[str, ProbeResult] | None = None,
) -> dict:
    """Build the agent-readable payload for ``pydatalake status --format json``.

    The top-level ``status`` uses the ``ping`` rollup vocabulary
    (``ok``/``partial``/``failed``/``not_configured``); each connection's
    ``state`` keeps the native ``connected``/``failed``/``not_configured``
    wording (plus ``unreachable`` for live probes). Connected backends also carry
    ``authed_ago`` (time since last real auth), and Databricks additionally
    carries ``expires_in`` (its access-token refresh countdown).

    With *live*, adds ``"live": true`` plus per-connection ``elapsed_s`` and ``detail``.
    """
    connections: dict[str, dict] = {}
    for name in ALL_CONNECTIONS:
        status = statuses[name]
        entry: dict[str, str | float] = {"state": str(status)}
        if status == ConnectionStatus.connected:
            expires_in = format_expires_in(_expiry_for(name))
            if expires_in:
                entry["expires_in"] = expires_in
            authed_ago = format_authed_ago(name)
            if authed_ago:
                entry["authed_ago"] = authed_ago
        if live is not None and status != ConnectionStatus.not_configured:
            probe = live[name]
            entry["elapsed_s"] = round(probe.elapsed_s, 3)
            if probe.detail:
                entry["detail"] = probe.detail
        connections[name] = entry
    payload: dict = {"status": overall_status(statuses), "connections": connections}
    if live is not None:
        payload["live"] = True
    return payload


def print_status_panel(
    console: Console,
    *,
    force: bool = False,
    live: Mapping[str, ProbeResult] | None = None,
) -> None:
    """Print a Rich panel showing the connectivity status of each backend.

    Parameters
    ----------
    console : Console
        The Rich console to print to.
    force : bool, optional
        When ``True``, print the panel even if all backends are connected.
        When ``False`` (default), skip output if everything is healthy.
    live : Mapping[str, ProbeResult] or None, optional
        Live probe results to render in place of the saved statuses.
    """
    if live is not None:
        statuses = {name: result.state for name, result in live.items()}
    else:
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
        detail = live[name].detail if live is not None else None
        if detail:
            label = f"{label} [dim]({escape(detail)})[/dim]"
        table.add_row(
            _STATUS_ICON[status],
            _DISPLAY_NAMES[name],
            label,
        )

    missing_extras = (
        {name: r.missing_extra for name, r in live.items() if r.missing_extra}
        if live is not None
        else None
    )
    hint = _build_hint(statuses, missing_extras)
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
    console.print(f"[dim]📄  Docs & User Guide[/dim]\n[dim]    {_constants.DOCS_URL}[/dim]")
    console.print()
    console.print(f"[dim]💬  Need help?  →  {_constants.SUPPORT_URL}[/dim]")
