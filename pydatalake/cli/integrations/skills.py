"""Agent skill install-skills, uninstall-skills, toggle-on, and toggle-off commands."""

from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Annotated

import typer

from pydatalake._constants import PACKAGE_NAME
from pydatalake._skill_sync import (
    _AUTO_SYNC_NOTE,
    _CURSOR_LABEL,
    ScopeStr,
    _auto_scope,
    _cleanup_legacy,
    _filter_targets,
    _install_cursor_rule,
    _install_skill,
    _release_version,
    _skill_targets,
    _uninstall_cursor_rule,
    _uninstall_skill,
)
from pydatalake.cli import app, console
from pydatalake.cli._internal.connection_status import (
    print_info_footer,
    print_status_panel,
)


def _remove_skill_or_exit(dest: Path, name: str, label: str) -> bool:
    """Remove the skill at *dest*, reporting success. Exit(1) on permission denial."""
    try:
        if _uninstall_skill(dest):
            console.print(f"[green]✓[/] Uninstalled {name} skill for {label}")
            return True
    except PermissionError:
        console.print(f"[bold red]Error:[/] permission denied removing {dest}")
        raise typer.Exit(1) from None
    return False


@app.command(name="install-skills", rich_help_panel="integrations")
def install_skills(
    claude: Annotated[bool, typer.Option(help="Install for Claude Code only")] = False,
    cursor: Annotated[bool, typer.Option(help="Install for Cursor only")] = False,
    scope: Annotated[
        ScopeStr | None,
        typer.Option(help="Install scope: global (~/) or project (./)", show_default="auto"),
    ] = None,
) -> None:
    """Install pydatalake agent skills for Claude Code and Cursor. (alias: toggle-on)"""
    if scope is None:
        scope = _auto_scope()

    try:
        current_version = _release_version(pkg_version(PACKAGE_NAME))
    except Exception:
        console.print("[bold red]Error:[/] could not determine package version.")
        raise typer.Exit(1) from None

    targets = _filter_targets(_skill_targets(scope), claude=claude, cursor=cursor)

    for label, skills_dir, skills in targets:
        skills_dir.mkdir(parents=True, exist_ok=True)
        _cleanup_legacy(skills_dir)
        for name, source in skills:
            if not source.is_dir():
                console.print(f"[bold red]Error:[/] skill source not found at {source}")
                raise typer.Exit(1)
            dest = skills_dir / name
            _install_skill(dest, source, current_version)
            console.print(f"[green]✓[/] Installed {name} skill for {label}: {dest / 'SKILL.md'}")
        if label == _CURSOR_LABEL:
            rule = _install_cursor_rule(skills_dir, current_version)
            if rule is not None:
                console.print(f"[green]✓[/] Installed pydatalake Cursor rule: {rule}")
    print_status_panel(console, force=True)
    print_info_footer(console)


@app.command(name="toggle-on", hidden=True)
def toggle_on(
    claude: Annotated[bool, typer.Option(help="Install for Claude Code only")] = False,
    cursor: Annotated[bool, typer.Option(help="Install for Cursor only")] = False,
    scope: Annotated[
        ScopeStr | None,
        typer.Option(help="Install scope: global (~/) or project (./)", show_default="auto"),
    ] = None,
) -> None:
    """Alias for install-skills."""
    install_skills(claude=claude, cursor=cursor, scope=scope)


@app.command(name="uninstall-skills", rich_help_panel="integrations")
def uninstall_skills(
    claude: Annotated[bool, typer.Option(help="Uninstall for Claude Code only")] = False,
    cursor: Annotated[bool, typer.Option(help="Uninstall for Cursor only")] = False,
    scope: Annotated[
        ScopeStr | None,
        typer.Option(help="Uninstall scope: global (~/) or project (./)", show_default="auto"),
    ] = None,
) -> None:
    """Uninstall pydatalake agent skills from Claude Code and Cursor. (alias: toggle-off)"""
    if scope is None:
        scope = _auto_scope()

    targets = _filter_targets(_skill_targets(scope), claude=claude, cursor=cursor)

    removed_any = False
    for label, skills_dir, skills in targets:
        if not skills_dir.is_dir():
            console.print(f"[dim]–[/] No pydatalake skill found for {label}")
            continue
        _cleanup_legacy(skills_dir)
        removed_label = False
        for name, _source in skills:
            removed_label |= _remove_skill_or_exit(skills_dir / name, name, label)
        if label == _CURSOR_LABEL and _uninstall_cursor_rule(skills_dir):
            console.print(f"[green]✓[/] Removed pydatalake Cursor rule for {label}")
            removed_label = True
        removed_any |= removed_label
        if not removed_label:
            console.print(f"[dim]–[/] No pydatalake skill found for {label}")

    style = "yellow" if removed_any else "dim"
    console.print(f"[{style}]{_AUTO_SYNC_NOTE}[/]")


@app.command(name="toggle-off", hidden=True)
def toggle_off(
    claude: Annotated[bool, typer.Option(help="Uninstall for Claude Code only")] = False,
    cursor: Annotated[bool, typer.Option(help="Uninstall for Cursor only")] = False,
    scope: Annotated[
        ScopeStr | None,
        typer.Option(help="Uninstall scope: global (~/) or project (./)", show_default="auto"),
    ] = None,
) -> None:
    """Alias for uninstall-skills."""
    uninstall_skills(claude=claude, cursor=cursor, scope=scope)
