"""CLI command to upgrade pydatalake to the latest version."""

from __future__ import annotations

import importlib.metadata as _meta
import json
import shutil
import subprocess
import sys
from enum import StrEnum
from importlib.metadata import version as pkg_version

import typer
from packaging.version import Version

from pydatalake._constants import PACKAGE_NAME
from pydatalake.cli import app, console
from pydatalake.dbx._config import update

_PYPI_URL = "https://pypi.org/pypi/{package}/json"
_PYPI_TIMEOUT_SECONDS = 3


def _fetch_latest_version(package: str = PACKAGE_NAME) -> str | None:
    """Return the latest version of *package* on PyPI, or ``None`` if unknown.

    Network failures, timeouts and malformed payloads all return ``None`` so a
    version check can never block an upgrade the user explicitly asked for.
    """
    import json
    import urllib.request

    try:
        with urllib.request.urlopen(
            _PYPI_URL.format(package=package), timeout=_PYPI_TIMEOUT_SECONDS
        ) as resp:
            payload = json.load(resp)
        version = payload["info"]["version"]
    except Exception:  # noqa: BLE001 - any failure means "unknown"
        return None
    return version if isinstance(version, str) else None


class _InstallMethod(StrEnum):
    pipx = "pipx"
    pip = "pip"
    editable = "editable"


def _run_post_upgrade_step(announce: str, subcommand: str, on_failure: str) -> None:
    """Run a post-upgrade ``pydatalake`` subcommand in a fresh interpreter.

    The subcommand must execute the *just-installed* wheel: a fresh interpreter
    reloads it, whereas an in-process call would run the old, already-imported
    module (e.g. copying a stale bundled file). Never fatal — the upgrade has
    already succeeded by the time these run, so a failure only prints a warning.

    Parameters
    ----------
    announce
        Status line printed before the step runs.
    subcommand
        The ``pydatalake`` subcommand to invoke.
    on_failure
        Warning shown if the step fails, e.g.
        ``"skill sync failed. Run [bold]pydatalake install-skills[/] manually."``.
    """
    console.print(f"[bold blue]{announce}[/]")
    try:
        # check=True so a non-zero exit (e.g. install-skills' typer.Exit(1)) raises
        # rather than passing silently — otherwise the warning below never prints.
        subprocess.run(
            [sys.executable, "-m", "pydatalake", subcommand],
            timeout=30,
            check=True,
        )
    except Exception:  # noqa: BLE001
        console.print(f"[bold yellow]Warning:[/] {on_failure}")


def _detect_install_method() -> _InstallMethod:
    """Detect whether pydatalake was installed via pipx, pip, or as editable."""
    # 1. Check for editable (development) install via PEP 610 metadata.
    try:
        dist = _meta.distribution(PACKAGE_NAME)
        raw = dist.read_text("direct_url.json")
        if raw and json.loads(raw).get("dir_info", {}).get("editable", False):
            return _InstallMethod.editable
    except Exception:  # noqa: BLE001, S110 - unknown install method falls through to pip
        pass

    # 2. Check if pipx manages this package.
    pipx_bin = shutil.which("pipx")
    if pipx_bin:
        try:
            result = subprocess.run(
                [pipx_bin, "list", "--short"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            pkg_normalized = PACKAGE_NAME.replace(".", "-").lower()
            for line in result.stdout.splitlines():
                if pkg_normalized in line.lower().replace(".", "-"):
                    return _InstallMethod.pipx
        except (subprocess.TimeoutExpired, OSError):
            pass

    # 3. Fallback to pip.
    return _InstallMethod.pip


@app.command(rich_help_panel="Maintenance")
def upgrade(
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Skip version check and force upgrade.",
    ),
) -> None:
    """Upgrade pydatalake to the latest version."""
    method = _detect_install_method()

    if method == _InstallMethod.editable:
        console.print(
            "[bold yellow]Warning:[/] editable (development) install detected.\n"
            "Use [bold]git pull[/] and [bold]pip install -e .[/] to update."
        )
        raise typer.Exit(1)

    # Check if already up to date (unless --force).
    if not force:
        try:
            current = pkg_version(PACKAGE_NAME)
            latest = _fetch_latest_version()
            if latest and Version(latest) <= Version(current):
                console.print(f"[green]Already up to date[/] (v{current}).")
                return
            if latest:
                console.print(f"Upgrading [bold]{current}[/] → [bold green]{latest}[/bold green]")
        except Exception:  # noqa: BLE001, S110 - version check is advisory
            pass  # Proceed with upgrade anyway

    # Run the upgrade.
    if method == _InstallMethod.pipx:
        cmd = ["pipx", "upgrade", PACKAGE_NAME]
        label = "pipx upgrade"
    else:
        cmd = [sys.executable, "-m", "pip", "install", "-U", PACKAGE_NAME]
        label = "pip install -U"

    console.print(f"[bold blue]Running:[/] {label} {PACKAGE_NAME}")

    try:
        result = subprocess.run(cmd, timeout=120)
    except subprocess.TimeoutExpired:
        console.print("[bold red]Error:[/] upgrade timed out after 120 seconds.")
        raise typer.Exit(1) from None
    except OSError as exc:
        console.print(f"[bold red]Error:[/] failed to run upgrade: {exc}")
        raise typer.Exit(1) from None

    if result.returncode != 0:
        console.print(f"[bold red]Error:[/] {label} exited with code {result.returncode}.")
        raise typer.Exit(result.returncode)

    console.print("[green]Upgrade successful.[/]")

    # Clear the cached update flag.
    update({"cli": {"is_update_available": False, "latest_version": ""}})

    # Sync agent skills using the newly installed code.
    _run_post_upgrade_step(
        "Syncing agent skills...",
        "install-skills",
        "skill sync failed. Run [bold]pydatalake install-skills[/] manually.",
    )

    # Refresh the MCP server iff the user already has it installed — the copied
    # server script at ~/.pydatalake/ does not update with the wheel. refresh-mcp
    # self-gates on mcp_is_installed() and skips venv/pip, so this is a fast no-op
    # for users without MCP.
    _run_post_upgrade_step(
        "Refreshing MCP server...",
        "refresh-mcp",
        "MCP refresh failed. Run [bold]pydatalake install-mcp[/] manually.",
    )
