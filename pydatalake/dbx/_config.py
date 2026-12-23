"""User-level configuration stored in ~/.pydatalake.toml."""

from __future__ import annotations

import re
import tomllib
from typing import Any

from pydatalake._constants import home_dir

CONFIG_PATH = home_dir() / ".pydatalake.toml"

_DATABRICKS_KEYS = {"host", "profile", "cluster_id"}

# TOML basic strings forbid raw control characters (incl. DEL); write them as \uXXXX.
_TOML_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def load_config() -> dict[str, Any]:
    """Load config from ~/.pydatalake.toml. Returns empty dict if missing."""
    if not CONFIG_PATH.is_file():
        return {}
    return tomllib.loads(CONFIG_PATH.read_text())


def _toml_string(value: str) -> str:
    """Quote *value* as a TOML basic string, escaping backslashes, quotes and control chars."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    escaped = _TOML_CONTROL_CHARS.sub(lambda m: f"\\u{ord(m.group()):04x}", escaped)
    return f'"{escaped}"'


def _format_value(value: object) -> str:
    """Format a single TOML value."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return _toml_string(str(value))


def dump_toml(data: dict[str, Any]) -> str:
    """Serialize *data* to TOML text.

    Supports two levels only: top-level scalars and one level of ``[section]``
    tables. A dict-valued *sub*-value (a nested sub-table) cannot be serialized
    and is rejected loudly — silently it would be written as a stringified
    ``repr`` and read back as an unusable string. Use a flat ``<name>_<attr>`` key
    instead. (This guard exists because a nested sub-table once corrupted the
    per-backend auth stamp.)
    """
    lines: list[str] = []
    # Write top-level scalar values first
    for key, value in data.items():
        if not isinstance(value, dict):
            lines.append(f"{key} = {_format_value(value)}")
    # Write sections (nested dicts)
    for key, value in data.items():
        if isinstance(value, dict):
            lines.append(f"\n[{key}]")
            for sub_key, sub_value in value.items():
                if isinstance(sub_value, dict):
                    raise TypeError(
                        f"cannot serialize nested table '{key}.{sub_key}' — "
                        "the writer supports two levels only. Use a flat "
                        f"'{sub_key}_<attr>' key instead."
                    )
                lines.append(f"{sub_key} = {_format_value(sub_value)}")
    return "\n".join(lines) + "\n"


def save_config(data: dict[str, Any]) -> None:
    """Write config to ~/.pydatalake.toml in TOML format (see :func:`dump_toml`)."""
    CONFIG_PATH.write_text(dump_toml(data))


def _migrate_legacy_keys(config: dict[str, Any]) -> dict[str, Any]:
    """Move top-level Databricks keys into config["databricks"]."""
    found = {
        k: config[k] for k in _DATABRICKS_KEYS if k in config and not isinstance(config[k], dict)
    }
    if found:
        dbx = config.setdefault("databricks", {})
        for k, v in found.items():
            dbx.setdefault(k, v)
            del config[k]
    return config


def get(key: str) -> str | None:
    """Get a Databricks config value. Checks [databricks] section first, falls back to top-level."""
    config = load_config()
    value = config.get("databricks", {}).get(key)
    if value is not None:
        return value
    return config.get(key)


def get_section(section: str) -> dict[str, Any]:
    """Get a config section (nested table). Returns empty dict if missing."""
    return load_config().get(section, {})


def update(updates: dict[str, Any]) -> dict[str, Any]:
    """Merge updates into existing config, save, and return the result."""
    config = load_config()
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(config.get(key), dict):
            config[key].update(value)
        else:
            config[key] = value
    _migrate_legacy_keys(config)
    save_config(config)
    return config


def replace_sections(updates: dict[str, Any]) -> dict[str, Any]:
    """Overwrite whole top-level sections (no per-key merge), save, return the result.

    Unlike :func:`update`, each section in *updates* fully replaces the
    existing one, so keys absent from *updates* are dropped. Sections not named
    in *updates* are left untouched. Used by team login so a preset's
    connection sections never inherit stale keys from a previously active team.
    """
    config = load_config()
    for key, value in updates.items():
        config[key] = value
    _migrate_legacy_keys(config)
    save_config(config)
    return config


def get_team() -> str | None:
    """Return the saved team name from ``[cli]``, or None if config was set manually."""
    return load_config().get("cli", {}).get("team")


def set_team(team: str | None) -> None:
    """Persist the team name under ``[cli]``, or clear it when login is done manually."""
    config = load_config()
    cli = config.setdefault("cli", {})
    if team is None:
        cli.pop("team", None)
    else:
        cli["team"] = team
    _migrate_legacy_keys(config)
    save_config(config)


def get_athena_config() -> dict[str, Any]:
    """Return the [athena] section from config, or {} if absent."""
    return load_config().get("athena", {})


def update_athena(updates: dict[str, Any]) -> dict[str, Any]:
    """Merge updates into the [athena] config section, save, and return the full config."""
    return update({"athena": updates})


def get_bigquery_config() -> dict[str, Any]:
    """Return the [bigquery] section from config, or {} if absent."""
    return load_config().get("bigquery", {})


def update_bigquery(updates: dict[str, Any]) -> dict[str, Any]:
    """Merge updates into the [bigquery] config section, save, and return the full config."""
    return update({"bigquery": updates})
