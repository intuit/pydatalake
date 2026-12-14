"""SwiftBar menubar plugin for ``pdl status --live``.

The installed plugin is a tiny script that runs ``pdl status --live --format
swiftbar``; everything it shows is rendered here, so the menubar upgrades along
with pydatalake. See https://github.com/swiftbar/SwiftBar for the markup.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path

from pydatalake._internal.connection_status import _CLI_CONNECTION_NAMES, _DISPLAY_NAMES
from pydatalake.cli._internal.connection_status import (
    ALL_CONNECTIONS,
    UNREACHABLE,
    ConnectionStatus,
    DisplayState,
)
from pydatalake.cli._internal.live_status import ProbeResult
from pydatalake.cli._internal.token_expiry import format_authed_ago

# SwiftBar's name for the plugin, used to refresh it after a reconnect.
PLUGIN_NAME = "pydatalake"

_GREEN, _YELLOW, _RED, _GREY = "#34C759", "#FFCC00", "#FF3B30", "#8E8E93"
_STATE_COLOUR: dict[DisplayState, str] = {
    ConnectionStatus.connected: _GREEN,
    ConnectionStatus.failed: _RED,
    ConnectionStatus.not_configured: _GREY,
    UNREACHABLE: _YELLOW,
}
# Most severe first: the menubar icon takes the colour of the worst configured state.
_SEVERITY: tuple[DisplayState, ...] = (
    ConnectionStatus.failed,
    UNREACHABLE,
    ConnectionStatus.connected,
)
_MAX_DETAIL = 80


def _sanitise(text: str) -> str:
    """Make *text* safe for one SwiftBar line: no ``|``, one line, bounded length."""
    text = re.sub(r"\s+", " ", text.replace("|", "/")).strip()
    return text if len(text) <= _MAX_DETAIL else text[: _MAX_DETAIL - 1] + "…"


def _clock(moment: datetime) -> str:
    """Format *moment* as ``2:41 pm`` (portable; ``%-I`` is not)."""
    hour = moment.hour % 12 or 12
    return f"{hour}:{moment.minute:02d} {'am' if moment.hour < 12 else 'pm'}"


def _icon_colour(results: Iterable[ProbeResult]) -> str:
    """Red if anything failed, yellow if unreachable, green if all connected, else grey."""
    states = {r.state for r in results}
    worst = next((s for s in _SEVERITY if s in states), ConnectionStatus.not_configured)
    return _STATE_COLOUR[worst]


def _state_text(name: str, result: ProbeResult) -> str:
    if result.state == ConnectionStatus.connected:
        authed_ago = format_authed_ago(name)
        return f"connected · authed {authed_ago}" if authed_ago else "connected"
    label = str(result.state).replace("_", " ")
    return f"{label} · {_sanitise(result.detail)}" if result.detail else label


def _reconnect(name: str, pdl: str) -> str:
    """Reconnect item: runs ``pdl menubar-reconnect <connection>`` in Terminal."""
    # Only the executable is quoted: SwiftBar's parameter parser doesn't nest quotes.
    return (
        f"--Reconnect {_DISPLAY_NAMES[name]}… | "
        f'bash="{pdl}" param1=menubar-reconnect param2={_CLI_CONNECTION_NAMES[name]} '
        "terminal=true"
    )


def _menu(title: str, body: list[str], checked_at: datetime) -> str:
    """Assemble a menu: *title* in the menubar, then *body*, then the shared footer."""
    footer = [
        "---",
        f"Last checked {_clock(checked_at)} | color={_GREY}",
        "Check now | refresh=true",
    ]
    return "\n".join([title, "---", *body, *footer]) + "\n"


def render_swiftbar(results: Mapping[str, ProbeResult], *, pdl: str, checked_at: datetime) -> str:
    """Render live probe results as a SwiftBar menu; *pdl* is the absolute CLI path."""
    lines: list[str] = []
    for name in ALL_CONNECTIONS:
        result = results[name]
        filled = result.state != ConnectionStatus.not_configured
        lines.append(
            f"{_DISPLAY_NAMES[name]} — {_state_text(name, result)} | "
            f"sfimage={'circle.fill' if filled else 'circle'} "
            f"sfcolor={_STATE_COLOUR[result.state]}"
        )
        # Only a failed credential needs a re-auth; unreachable means check the network.
        if result.state == ConnectionStatus.failed:
            lines.append(_reconnect(name, pdl))
    icon = f"| sfimage=cylinder.split.1x2.fill sfcolor={_icon_colour(results.values())}"
    return _menu(icon, lines, checked_at)


def render_swiftbar_error(message: str, *, checked_at: datetime) -> str:
    """Render a menu for when the status check itself failed."""
    return _menu(
        f"| sfimage=exclamationmark.triangle.fill sfcolor={_RED}",
        [f"pydatalake status failed: {_sanitise(message)}"],
        checked_at,
    )


def pdl_executable() -> str:
    """Return the absolute path of the running CLI; raise ``RuntimeError`` if not found."""
    # Not ``resolve()``: that follows pipx's symlink into its venv, a path that
    # changes on reinstall; ``~/.local/bin/pdl`` stays put.
    argv0 = os.path.abspath(sys.argv[0])
    if Path(argv0).name in {"pdl", "pydatalake"} and os.access(argv0, os.X_OK):
        return argv0
    # ``python -m pydatalake``: the console script sits next to the interpreter.
    beside = Path(sys.executable).with_name("pdl")
    if os.access(beside, os.X_OK):
        return str(beside)
    if found := shutil.which("pdl"):
        return found
    raise RuntimeError("Could not find the pdl executable.")
