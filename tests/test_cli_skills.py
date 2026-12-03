"""Tests for agent skill install-skills, uninstall-skills, toggle-on, and toggle-off commands."""

from pathlib import Path
from unittest.mock import patch

import pytest
import typer

from pydatalake._skill_sync import (
    _CLI_SKILL_DIR,
    _CURSOR_RULE_NAME,
    _LEGACY_COMMAND_NAME,
    _LEGACY_SKILL_NAMES,
    _LIB_SKILL_DIR,
    _install_skill,
    _skill_targets,
)
from pydatalake.cli.integrations.skills import (
    install_skills,
    toggle_off,
    toggle_on,
    uninstall_skills,
)

_LIB = ("pydatalake-lib", _LIB_SKILL_DIR)
_CLI = ("pydatalake-cli", _CLI_SKILL_DIR)


def _targets(claude_skills, cursor_skills):
    """Build the per-target skill-list structure: both targets get lib + cli."""
    return [
        ("Claude Code", claude_skills, [_LIB, _CLI]),
        ("Cursor", cursor_skills, [_LIB, _CLI]),
    ]


def seed_legacy(skills_dir):
    """Create legacy skill dirs and command file under *skills_dir*'s parent."""
    for name in _LEGACY_SKILL_NAMES:
        d = skills_dir / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text("old")

    cmd_dir = skills_dir.parent / "commands"
    cmd_dir.mkdir(parents=True, exist_ok=True)
    (cmd_dir / _LEGACY_COMMAND_NAME).write_text("old")


# ---------------------------------------------------------------------------
# install-skills: creates dirs and copies files (both targets)
# ---------------------------------------------------------------------------


