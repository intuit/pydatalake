"""Read and repoint Databricks CLI profiles in ``~/.databrickscfg``.

The Databricks CLI rejects ``auth login --host X --profile P`` when ``P`` already
records a *different* host, with an error naming both URLs and no remedy.  A
workspace rename therefore breaks every saved profile that pinned the old URL.

These helpers let the CLI detect that mismatch up front and explain it, and — only
when the user opts in via ``--reset-profile`` — repoint the profile in place.  The
Databricks SDK owns this file otherwise; nothing here runs implicitly.
"""

import configparser
import os
import shutil
from pathlib import Path

from pydatalake._constants import home_dir
from pydatalake.dbx._host import _token_cache_host_key

#: Default Databricks CLI config file. Owned by the CLI/SDK; we only read it, and
#: write solely on an explicit ``--reset-profile``.
DATABRICKS_CFG_PATH = home_dir() / ".databrickscfg"

#: Environment variable the Databricks CLI uses to override the config file.
_CFG_PATH_ENV = "DATABRICKS_CONFIG_FILE"

#: Suffix for the backup written before any in-place rewrite.
_BACKUP_SUFFIX = ".bak"


def config_path() -> Path:
    """Return the Databricks config file the CLI would use.

    Honours ``DATABRICKS_CONFIG_FILE`` (the documented override) so the
    stale-host check and ``--reset-profile`` act on the same file the
    ``databricks`` CLI will read; falls back to :data:`DATABRICKS_CFG_PATH`.

    Returns
    -------
    Path
        The resolved config file path (``~`` expanded).
    """
    override = os.environ.get(_CFG_PATH_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return DATABRICKS_CFG_PATH


def _read_cfg(path: Path) -> configparser.ConfigParser | None:
    """Parse *path* as INI, returning ``None`` when it cannot be read.

    Parameters
    ----------
    path : Path
        Path to a ``.databrickscfg``-style INI file.

    Returns
    -------
    configparser.ConfigParser | None
        The parsed config, or ``None`` if the file is missing, unreadable, or
        malformed.
    """
    try:
        text = path.read_text()
    except OSError:
        return None

    parser = configparser.ConfigParser()
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    return parser


def profile_host(profile: str, path: Path | None = None) -> str | None:
    """Return the host recorded for *profile*, or ``None`` if unknown.

    Total by design: a missing file, unreadable file, malformed INI, absent
    profile, or absent ``host`` key all yield ``None`` so callers can fail open
    and leave existing behaviour untouched.  Never raises and never writes.

    Parameters
    ----------
    profile : str
        Databricks CLI profile name, e.g. ``"pydatalake-e2e"``.
    path : Path | None
        Config file to read.  Defaults to :func:`config_path`.

    Returns
    -------
    str | None
        The profile's host as written in the file, or ``None`` when unknown.
    """
    parser = _read_cfg(path or config_path())
    if parser is None or not parser.has_option(profile, "host"):
        return None
    return parser.get(profile, "host").strip() or None


def hosts_match(left: str, right: str) -> bool:
    """Return ``True`` when two workspace URLs denote the same host.

    Compares via :func:`~pydatalake.dbx._host._token_cache_host_key`, so scheme
    and trailing-slash differences never read as a mismatch.

    Parameters
    ----------
    left, right : str
        Workspace URLs or bare hostnames.

    Returns
    -------
    bool
        ``True`` when the normalized hosts are equal.
    """
    return _token_cache_host_key(left) == _token_cache_host_key(right)


def rewrite_profile_host(profile: str, host: str, path: Path | None = None) -> Path:
    """Repoint *profile* at *host*, preserving every other key.

    Backs the file up to ``<path>.bak`` first and copies the original permission
    bits onto the rewritten file — ``~/.databrickscfg`` is ``0600`` and must stay
    that way.  Only the one profile's ``host`` changes; sibling profiles and keys
    such as ``account_id`` / ``workspace_id`` / ``auth_type`` are untouched.

    Parameters
    ----------
    profile : str
        Profile to repoint.  Created if absent.
    host : str
        Workspace URL to write.
    path : Path | None
        Config file to rewrite.  Defaults to :func:`config_path`.

    Returns
    -------
    Path
        Path to the backup that was written.

    Raises
    ------
    OSError
        If the file cannot be read or written.
    """
    cfg_path = path or config_path()
    parser = _read_cfg(cfg_path)
    if parser is None:
        raise OSError(f"Cannot read Databricks config: {cfg_path}")

    backup = cfg_path.with_suffix(cfg_path.suffix + _BACKUP_SUFFIX)
    shutil.copy2(cfg_path, backup)

    # configparser reports has_section("DEFAULT") as False and refuses to add
    # it, yet DEFAULT is a real Databricks profile — set it without add_section.
    if profile != parser.default_section and not parser.has_section(profile):
        parser.add_section(profile)
    parser.set(profile, "host", _token_cache_host_key(host))

    with cfg_path.open("w") as fh:
        parser.write(fh)
    shutil.copymode(backup, cfg_path)
    return backup
