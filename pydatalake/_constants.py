"""Default constants for pydatalake backends and authentication.

None of these defaults point at a real deployment. Every value is either a
neutral placeholder or ``None``, and each one can be overridden three ways
(highest precedence first):

1. an explicit argument to :class:`~pydatalake.DataFetcher` or a backend,
2. a key in the user config file ``~/.pydatalake.toml``,
3. a team preset from :data:`TEAM_PRESETS` (see :func:`_load_team_presets`).

Constants documented as "no default" are ``None`` here; backends raise a
:class:`~pydatalake.exceptions.ConfigurationError` naming the missing config
key rather than silently guessing a value.
"""

import dataclasses
import logging
import os
import tomllib
from pathlib import Path

_logger = logging.getLogger(__name__)

# Package identity
PACKAGE_NAME = "pydatalake"
# PEP 503 simple index that ``pdl upgrade`` and the update check read the latest
# version from. ``None`` uses PyPI.
PACKAGE_INDEX_URL: str | None = None

# Message of ``DirectS3AccessDeniedError``.
DIRECT_S3_DENIED_MESSAGE = (
    "Access denied: S3 refused the duckdb backend's direct read of a catalog "
    "table. If access is granted through the catalog (for example Lake "
    "Formation), use backend='athena'."
)
# Appended to every ``GoogleAuthError``, e.g. the command that signs the user in.
GOOGLE_AUTH_HELP = ""

# What CLI messages call a login preset, and so the flag and command they name:
# ``login --preset`` and ``presets``. Both ``--preset`` and ``--team`` are accepted.
PRESET_NAME = "preset"

# Links shown in the CLI help footer.
DOCS_URL = "https://github.com/intuit/pydatalake"
SUPPORT_URL = "https://github.com/intuit/pydatalake/issues"

# Databricks defaults. There is no universal workspace, so the host and SQL
# warehouse path have no default -- configure them via ``pydatalake login``.
DEFAULT_DBX_HOST: str | None = None
DEFAULT_DBX_PROFILE = "pydatalake"
DEFAULT_DBX_SERVER_HOSTNAME: str | None = None
DEFAULT_DBX_HTTP_PATH: str | None = None

# Databricks remote (sparkremote) query execution timeout (10 min)
DEFAULT_SPARKREMOTE_TIMEOUT_SECONDS = 600

# Athena / AWS defaults
DEFAULT_DATABASE = "default"
DEFAULT_DATA_SOURCE = "AwsDataCatalog"  # the standard Glue catalog name
DEFAULT_WORKGROUP = "primary"  # the workgroup every Athena account starts with
DEFAULT_AWS_PROFILE = "default"
# Whether the default profile means boto3's standard credential chain. Set to
# ``False`` to always pass the profile by name, so only that profile is used.
DEFAULT_PROFILE_USES_CREDENTIAL_CHAIN = True
DEFAULT_REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
DEFAULT_AWS_ACCOUNT_ID: str | None = None
DEFAULT_AWS_ROLE: str | None = None

# BigQuery defaults
DEFAULT_BIGQUERY_PROJECT: str | None = None
DEFAULT_BIGQUERY_DATASET: str | None = None
DEFAULT_BIGQUERY_LOCATION = "US"


# Team presets
@dataclasses.dataclass(frozen=True)
class TeamPreset:
    """Predefined configuration bundle for a team.

    Databricks fields are optional.  When ``None`` the team login flow
    delegates to the interactive ``_login_databricks()`` path so each
    user can pick their own cluster / warehouse.
    """

    # Databricks (None → interactive login)
    host: str | None = None
    profile: str | None = None
    cluster_id: str | None = None  # None → interactive cluster selection after OAuth

    # SQL Warehouse (None → interactive login)
    server_hostname: str | None = None
    http_path: str | None = None

    # Help text shown when user lacks access (None → generic message)
    access_help: str | None = None

    # Athena (None → team has no AWS access)
    aws_account_id: str | None = None
    aws_role: str | None = None
    aws_profile: str | None = None
    workgroup: str | None = None
    data_source: str | None = None  # None → falls back to DEFAULT_DATA_SOURCE
    # Help text shown when the team's AWS authentication fails
    aws_access_help: str | None = None

    @property
    def has_databricks(self) -> bool:
        """Return ``True`` when the preset includes Databricks config."""
        return self.host is not None and self.profile is not None

    @property
    def has_aws(self) -> bool:
        """Return ``True`` when the preset includes AWS/Athena config."""
        return self.aws_account_id is not None and self.aws_role is not None

    def to_config(self) -> dict[str, dict[str, str]]:
        """Convert to the nested dict format that ``update_config()`` expects."""
        cfg: dict[str, dict[str, str]] = {}
        if self.has_aws:
            cfg["athena"] = {
                "aws_account_id": self.aws_account_id,
                "aws_role": self.aws_role,
                "aws_profile": self.aws_profile or DEFAULT_AWS_PROFILE,
                "workgroup": self.workgroup or DEFAULT_WORKGROUP,
            }
            if self.data_source is not None:
                cfg["athena"]["data_source"] = self.data_source
        if self.host is not None and self.profile is not None:
            cfg["databricks"] = {"host": self.host, "profile": self.profile}
            if self.cluster_id is not None:
                cfg["databricks"]["cluster_id"] = self.cluster_id
        if self.server_hostname is not None and self.http_path is not None:
            cfg["databricks_sql"] = {
                "server_hostname": self.server_hostname,
                "http_path": self.http_path,
            }
        return cfg


