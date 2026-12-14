"""Periodic check for a newer release of the installed package."""

from __future__ import annotations

import importlib.metadata as _meta
import json
import os
import re
import threading
from datetime import UTC, datetime

from packaging.utils import (
    canonicalize_name,
    parse_sdist_filename,
    parse_wheel_filename,
)
from packaging.version import Version
from rich.console import Console
from rich.panel import Panel

from pydatalake import _constants
from pydatalake._skill_sync import _release_version
from pydatalake.dbx._config import load_config, update

_PYPI_URL = "https://pypi.org/pypi/{package}/json"
_OSS_PACKAGE = "pydatalake"
_CHECK_INTERVAL_SECONDS = 86_400  # 24 hours
_TIMEOUT_SECONDS = 3

# Set to ``1`` to switch the check off.
NO_UPDATE_CHECK_ENV = "PYDATALAKE_NO_UPDATE_CHECK"

_ANCHOR_TEXT_RE = re.compile(r">\s*([^<>\s]+)\s*</a>", re.IGNORECASE)


def _file_version(filename: str, package: str) -> Version | None:
    """Return the version of a wheel or sdist of *package*, else ``None``."""
    for parse in (parse_wheel_filename, parse_sdist_filename):
        try:
            name, version = parse(filename)[:2]
        except ValueError:
            continue
        return version if name == package else None
    return None


def _latest_from_index(index_url: str, package: str, timeout: float) -> str | None:
    """Return the highest stable version listed on a PEP 503 simple index."""
    import urllib.request

    if not index_url.startswith(("https://", "http://")):
        return None
    package = canonicalize_name(package)
    url = f"{index_url.rstrip('/')}/{package}/"
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - http(s) only
        html = resp.read().decode()
    versions = {_file_version(name, package) for name in _ANCHOR_TEXT_RE.findall(html)}
    best = max((v for v in versions if v is not None and not v.is_prerelease), default=None)
    return str(best) if best is not None else None


def fetch_latest_version(timeout: float = _TIMEOUT_SECONDS) -> str | None:
    """Return the latest stable version of the installed package, or ``None`` if unknown.

    Reads ``PACKAGE_INDEX_URL`` when it is set, else PyPI. A package under another
    name is never looked up on PyPI. Any failure returns ``None``.
    """
    import urllib.request

    package = _constants.PACKAGE_NAME
    try:
        if _constants.PACKAGE_INDEX_URL:
            return _latest_from_index(_constants.PACKAGE_INDEX_URL, package, timeout)
        if package != _OSS_PACKAGE:
            return None
        with urllib.request.urlopen(  # noqa: S310 - fixed https URL
            _PYPI_URL.format(package=package), timeout=timeout
        ) as resp:
            version = json.load(resp)["info"]["version"]
    except Exception:  # noqa: BLE001 - any failure means "unknown"
        return None
    return version if isinstance(version, str) else None


def _fetch_within(seconds: float) -> str | None:
    """Run :func:`fetch_latest_version`, giving up after *seconds* in total.

    A socket timeout alone does not bound DNS lookups or retries across addresses.
    """
    result: list[str | None] = []
    worker = threading.Thread(target=lambda: result.append(fetch_latest_version()), daemon=True)
    worker.start()
    worker.join(seconds)
    return result[0] if result else None


def is_editable_install() -> bool:
    """Return whether the package is an editable (development) install."""
    try:
        raw = _meta.distribution(_constants.PACKAGE_NAME).read_text("direct_url.json")
        return bool(raw and json.loads(raw).get("dir_info", {}).get("editable", False))
    except Exception:  # noqa: BLE001 - unknown means "not editable"
        return False


def _skipped() -> bool:
    """Return whether the check is switched off or pointless here."""
    env = os.environ
    return (
        env.get(NO_UPDATE_CHECK_ENV) == "1"
        or bool(env.get("CI"))
        or any(key.startswith("_") and key.endswith("_COMPLETE") for key in env)  # completion
        or is_editable_install()
    )


def _seconds_since_last_check(cli_section: dict) -> float:
    """Return seconds since the last check, or ``inf`` if there was none."""
    try:
        last = datetime.fromisoformat(cli_section.get("last_update_check", ""))
        return (datetime.now(UTC) - last).total_seconds()
    except (ValueError, TypeError):
        return float("inf")


def _print_update_panel(console: Console, current: str, latest: str) -> None:
    package = _constants.PACKAGE_NAME
    console.print(
        Panel(
            f"[bold]{_release_version(current)}[/bold] → "
            f"[bold green]{_release_version(latest)}[/bold green]\n"
            f"[dim]pydatalake upgrade\n"
            f"pip install -U {package}\n"
            f"pipx upgrade {package}[/dim]",
            title="[yellow]Update available[/yellow]",
            border_style="yellow",
            expand=False,
        )
    )


def check_for_updates(console: Console) -> None:
    """Print a notice if a newer version is available.

    The network check runs at most once every 24 hours; its result is cached in
    ``~/.pydatalake.toml`` so the notice shows on every run until the upgrade.
    """
    try:
        if _skipped():
            return
        cli_section = load_config().get("cli", {})
        cached = cli_section.get("latest_version", "")
        current = _meta.version(_constants.PACKAGE_NAME)

        if _seconds_since_last_check(cli_section) < _CHECK_INTERVAL_SECONDS:
            if cli_section.get("is_update_available") and cached:
                if Version(cached) > Version(current):
                    _print_update_panel(console, current, cached)
                else:  # upgraded since the last check
                    update({"cli": {"is_update_available": False, "latest_version": ""}})
            return

        latest = _fetch_within(_TIMEOUT_SECONDS)
        newer = latest is not None and Version(latest) > Version(current)
        # Stamped even when the lookup failed, so it is not retried on every run.
        update(
            {
                "cli": {
                    "last_update_check": datetime.now(UTC).isoformat(),
                    "is_update_available": newer,
                    "latest_version": latest if newer else "",
                }
            }
        )
        if newer:
            _print_update_panel(console, current, latest)
    except Exception:  # noqa: BLE001, S110 - never break the CLI
        pass
