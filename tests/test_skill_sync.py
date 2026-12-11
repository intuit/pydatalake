"""Tests for pydatalake._skill_sync — core sync logic (no CLI deps)."""

import logging
from pathlib import Path
from unittest.mock import patch

from pydatalake import _skill_sync
from pydatalake._skill_sync import (
    _CLI_SKILL_DIR,
    _CURSOR_RULE_NAME,
    _LEGACY_COMMAND_NAME,
    _LEGACY_SKILL_NAMES,
    _LIB_SKILL_DIR,
    _auto_scope,
    sync_skills,
)


def seed_legacy(skills_dir):
    """Create legacy skill dirs and command file under *skills_dir*'s parent."""
    for name in _LEGACY_SKILL_NAMES:
        d = skills_dir / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text("old")

    cmd_dir = skills_dir.parent / "commands"
    cmd_dir.mkdir(parents=True, exist_ok=True)
    (cmd_dir / _LEGACY_COMMAND_NAME).write_text("old")


def _make_targets(tmp_path):
    """Create temp dirs mimicking skills directories and return targets list.

    Claude Code gets ``pydatalake-lib`` only; Cursor gets both ``pydatalake-lib`` and
    ``pydatalake-cli``.
    """
    claude_skills = tmp_path / ".claude" / "skills"
    cursor_skills = tmp_path / ".cursor" / "skills"
    claude_skills.mkdir(parents=True)
    cursor_skills.mkdir(parents=True)
    return [
        ("Claude Code", claude_skills, [("pydatalake-lib", _LIB_SKILL_DIR)]),
        (
            "Cursor",
            cursor_skills,
            [("pydatalake-lib", _LIB_SKILL_DIR), ("pydatalake-cli", _CLI_SKILL_DIR)],
        ),
    ]


# ---------------------------------------------------------------------------
# sync_skills: copies skill when dir exists and version is missing
# ---------------------------------------------------------------------------


def test_sync_copies_when_version_missing(tmp_path):
    targets = _make_targets(tmp_path)

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="0.2.5a0"),
    ):
        sync_skills()

    for _label, skills_dir, skills in targets:
        for name, source in skills:
            dest = skills_dir / name
            skill_md = dest / "SKILL.md"
            version_file = dest / ".version"
            assert skill_md.is_file()
            assert version_file.read_text() == "0.2.5"
            assert skill_md.read_text() == (source / "SKILL.md").read_text()
            assert (dest / "references").is_dir()


def test_sync_claude_gets_lib_only_cursor_gets_both(tmp_path):
    targets = _make_targets(tmp_path)

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills()

    claude_skills = targets[0][1]
    cursor_skills = targets[1][1]

    # Claude: library skill only, no CLI skill.
    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert not (claude_skills / "pydatalake-cli").exists()

    # Cursor: both skills, each with its own SKILL.md.
    assert (cursor_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert (cursor_skills / "pydatalake-cli" / "SKILL.md").is_file()
    assert (cursor_skills / "pydatalake-cli" / "references" / "cli_ref.md").is_file()


def test_sync_lib_skill_identical_across_tools(tmp_path):
    targets = _make_targets(tmp_path)

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills()

    claude_lib = targets[0][1] / "pydatalake-lib" / "SKILL.md"
    cursor_lib = targets[1][1] / "pydatalake-lib" / "SKILL.md"
    assert claude_lib.read_text() == cursor_lib.read_text()


# ---------------------------------------------------------------------------
# sync_skills: skips when version matches
# ---------------------------------------------------------------------------


def test_sync_skips_when_version_matches(tmp_path):
    targets = _make_targets(tmp_path)
    claude_skills = targets[0][1]

    dest = claude_skills / "pydatalake-lib"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "SKILL.md").write_text("old content")
    (dest / ".version").write_text("0.2.5")

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="0.2.5a0"),
    ):
        sync_skills()

    assert (dest / "SKILL.md").read_text() == "old content"


# ---------------------------------------------------------------------------
# sync_skills: updates when version is outdated
# ---------------------------------------------------------------------------


def test_sync_updates_when_version_outdated(tmp_path):
    targets = _make_targets(tmp_path)
    claude_skills = targets[0][1]

    dest = claude_skills / "pydatalake-lib"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "SKILL.md").write_text("old content")
    (dest / ".version").write_text("0.1.0")

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="0.2.5a0"),
    ):
        sync_skills()

    assert (dest / "SKILL.md").read_text() == (_LIB_SKILL_DIR / "SKILL.md").read_text()
    assert (dest / ".version").read_text() == "0.2.5"


# ---------------------------------------------------------------------------
# sync_skills: removes the pre-split `pydatalake` dir as legacy
# ---------------------------------------------------------------------------