# User-supplied team presets. No presets ship with the package -- a preset
# bundles one organisation's workspace hosts, warehouse IDs, AWS accounts and
# IAM roles, which are deployment-specific by nature. Point
# ``PYDATALAKE_TEAMS_FILE`` at your own file to share one across a team.
TEAMS_FILE_ENV_VAR = "PYDATALAKE_TEAMS_FILE"


def home_dir() -> Path:
    """Return the user's home directory, for paths built at import time.

    ``Path.home()`` raises when ``HOME`` is unset and the user has no passwd
    entry, as in a container running under an arbitrary UID. Such a user has no
    files to read, so return a path below the null device instead: reads find
    nothing there and writes fail, rather than either one using the working
    directory.
    """
    try:
        return Path.home()
    except RuntimeError:
        return Path(os.devnull)


DEFAULT_TEAMS_FILE = home_dir() / ".pydatalake-teams.toml"


def _teams_file() -> Path:
    """Return the path to the team presets file.

    Resolution order: the ``PYDATALAKE_TEAMS_FILE`` environment variable, then
    :data:`DEFAULT_TEAMS_FILE` (``~/.pydatalake-teams.toml``).
    """
    override = os.environ.get(TEAMS_FILE_ENV_VAR)
    if not override:
        return DEFAULT_TEAMS_FILE
    try:
        return Path(override).expanduser()
    except RuntimeError as exc:  # no home directory for "~" or "~user"
        _logger.warning("Cannot expand %s=%s: %s", TEAMS_FILE_ENV_VAR, override, exc)
        return Path(override)


def _load_team_presets() -> dict[str, TeamPreset]:
    """Load team presets from the user's team presets file.

    Returns an empty mapping when the file is absent -- presets are optional,
    and ``pydatalake login`` falls back to its interactive flow without them.
    This runs at import, so a bad file must never raise: an unreadable or
    malformed file yields no presets and a malformed entry is skipped, each with
    a logged warning.

    The TOML file uses nested sub-tables per team::

        [team-name.databricks]
        host = "https://example.cloud.databricks.com"
        profile = "pydatalake"

        [team-name.aws]
        account_id = "000000000000"
        role = "my_analyst_role"

    Returns
    -------
    dict[str, TeamPreset]
        Mapping of team name to its preset; empty when no file is present.
    """
    path = _teams_file()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        _logger.warning("Ignoring team presets: cannot read %s: %s", path, exc)
        return {}
    presets: dict[str, TeamPreset] = {}
    for name, sections in data.items():
        if not isinstance(sections, dict):
            _logger.warning("Ignoring team preset %r in %s: not a table", name, path)
            continue
        bad = [k for k in ("databricks", "aws") if not isinstance(sections.get(k, {}), dict)]
        if bad:
            _logger.warning(
                "Ignoring team preset %r in %s: %s must be a table", name, path, " and ".join(bad)
            )
            continue
        dbx = sections.get("databricks", {})
        aws = sections.get("aws")  # None when sub-table is omitted
        if aws is not None:
            aws_kw: dict[str, str | None] = {
                "aws_account_id": aws.get("account_id", DEFAULT_AWS_ACCOUNT_ID),
                "aws_role": aws.get("role", DEFAULT_AWS_ROLE),
                "aws_profile": aws.get("profile", DEFAULT_AWS_PROFILE),
                "workgroup": aws.get("workgroup", DEFAULT_WORKGROUP),
                "data_source": aws.get("data_source"),  # None → DEFAULT_DATA_SOURCE
                "aws_access_help": aws.get("access_help"),
            }
        else:
            aws_kw = {}
        presets[name] = TeamPreset(
            host=dbx.get("host"),
            profile=dbx.get("profile"),
            cluster_id=dbx.get("cluster_id"),
            server_hostname=dbx.get("server_hostname"),
            http_path=dbx.get("http_path"),
            access_help=dbx.get("access_help"),
            **aws_kw,
        )
    return presets


TEAM_PRESETS: dict[str, TeamPreset] = _load_team_presets()


def reload_team_presets() -> None:
    """Reload :data:`TEAM_PRESETS` in place, after changing the file path or the defaults."""
    presets = _load_team_presets()
    TEAM_PRESETS.clear()
    TEAM_PRESETS.update(presets)


# Timezone defaults
DEFAULT_SOURCE_TIMEZONE = "America/Los_Angeles"

# Cache defaults
DEFAULT_ATHENA_CACHE_SECONDS = 300  # client-side awswrangler cache (5 min)
DEFAULT_ATHENA_RESULT_REUSE_MINUTES = 60  # server-side Athena result reuse (1 hour)
DEFAULT_QUERY_CACHE_SECONDS = 300  # disk-based parquet cache (5 min)
