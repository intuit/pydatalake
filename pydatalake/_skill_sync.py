"""Core agent skill sync logic — no CLI dependencies (typer/rich)."""

import logging
import os
import shutil
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Literal

from pydatalake._constants import PACKAGE_NAME

_logger = logging.getLogger("pydatalake")

ScopeStr = Literal["global", "project"]

_AGENTS_SOURCE_ROOT = Path(__file__).resolve().parent / ".agents"
_SKILLS_SOURCE_ROOT = _AGENTS_SOURCE_ROOT / "skills"
_LIB_SKILL_DIR = _SKILLS_SOURCE_ROOT / "pydatalake-lib"
_CLI_SKILL_DIR = _SKILLS_SOURCE_ROOT / "pydatalake-cli"

# A target is (label, skills_subdir, skills) where ``skills`` is the list of
# (installed-dir-name, source-dir) pairs that target should receive. Both targets
# get the library skill (Python API) and the CLI skill (terminal commands).
SkillDef = tuple[str, Path]
_SKILL_DEFS: list[tuple[str, Path, list[SkillDef]]] = [
    (
        "Claude Code",
        Path(".claude") / "skills",
        [("pydatalake-lib", _LIB_SKILL_DIR), ("pydatalake-cli", _CLI_SKILL_DIR)],
    ),
    (
        "Cursor",
        Path(".cursor") / "skills",
        [("pydatalake-lib", _LIB_SKILL_DIR), ("pydatalake-cli", _CLI_SKILL_DIR)],
    ),
]

# Cursor-only rule routing data tasks to the pydatalake-cli skill. Written into
# `.cursor/rules/` (sibling of `.cursor/skills/`); see install/uninstall helpers.
_CURSOR_LABEL = "Cursor"
_CLAUDE_LABEL = "Claude Code"
_CURSOR_RULE_SRC = _AGENTS_SOURCE_ROOT / "rules" / "pydatalake.mdc"
_CURSOR_RULE_NAME = "pydatalake.mdc"
_CURSOR_RULE_VERSION_NAME = ".pydatalake.mdc.version"

# Old skill dir names to scrub on sync — ``pydatalake`` was the pre-split bundled skill.
_LEGACY_SKILL_NAMES = ["pydatalake-api", "pydatalake"]
_LEGACY_COMMAND_NAME = "pydatalake.md"
_AUTO_SYNC_NOTE = "Note: skills auto-sync on CLI use. To fully remove, also uninstall the package."


def _auto_scope() -> ScopeStr:
    """Return ``'project'`` inside a virtualenv, ``'global'`` otherwise."""
    return "project" if os.environ.get("VIRTUAL_ENV") else "global"


def _release_version(ver: str) -> str:
    """Return only the major.minor.patch portion of a version string."""
    from packaging.version import Version

    return ".".join(str(x) for x in Version(ver).release)


def _skill_targets(scope: ScopeStr = "global") -> list[tuple[str, Path, list[SkillDef]]]:
    """Return (label, skills_dir, skills) for each agent skill directory."""
    base = Path.home() if scope == "global" else Path.cwd()
    return [(label, base / rel, skills) for label, rel, skills in _SKILL_DEFS]


def _filter_targets(
    all_targets: list[tuple[str, Path, list[SkillDef]]],
    *,
    claude: bool,
    cursor: bool,
) -> list[tuple[str, Path, list[SkillDef]]]:
    """Filter targets by the --claude / --cursor CLI flags."""
    if claude and not cursor:
        return [t for t in all_targets if t[0] == "Claude Code"]
    if cursor and not claude:
        return [t for t in all_targets if t[0] == "Cursor"]
    return all_targets


def _install_skill(dest: Path, source: Path, version: str) -> None:
    """Copy the skill directory at *source* into *dest* (SKILL.md + references/)."""
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(source, dest)
    (dest / ".version").write_text(version)


def _uninstall_skill(dest: Path) -> bool:
    """Remove the skill directory at *dest*. Return True if it existed."""
    if dest.is_dir():
        shutil.rmtree(dest)
        return True
    return False


def _cleanup_legacy(skills_dir: Path) -> None:
    """Remove old pydatalake skill dirs and the legacy slash-command file."""
    for name in _LEGACY_SKILL_NAMES:
        legacy = skills_dir / name
        if legacy.is_dir():
            shutil.rmtree(legacy)

    cmd_file = skills_dir.parent / "commands" / _LEGACY_COMMAND_NAME
    if cmd_file.is_file():
        cmd_file.unlink()


def _cursor_rules_dir(skills_dir: Path) -> Path:
    """Return the ``.cursor/rules`` dir given a ``.cursor/skills`` dir."""
    return skills_dir.parent / "rules"


def _install_cursor_rule(skills_dir: Path, version: str) -> Path | None:
    """Write the Cursor rule into ``.cursor/rules/`` if missing or outdated.

    Returns the rule path when (re)written, ``None`` when skipped (already current
    or source missing). Version-gated via a sibling stamp so it only rewrites on a
    version change, mirroring the skill sync.
    """
    if not _CURSOR_RULE_SRC.is_file():
        return None
    rules_dir = _cursor_rules_dir(skills_dir)
    stamp = rules_dir / _CURSOR_RULE_VERSION_NAME
    dest = rules_dir / _CURSOR_RULE_NAME
    if dest.is_file() and stamp.is_file() and stamp.read_text().strip() == version:
        return None
    rules_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_CURSOR_RULE_SRC, dest)
    stamp.write_text(version)
    return dest


def _uninstall_cursor_rule(skills_dir: Path) -> bool:
    """Remove only our Cursor rule (and its stamp). Return True if it existed.

    Leaves the user's own ``.cursor/rules/`` entries untouched.
    """
    rules_dir = _cursor_rules_dir(skills_dir)
    dest = rules_dir / _CURSOR_RULE_NAME
    existed = dest.is_file()
    if existed:
        dest.unlink()
    stamp = rules_dir / _CURSOR_RULE_VERSION_NAME
    if stamp.is_file():
        stamp.unlink()
    return existed


def sync_skills(scope: ScopeStr = "global") -> None:
    """Install/update agent skill files if the target dirs exist."""
    try:
        current_version = _release_version(pkg_version(PACKAGE_NAME))
    except Exception:
        return

    for label, skills_dir, skills in _skill_targets(scope):
        try:
            if not skills_dir.is_dir():
                _logger.debug("Skipping %s skill sync — %s not found", label, skills_dir)
                continue
            _cleanup_legacy(skills_dir)
            for name, source in skills:
                if not source.is_dir():
                    continue
                dest = skills_dir / name
                version_file = dest / ".version"
                if version_file.is_file() and version_file.read_text().strip() == current_version:
                    continue
                _install_skill(dest, source, current_version)
                _logger.debug("Synced %s %s skill to %s", label, name, dest)
            if label == _CURSOR_LABEL:
                rule = _install_cursor_rule(skills_dir, current_version)
                if rule is not None:
                    _logger.debug("Synced %s pydatalake rule to %s", label, rule)
        except Exception:  # noqa: BLE001, S112 - one unwritable target must not block the rest
            continue