def test_sync_removes_legacy_bundled_skill(tmp_path):
    targets = _make_targets(tmp_path)
    cursor_skills = targets[1][1]

    # Simulate an existing pre-split install: a `pydatalake` dir with old content.
    old = cursor_skills / "pydatalake"
    old.mkdir(parents=True)
    (old / "SKILL.md").write_text("bundled v0.26 content")
    (old / ".version").write_text("0.26.5")

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills()

    assert not old.exists()
    assert (cursor_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert (cursor_skills / "pydatalake-cli" / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# sync_skills: skips when skills dir doesn't exist
# ---------------------------------------------------------------------------


def test_sync_skips_when_dir_missing(tmp_path):
    nonexistent = tmp_path / "nonexistent" / "skills"
    targets = [("Test", nonexistent, [("pydatalake-lib", _LIB_SKILL_DIR)])]

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="0.2.5a0"),
    ):
        sync_skills()

    assert not nonexistent.exists()


# ---------------------------------------------------------------------------
# sync_skills: swallows permission errors silently
# ---------------------------------------------------------------------------


def test_sync_swallows_permission_error(tmp_path):
    targets = _make_targets(tmp_path)

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="0.2.5a0"),
        patch("pydatalake._skill_sync.shutil.copytree", side_effect=PermissionError("denied")),
    ):
        sync_skills()  # should not raise


# ---------------------------------------------------------------------------
# sync_skills: swallows version lookup errors
# ---------------------------------------------------------------------------


def test_sync_returns_on_version_error():
    with patch("pydatalake._skill_sync.pkg_version", side_effect=Exception("not found")):
        sync_skills()  # should not raise


# ---------------------------------------------------------------------------
# sync_skills: removes legacy skill dirs and command file
# ---------------------------------------------------------------------------


def test_sync_removes_legacy_artifacts(tmp_path):
    targets = _make_targets(tmp_path)

    for _label, sd, _skills in targets:
        seed_legacy(sd)

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="0.2.5a0"),
    ):
        sync_skills()

    for _label, sd, _skills in targets:
        for name in _LEGACY_SKILL_NAMES:
            assert not (sd / name).exists()
        assert not (sd.parent / "commands" / _LEGACY_COMMAND_NAME).exists()


# ---------------------------------------------------------------------------
# sync_skills: normalizes pre-release version to major.minor.patch
# ---------------------------------------------------------------------------


def test_sync_normalizes_prerelease_version(tmp_path):
    claude_skills = tmp_path / ".claude" / "skills"
    claude_skills.mkdir(parents=True)
    targets = [("Claude Code", claude_skills, [("pydatalake-lib", _LIB_SKILL_DIR)])]

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="0.3.8a1+8f55e86"),
    ):
        sync_skills()

    assert (claude_skills / "pydatalake-lib" / ".version").read_text() == "0.3.8"


# ---------------------------------------------------------------------------
# sync_skills: skips when pre-release matches existing normalized version
# ---------------------------------------------------------------------------


def test_sync_skips_when_prerelease_matches_normalized(tmp_path):
    claude_skills = tmp_path / ".claude" / "skills"
    dest = claude_skills / "pydatalake-lib"
    dest.mkdir(parents=True)
    (dest / "SKILL.md").write_text("existing content")
    (dest / ".version").write_text("0.3.8")
    targets = [("Claude Code", claude_skills, [("pydatalake-lib", _LIB_SKILL_DIR)])]

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="0.3.8a1+8f55e86"),
    ):
        sync_skills()

    assert (dest / "SKILL.md").read_text() == "existing content"


# ---------------------------------------------------------------------------
# sync_skills("global"): syncs to home-based paths
# ---------------------------------------------------------------------------


