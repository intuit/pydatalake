"""``install-menubar`` / ``uninstall-menubar``: live status in the macOS menubar via SwiftBar."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Annotated

import typer

from pydatalake._internal.connection_status import _CLI_CONNECTION_NAMES
from pydatalake.cli import app, console
from pydatalake.cli._internal.swiftbar import PLUGIN_NAME, pdl_executable

# SwiftBar reads the refresh interval from the filename: a live check every 10 minutes.
PLUGIN_FILENAME = f"{PLUGIN_NAME}.10m.sh"


def swiftbar_plugin_dir() -> Path | None:
    """Return SwiftBar's plugin folder, or ``None`` if SwiftBar has none set up."""
    try:
        result = subprocess.run(
            ["defaults", "read", "com.ameba.SwiftBar", "PluginDirectory"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    folder = result.stdout.strip()
    if result.returncode != 0 or not folder:
        return None
    path = Path(folder).expanduser()
    return path if path.is_dir() else None


def plugin_script(pdl: str, path: str) -> str:
    """Return the SwiftBar plugin script that runs *pdl*'s live status.

    *path* is exported first: SwiftBar runs plugins with a bare ``PATH``.
    """
    return (
        "#!/bin/bash\n"
        f"# <swiftbar.title>{PLUGIN_NAME}</swiftbar.title>\n"
        "# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>\n"
        f"export PATH={shlex.quote(path)}\n"
        f"exec {shlex.quote(pdl)} status --live --format swiftbar\n"
    )


@app.command(name="install-menubar", rich_help_panel="integrations")
def install_menubar() -> None:
    """Show live connection status in the macOS menubar (requires SwiftBar)."""
    if sys.platform != "darwin":
        console.print(
            "The menubar needs macOS (it uses SwiftBar). "
            "Use [bold]pdl status --live[/bold] instead."
        )
        raise typer.Exit(1)
    plugin_dir = swiftbar_plugin_dir()
    if plugin_dir is None:
        console.print(
            "SwiftBar plugin folder not found. Install: "
            "[bold]brew install --cask swiftbar[/bold]\n"
            "Open SwiftBar once and choose a plugin folder, then re-run pdl install-menubar."
        )
        raise typer.Exit(1)
    script = plugin_dir / PLUGIN_FILENAME
    verb = "Updated" if script.exists() else "Installed"
    try:
        pdl = pdl_executable()
    except RuntimeError as exc:
        console.print(f"[bold red]Error:[/] {exc}")
        raise typer.Exit(1) from None
    # Capture the user's PATH now, while it's a real shell's, for the plugin to reuse.
    # Relative and empty entries would resolve against SwiftBar's working directory.
    entries = [p for p in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(p)]
    path = os.pathsep.join([str(Path(pdl).parent), *entries])
    script.write_text(plugin_script(pdl, path))
    script.chmod(0o755)
    console.print(f"[green]✓[/] {verb} the pydatalake menubar plugin ({script})")
    console.print("It refreshes every 10 minutes; click [bold]Check now[/bold] to refresh sooner.")


@app.command(name="uninstall-menubar", rich_help_panel="integrations")
def uninstall_menubar() -> None:
    """Remove the pydatalake menubar plugin from SwiftBar."""
    if sys.platform != "darwin":
        console.print("[dim]–[/] Nothing to remove: the menubar is macOS only.")
        return
    plugin_dir = swiftbar_plugin_dir()
    if plugin_dir is None or not (script := plugin_dir / PLUGIN_FILENAME).exists():
        console.print("[dim]–[/] No pydatalake menubar plugin found")
        return
    script.unlink()
    console.print(f"[green]✓[/] Removed the pydatalake menubar plugin ({script})")


@app.command(name="menubar-reconnect", hidden=True)
def menubar_reconnect(
    connection: Annotated[str, typer.Argument(help="databricks, aws, or bigquery")],
) -> None:
    """Re-authenticate *connection* for the menubar's Reconnect item, then refresh it."""
    if connection not in _CLI_CONNECTION_NAMES.values():
        console.print(f"[bold red]Error:[/] unknown connection {connection!r}")
        raise typer.Exit(2)
    auth = subprocess.run([pdl_executable(), "auth", "-c", connection], check=False)
    # Refresh whether or not auth worked, so the menu shows the real state.
    try:
        subprocess.run(["open", "-g", f"swiftbar://refreshplugin?name={PLUGIN_NAME}"], check=False)
    except OSError:  # no ``open`` off macOS
        pass
    raise typer.Exit(auth.returncode)