def test_install_skills_creates_dirs_and_copies(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    skill_targets = _targets(claude_skills, cursor_skills)

    with (
        patch("pydatalake.cli.integrations.skills.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
    ):
        install_skills(claude=False, cursor=False)

    # Both targets receive the library skill and the CLI skill.
    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert (claude_skills / "pydatalake-lib" / ".version").read_text() == "0.2.5"
    assert (claude_skills / "pydatalake-cli" / "SKILL.md").is_file()
    assert (cursor_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert (cursor_skills / "pydatalake-cli" / "SKILL.md").is_file()
    assert (cursor_skills / "pydatalake-cli" / "references" / "cli_ref.md").is_file()

    output = capsys.readouterr().err
    assert "Claude Code" in output
    assert "Cursor" in output


# ---------------------------------------------------------------------------
# install-skills: --claude flag installs only for Claude Code
# ---------------------------------------------------------------------------


def test_install_skills_claude_only(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    skill_targets = _targets(claude_skills, cursor_skills)

    with (
        patch("pydatalake.cli.integrations.skills.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
    ):
        install_skills(claude=True, cursor=False)

    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert not cursor_skills.exists()

    output = capsys.readouterr().err
    assert "Claude Code" in output


# ---------------------------------------------------------------------------
# install-skills: --cursor flag installs only for Cursor (lib + cli)
# ---------------------------------------------------------------------------


def test_install_skills_cursor_only(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    skill_targets = _targets(claude_skills, cursor_skills)

    with (
        patch("pydatalake.cli.integrations.skills.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
    ):
        install_skills(claude=False, cursor=True)

    assert (cursor_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert (cursor_skills / "pydatalake-cli" / "SKILL.md").is_file()
    assert not claude_skills.exists()

    output = capsys.readouterr().err
    assert "Cursor" in output


# ---------------------------------------------------------------------------
# install-skills: both flags together
# ---------------------------------------------------------------------------


def test_install_skills_both_flags(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    skill_targets = _targets(claude_skills, cursor_skills)

    with (
        patch("pydatalake.cli.integrations.skills.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
    ):
        install_skills(claude=True, cursor=True)

    output = capsys.readouterr().err
    assert "Claude Code" in output
    assert "Cursor" in output


# ---------------------------------------------------------------------------
# install-skills: removes legacy skill dirs and command file
# ---------------------------------------------------------------------------


def test_install_skills_removes_legacy_artifacts(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    skill_targets = _targets(claude_skills, cursor_skills)

    for sd in [claude_skills, cursor_skills]:
        seed_legacy(sd)

    with (
        patch("pydatalake.cli.integrations.skills.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
    ):
        install_skills(claude=False, cursor=False)

    for sd in [claude_skills, cursor_skills]:
        for name in _LEGACY_SKILL_NAMES:
            assert not (sd / name).exists()
        assert not (sd.parent / "commands" / _LEGACY_COMMAND_NAME).exists()
        assert (sd / "pydatalake-lib" / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# uninstall-skills: removes both targets when no flags
# ---------------------------------------------------------------------------


def test_uninstall_skills_removes_both(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    skill_targets = _targets(claude_skills, cursor_skills)

    _install_skill(claude_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-cli", _CLI_SKILL_DIR, "0.2.5")

    with patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets):
        uninstall_skills(claude=False, cursor=False)

    assert not (claude_skills / "pydatalake-lib").exists()
    assert not (cursor_skills / "pydatalake-lib").exists()
    assert not (cursor_skills / "pydatalake-cli").exists()

    output = capsys.readouterr().err
    assert "Claude Code" in output
    assert "Cursor" in output


# ---------------------------------------------------------------------------
# uninstall-skills: --claude flag removes only Claude Code
# ---------------------------------------------------------------------------


def test_uninstall_skills_claude_only(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    skill_targets = _targets(claude_skills, cursor_skills)

    _install_skill(claude_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")

    with patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets):
        uninstall_skills(claude=True, cursor=False)

    assert not (claude_skills / "pydatalake-lib").exists()
    assert (cursor_skills / "pydatalake-lib" / "SKILL.md").is_file()

    output = capsys.readouterr().err
    assert "Claude Code" in output


# ---------------------------------------------------------------------------
# uninstall-skills: --cursor flag removes only Cursor (both skills)
# ---------------------------------------------------------------------------


def test_uninstall_skills_cursor_only(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    skill_targets = _targets(claude_skills, cursor_skills)

    _install_skill(claude_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-cli", _CLI_SKILL_DIR, "0.2.5")

    with patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets):
        uninstall_skills(claude=False, cursor=True)

    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert not (cursor_skills / "pydatalake-lib").exists()
    assert not (cursor_skills / "pydatalake-cli").exists()

    output = capsys.readouterr().err
    assert "Cursor" in output


# ---------------------------------------------------------------------------
# uninstall-skills: both flags together
# ---------------------------------------------------------------------------


def test_uninstall_skills_both_flags(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    skill_targets = _targets(claude_skills, cursor_skills)

    _install_skill(claude_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-cli", _CLI_SKILL_DIR, "0.2.5")

    with patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets):
        uninstall_skills(claude=True, cursor=True)

    assert not (claude_skills / "pydatalake-lib").exists()
    assert not (cursor_skills / "pydatalake-lib").exists()
    assert not (cursor_skills / "pydatalake-cli").exists()

    output = capsys.readouterr().err
    assert "Claude Code" in output
    assert "Cursor" in output


# ---------------------------------------------------------------------------
# uninstall-skills: nothing to remove
# ---------------------------------------------------------------------------


def test_uninstall_skills_nothing_to_remove(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    skill_targets = _targets(claude_skills, cursor_skills)

    with patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets):
        uninstall_skills(claude=False, cursor=False)

    output = capsys.readouterr().err
    assert "No pydatalake skill found" in output


# ---------------------------------------------------------------------------
# uninstall-skills: removes legacy artifacts
# ---------------------------------------------------------------------------


def test_uninstall_skills_removes_legacy_artifacts(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    skill_targets = _targets(claude_skills, cursor_skills)

    for sd in [claude_skills, cursor_skills]:
        seed_legacy(sd)

    with patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets):
        uninstall_skills(claude=False, cursor=False)

    for sd in [claude_skills, cursor_skills]:
        for name in _LEGACY_SKILL_NAMES:
            assert not (sd / name).exists()
        assert not (sd.parent / "commands" / _LEGACY_COMMAND_NAME).exists()


# ---------------------------------------------------------------------------
# uninstall-skills: surfaces permission errors
# ---------------------------------------------------------------------------


def test_uninstall_skills_permission_error(tmp_path):
    claude_skills = tmp_path / ".claude" / "skills"
    claude_skills.mkdir(parents=True)
    skill_targets = [("Claude Code", claude_skills, [_LIB])]

    _install_skill(claude_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")

    with (
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
        patch(
            "pydatalake.cli.integrations.skills._uninstall_skill",
            side_effect=PermissionError("denied"),
        ),
        pytest.raises(typer.Exit),
    ):
        uninstall_skills(claude=False, cursor=False)


# ---------------------------------------------------------------------------
# toggle-on: delegates to install_skills
# ---------------------------------------------------------------------------


def test_toggle_on_delegates_to_install(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    skill_targets = _targets(claude_skills, cursor_skills)

    with (
        patch("pydatalake.cli.integrations.skills.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
    ):
        toggle_on(claude=False, cursor=False)

    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert (claude_skills / "pydatalake-lib" / ".version").read_text() == "0.2.5"
    assert (cursor_skills / "pydatalake-cli" / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# toggle-off: delegates to uninstall_skills
# ---------------------------------------------------------------------------


def test_toggle_off_delegates_to_uninstall(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    skill_targets = _targets(claude_skills, cursor_skills)

    _install_skill(claude_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-cli", _CLI_SKILL_DIR, "0.2.5")

    with patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets):
        toggle_off(claude=False, cursor=False)

    assert not (claude_skills / "pydatalake-lib").exists()
    assert not (cursor_skills / "pydatalake-lib").exists()
    assert not (cursor_skills / "pydatalake-cli").exists()


# ---------------------------------------------------------------------------
# _skill_targets: default scope is global (home-based paths)
# ---------------------------------------------------------------------------


def test_skill_targets_default_is_global(tmp_path):
    with patch.object(Path, "home", return_value=tmp_path):
        targets = _skill_targets()

    assert targets == [
        ("Claude Code", tmp_path / ".claude" / "skills", [_LIB, _CLI]),
        ("Cursor", tmp_path / ".cursor" / "skills", [_LIB, _CLI]),
    ]


# ---------------------------------------------------------------------------
# _skill_targets: project scope returns CWD-based paths
# ---------------------------------------------------------------------------


def test_skill_targets_project_scope(tmp_path):
    with patch.object(Path, "cwd", return_value=tmp_path):
        targets = _skill_targets("project")

    assert targets == [
        ("Claude Code", tmp_path / ".claude" / "skills", [_LIB, _CLI]),
        ("Cursor", tmp_path / ".cursor" / "skills", [_LIB, _CLI]),
    ]


# ---------------------------------------------------------------------------
# install-skills --scope project: installs to project dirs
# ---------------------------------------------------------------------------


def test_install_skills_project_scope(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    skill_targets = _targets(claude_skills, cursor_skills)

    with (
        patch("pydatalake.cli.integrations.skills.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
    ):
        install_skills(claude=False, cursor=False, scope="project")

    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert (claude_skills / "pydatalake-lib" / ".version").read_text() == "0.2.5"
    assert (cursor_skills / "pydatalake-cli" / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# uninstall-skills --scope project: removes from project dirs
# ---------------------------------------------------------------------------


def test_uninstall_skills_project_scope(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    skill_targets = _targets(claude_skills, cursor_skills)

    _install_skill(claude_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-cli", _CLI_SKILL_DIR, "0.2.5")

    with patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets):
        uninstall_skills(claude=False, cursor=False, scope="project")

    assert not (claude_skills / "pydatalake-lib").exists()
    assert not (cursor_skills / "pydatalake-lib").exists()
    assert not (cursor_skills / "pydatalake-cli").exists()


# ---------------------------------------------------------------------------
# toggle-on --scope project: delegates correctly
# ---------------------------------------------------------------------------


def test_toggle_on_project_scope(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    skill_targets = _targets(claude_skills, cursor_skills)

    with (
        patch("pydatalake.cli.integrations.skills.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
    ):
        toggle_on(claude=False, cursor=False, scope="project")

    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert (cursor_skills / "pydatalake-cli" / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# toggle-off --scope project: delegates correctly
# ---------------------------------------------------------------------------


def test_toggle_off_project_scope(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    skill_targets = _targets(claude_skills, cursor_skills)

    _install_skill(claude_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")
    _install_skill(cursor_skills / "pydatalake-lib", _LIB_SKILL_DIR, "0.2.5")

    with patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets):
        toggle_off(claude=False, cursor=False, scope="project")

    assert not (claude_skills / "pydatalake-lib").exists()
    assert not (cursor_skills / "pydatalake-lib").exists()


# ---------------------------------------------------------------------------
# install-skills: creates skills dir when it doesn't exist
# ---------------------------------------------------------------------------


def test_install_skills_creates_skills_dir(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    skill_targets = [("Claude Code", claude_skills, [_LIB])]

    assert not claude_skills.exists()

    with (
        patch("pydatalake.cli.integrations.skills.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
    ):
        install_skills(claude=False, cursor=False, scope="project")

    assert claude_skills.is_dir()
    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert (claude_skills / "pydatalake-lib" / ".version").read_text() == "0.2.5"


# ---------------------------------------------------------------------------
# install-skills: Cursor gets the rule, Claude does not
# ---------------------------------------------------------------------------


def test_install_skills_writes_cursor_rule(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    skill_targets = _targets(claude_skills, cursor_skills)

    with (
        patch("pydatalake.cli.integrations.skills.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
    ):
        install_skills(claude=False, cursor=False)

    assert (cursor_skills.parent / "rules" / _CURSOR_RULE_NAME).is_file()
    assert not (claude_skills.parent / "rules").exists()


def test_install_skills_claude_only_writes_no_rule(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    skill_targets = _targets(claude_skills, cursor_skills)

    with (
        patch("pydatalake.cli.integrations.skills.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets),
    ):
        install_skills(claude=True, cursor=False)

    assert not (claude_skills.parent / "rules").exists()
    assert not cursor_skills.exists()


# ---------------------------------------------------------------------------
# uninstall-skills: removes our rule but leaves co-located user rules
# ---------------------------------------------------------------------------


def test_uninstall_skills_removes_only_our_cursor_rule(tmp_path, capsys):
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    skill_targets = _targets(claude_skills, cursor_skills)

    _install_skill(cursor_skills / "pydatalake-cli", _CLI_SKILL_DIR, "0.2.5")
    rules_dir = cursor_skills.parent / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / _CURSOR_RULE_NAME).write_text("ours")
    (rules_dir / "my-own.mdc").write_text("user rule")

    with patch("pydatalake.cli.integrations.skills._skill_targets", return_value=skill_targets):
        uninstall_skills(claude=False, cursor=True)

    assert not (rules_dir / _CURSOR_RULE_NAME).exists()
    assert (rules_dir / "my-own.mdc").read_text() == "user rule"