def test_sync_global_scope(tmp_path):
    claude_skills = tmp_path / ".claude" / "skills"
    claude_skills.mkdir(parents=True)

    with (
        patch.object(Path, "home", return_value=tmp_path),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills("global")

    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert (claude_skills / "pydatalake-lib" / ".version").read_text() == "1.0.0"


# ---------------------------------------------------------------------------
# sync_skills("project"): syncs to CWD-based paths
# ---------------------------------------------------------------------------


def test_sync_project_scope(tmp_path):
    claude_skills = tmp_path / ".claude" / "skills"
    claude_skills.mkdir(parents=True)

    with (
        patch.object(Path, "cwd", return_value=tmp_path),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills("project")

    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()
    assert (claude_skills / "pydatalake-lib" / ".version").read_text() == "1.0.0"


# ---------------------------------------------------------------------------
# sync_skills("project"): logs skip when skills dir missing
# ---------------------------------------------------------------------------


def test_sync_project_logs_skip(tmp_path, caplog):
    with (
        patch.object(Path, "cwd", return_value=tmp_path),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
        caplog.at_level(logging.DEBUG, logger="pydatalake"),
    ):
        sync_skills("project")

    assert any("Skipping" in r.message and "not found" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# sync_skills("project"): logs update on version change
# ---------------------------------------------------------------------------


def test_sync_project_logs_update(tmp_path, caplog):
    claude_skills = tmp_path / ".claude" / "skills"
    claude_skills.mkdir(parents=True)

    with (
        patch.object(Path, "cwd", return_value=tmp_path),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
        caplog.at_level(logging.DEBUG, logger="pydatalake"),
    ):
        sync_skills("project")

    assert any("Synced" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# _auto_scope: returns "project" when VIRTUAL_ENV is set
# ---------------------------------------------------------------------------


def test_auto_scope_in_venv():
    with patch.dict("os.environ", {"VIRTUAL_ENV": "/some/venv"}):
        assert _auto_scope() == "project"


# ---------------------------------------------------------------------------
# _auto_scope: returns "global" when VIRTUAL_ENV is not set
# ---------------------------------------------------------------------------


def test_auto_scope_outside_venv(monkeypatch):
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    assert _auto_scope() == "global"


# ---------------------------------------------------------------------------
# sync_skills(_auto_scope()): syncs project paths inside venv
# ---------------------------------------------------------------------------


def test_sync_uses_auto_scope_in_venv(tmp_path):
    claude_skills = tmp_path / ".claude" / "skills"
    claude_skills.mkdir(parents=True)

    with (
        patch.dict("os.environ", {"VIRTUAL_ENV": "/some/venv"}),
        patch.object(Path, "cwd", return_value=tmp_path),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills(scope=_auto_scope())

    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# sync_skills(_auto_scope()): syncs global paths outside venv
# ---------------------------------------------------------------------------


def test_sync_uses_auto_scope_outside_venv(tmp_path, monkeypatch):
    claude_skills = tmp_path / ".claude" / "skills"
    claude_skills.mkdir(parents=True)

    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    with (
        patch.object(Path, "home", return_value=tmp_path),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills(scope=_auto_scope())

    assert (claude_skills / "pydatalake-lib" / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# sync_skills: writes the Cursor rule for Cursor only, not Claude
# ---------------------------------------------------------------------------


def test_sync_writes_cursor_rule_only_for_cursor(tmp_path):
    targets = _make_targets(tmp_path)

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills()

    claude_skills = targets[0][1]
    cursor_skills = targets[1][1]

    cursor_rule = cursor_skills.parent / "rules" / _CURSOR_RULE_NAME
    assert cursor_rule.is_file()
    assert cursor_rule.read_text() == _skill_sync.cursor_rule.read_text()

    # Claude must NOT receive any rules file.
    assert not (claude_skills.parent / "rules").exists()


# ---------------------------------------------------------------------------
# sync_skills: re-syncs the Cursor rule only on a version change
# ---------------------------------------------------------------------------


def test_sync_cursor_rule_version_gated(tmp_path):
    targets = _make_targets(tmp_path)
    cursor_rule = targets[1][1].parent / "rules" / _CURSOR_RULE_NAME

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills()

    # Tamper with the installed rule; a same-version sync must NOT overwrite it.
    cursor_rule.write_text("tampered")
    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills()
    assert cursor_rule.read_text() == "tampered"

    # A new version refreshes it back to source content.
    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.1.0"),
    ):
        sync_skills()
    assert cursor_rule.read_text() == _skill_sync.cursor_rule.read_text()


# ---------------------------------------------------------------------------
# sync_skills: a site module can replace or add skills and the Cursor rule
# ---------------------------------------------------------------------------


def _site_skill(tmp_path, name):
    source = tmp_path / "site" / name
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text(f"site {name}")
    return source


def test_sync_uses_replaced_and_added_skills(tmp_path, monkeypatch):
    cursor_skills = tmp_path / ".cursor" / "skills"
    cursor_skills.mkdir(parents=True)
    monkeypatch.setitem(
        _skill_sync.skills,
        "Cursor",
        {
            "pydatalake-lib": _LIB_SKILL_DIR,
            "pydatalake-cli": _site_skill(tmp_path, "pydatalake-cli"),
            "acme-extra": _site_skill(tmp_path, "acme-extra"),
        },
    )

    with (
        patch.object(Path, "home", return_value=tmp_path),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills("global")

    assert (cursor_skills / "pydatalake-cli" / "SKILL.md").read_text() == "site pydatalake-cli"
    assert (cursor_skills / "acme-extra" / "SKILL.md").read_text() == "site acme-extra"
    assert (cursor_skills / "pydatalake-lib" / "SKILL.md").is_file()


def test_sync_uses_replaced_cursor_rule(tmp_path, monkeypatch):
    rule = tmp_path / "site.mdc"
    rule.write_text("site rule")
    monkeypatch.setattr(_skill_sync, "cursor_rule", rule)
    targets = _make_targets(tmp_path)

    with (
        patch("pydatalake._skill_sync._skill_targets", return_value=targets),
        patch("pydatalake._skill_sync.pkg_version", return_value="1.0.0"),
    ):
        sync_skills()

    assert (targets[1][1].parent / "rules" / _CURSOR_RULE_NAME).read_text() == "site rule"
