"""CLI command to install the pydatalake MCP server for Claude Desktop."""

from __future__ import annotations

import importlib.resources
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import typer

from pydatalake.cli import app, console


def _venv_python(env_dir: Path) -> Path:
    """Return the interpreter path inside a venv for the current platform.

    ``python -m venv`` lays out the interpreter under ``Scripts\\python.exe``
    on Windows and ``bin/python`` on macOS/Linux.
    """
    if sys.platform == "win32":
        return env_dir / "Scripts" / "python.exe"
    return env_dir / "bin" / "python"


def _claude_config_path() -> Path:
    """Return the Claude Desktop config path for the current platform.

    Windows uses ``%APPDATA%\\Claude``, macOS ``~/Library/Application Support/
    Claude``, and other platforms fall back to ``~/.config/Claude``.
    """
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".config"
    return base / "Claude" / "claude_desktop_config.json"


_PDL_DATA_DIR: Path = Path.home() / ".pydatalake"
_MCP_ENV_DIR: Path = _PDL_DATA_DIR / "mcp-env"
_MCP_PYTHON: Path = _venv_python(_MCP_ENV_DIR)
_SERVER_DEST: Path = _PDL_DATA_DIR / "pydatalake_mcp_server.py"
_CLAUDE_CONFIG: Path = _claude_config_path()
_MCP_SERVER_KEY: str = "pydatalake-mcp"
_PIP_TIMEOUT: int = 120


def mcp_is_installed() -> bool:
    """Return True if the MCP server is already installed on this machine.

    Detected by the presence of both install artifacts: the copied server
    script and the dedicated venv's Python. The Claude Desktop config is
    deliberately not checked — it can be edited independently of the install.
    """
    return _SERVER_DEST.is_file() and _MCP_PYTHON.is_file()


def _ensure_venv() -> bool:
    """Create the MCP venv if it does not already exist.

    Returns
    -------
    bool
        True when a new venv was created, False when it already existed.
    """
    if _MCP_PYTHON.is_file():
        console.print(f"[dim]– venv already exists at {_MCP_ENV_DIR}[/]")
        return False

    console.print(f"[bold blue]Creating venv:[/] {_MCP_ENV_DIR}")
    _PDL_DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            [sys.executable, "-m", "venv", str(_MCP_ENV_DIR)],
            check=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        console.print("[bold red]Error:[/] venv creation timed out.")
        raise typer.Exit(1) from None
    except subprocess.CalledProcessError as exc:
        console.print(f"[bold red]Error:[/] venv creation failed (exit {exc.returncode}).")
        raise typer.Exit(1) from None

    return True


def _install_mcp_package() -> None:
    """Install or upgrade the ``mcp`` package into the MCP venv."""
    console.print("[bold blue]Installing:[/] mcp into venv")
    try:
        result = subprocess.run(
            [str(_MCP_PYTHON), "-m", "pip", "install", "--upgrade", "mcp"],
            timeout=_PIP_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        console.print(f"[bold red]Error:[/] pip install timed out after {_PIP_TIMEOUT}s.")
        raise typer.Exit(1) from None
    except OSError as exc:
        console.print(f"[bold red]Error:[/] could not run pip: {exc}")
        raise typer.Exit(1) from None

    if result.returncode != 0:
        console.print(f"[bold red]Error:[/] pip exited with code {result.returncode}.")
        raise typer.Exit(result.returncode)


def _copy_server_script() -> None:
    """Copy the bundled MCP server script to ``~/.pydatalake/``."""
    src = importlib.resources.files("pydatalake").joinpath(".agents/mcp/server.py")
    shutil.copy2(str(src), _SERVER_DEST)
    console.print(f"[green]✓[/] Server script installed at {_SERVER_DEST}")


def _patch_claude_config() -> None:
    """Add or update the pydatalake-local entry in claude_desktop_config.json.

    All other keys (preferences, other servers) are preserved untouched.
    """
    if _CLAUDE_CONFIG.is_file():
        try:
            config: dict = json.loads(_CLAUDE_CONFIG.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            console.print(
                f"[bold red]Error:[/] could not parse {_CLAUDE_CONFIG}: {exc}\n"
                "Fix the JSON manually, then re-run install-mcp."
            )
            raise typer.Exit(1) from None
    else:
        config = {}
        _CLAUDE_CONFIG.parent.mkdir(parents=True, exist_ok=True)
        console.print(f"[dim]– {_CLAUDE_CONFIG} not found — will create it[/]")

    config.setdefault("mcpServers", {})
    config["mcpServers"][_MCP_SERVER_KEY] = {
        "command": str(_MCP_PYTHON),
        "args": [str(_SERVER_DEST)],
    }

    _CLAUDE_CONFIG.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    console.print(f"[green]✓[/] claude_desktop_config.json updated at {_CLAUDE_CONFIG}")


def _install_mcp() -> None:
    """Run the full MCP install: venv, ``mcp`` package, server script, config."""
    _ensure_venv()
    _install_mcp_package()
    _copy_server_script()
    _patch_claude_config()


def refresh_mcp_if_installed() -> None:
    """Refresh an existing MCP install so it picks up the newly bundled server.

    Called from the upgrade path: the server script copied to
    ``~/.pydatalake/`` does not update with the wheel, so re-copy it (and
    re-point the config at the current paths). The venv and ``mcp`` package
    are left untouched — they already exist and are version-independent of
    the wheel, so re-running pip on every upgrade would be wasted network
    work. No-op when MCP is not installed; never raises (the upgrade has
    already succeeded by the time this runs).
    """
    if not mcp_is_installed():
        return
    console.print("[bold blue]Refreshing MCP server...[/]")
    try:
        _copy_server_script()
        _patch_claude_config()
        console.print("[green]✓[/] MCP server refreshed. Restart Claude Desktop to activate.")
    except Exception as exc:  # noqa: BLE001
        console.print(
            f"[bold yellow]Warning:[/] MCP refresh failed ({exc}). "
            "Run [bold]pydatalake install-mcp[/] manually."
        )


@app.command(name="refresh-mcp", hidden=True, rich_help_panel="integrations")
def refresh_mcp() -> None:
    """Internal: re-copy the bundled MCP server script for the current wheel.

    Spawned as a fresh subprocess by ``pydatalake upgrade`` so the just-installed
    wheel is loaded (an in-process call would copy the stale server.py from the
    old, already-imported module). Delegates to ``refresh_mcp_if_installed``,
    which no-ops when MCP is not installed and skips the venv/pip work. Hidden
    from ``--help`` — not a user-facing command.
    """
    refresh_mcp_if_installed()


@app.command(name="install-mcp", rich_help_panel="integrations")
def install_mcp() -> None:
    """Install the pydatalake MCP server for Claude Desktop (Cowork).

    Creates a dedicated venv at [bold]~/.pydatalake/mcp-env/[/], installs
    the [bold]mcp[/] package into it, copies the server script to
    [bold]~/.pydatalake/pydatalake_mcp_server.py[/], and registers the
    [bold]pydatalake-local[/] entry in the Claude Desktop config.

    Re-running this command is safe — the venv is reused and the config
    entry is always updated to the current paths.
    """
    _install_mcp()

    console.print(
        f"\n[bold green]Done![/] Restart Claude Desktop to activate the MCP server.\n"
        f"  venv:   {_MCP_ENV_DIR}\n"
        f"  script: {_SERVER_DEST}\n"
        f"  config: {_CLAUDE_CONFIG}"
    )
