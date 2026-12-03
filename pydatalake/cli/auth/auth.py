"""CLI command for refreshing authentication tokens.

Exposes ``pydatalake auth`` which reads existing config from
``~/.pydatalake.toml`` and re-authenticates configured connections
without interactive prompts.
"""

import shutil
import subprocess
import warnings
from typing import Annotated

import typer

from pydatalake._constants import DEFAULT_AWS_PROFILE, DEFAULT_DBX_PROFILE
from pydatalake.cli import app, console
from pydatalake.cli._internal.connection_status import (
    ATHENA,
    BIGQUERY,
    DATABRICKS,
    ConnectionStatus,
    mark_authenticated,
    save_status,
)
from pydatalake.cli._internal.helpers import (
    maybe_print_exception,
    require_databricks_cli,
)
from pydatalake.cli.auth.login import (
    _check_profile_host,
    _gcloud_adc_login,
    _is_interactive,
    _print_oauth_failure,
    _reset_profile_host,
    _run_oauth_login,
)
from pydatalake.dbx._auth import refresh_databricks_silently
from pydatalake.dbx._config import load_config
from pydatalake.dbx._oauth import initiate_browser_auth
from pydatalake.exceptions import AuthenticationError, BinaryNotFoundError

_VALID_CONNECTIONS = ("databricks", "aws", "bigquery")
_DEPRECATED_CONNECTION_ALIASES: dict[str, str] = {"athena": "aws"}


def _auth_databricks(dbx_config: dict, *, reset_profile: bool = False) -> bool:
    """Refresh Databricks OAuth token using saved config.

    First attempts a silent SDK refresh (no browser) via the cached
    ``offline_access`` refresh token; only when that fails does it fall back to
    the interactive OAuth flow — mirroring :func:`_auth_bigquery`. This keeps the
    common "access token lapsed, refresh token still valid" case browser-free in
    both terminals and agent shells.

    Parameters
    ----------
    dbx_config : dict
        The ``[databricks]`` section from ``~/.pydatalake.toml``.
    reset_profile : bool
        When ``True``, repoint the profile's host in ``~/.databrickscfg`` before
        authenticating (needed after a workspace URL change).

    Returns
    -------
    bool
        True on success, False on failure.
    """
    host = dbx_config.get("host")
    if not host:
        console.print(
            "[bold red]Error:[/] No Databricks host in config.\n"
            "Run: pydatalake login  or  pydatalake config --host <url>"
        )
        save_status(DATABRICKS, ConnectionStatus.failed)
        return False

    profile = dbx_config.get("profile", DEFAULT_DBX_PROFILE)

    # An explicit --reset-profile is a requested side effect, so apply it before
    # any path that can return early (silent refresh, headless OAuth) — otherwise
    # the command reports success while leaving the stale profile in place.
    if reset_profile:
        try:
            _reset_profile_host(profile, host)
        except typer.Exit:
            save_status(DATABRICKS, ConnectionStatus.failed)
            return False

    # Silent refresh first: the SDK mints a fresh access token from the cached
    # refresh token with no browser. Fall back to interactive OAuth below only
    # when no valid token can be resolved silently (refresh token missing or
    # expired — or, rarely, the SDK is unavailable, in which case the
    # interactive path surfaces its own actionable install error).
    if refresh_databricks_silently(host, profile):
        console.print("[green]✓[/] Databricks authenticated")
        mark_authenticated(DATABRICKS)
        return True

    try:
        databricks_bin = require_databricks_cli()
    except typer.Exit:
        save_status(DATABRICKS, ConnectionStatus.failed)
        return False

    if not _is_interactive():
        # Non-interactive shell (AI agent / IDE): use in-context OAuth flow.
        try:
            initiate_browser_auth(host=host)
            console.print("[green]✓[/] Databricks authenticated (in-context OAuth)")
            mark_authenticated(DATABRICKS)
            return True
        except Exception as exc:
            console.print(f"[bold red]Error:[/] In-context OAuth failed: {exc}")
            save_status(DATABRICKS, ConnectionStatus.failed)
            return False

    rerun_cmd = "pydatalake auth --connection databricks"
    # Reset (if requested) already ran above; only the stale-host check is
    # scoped here, since it matters only where --profile is passed to the CLI.
    if not reset_profile and not _check_profile_host(profile, host, rerun_cmd):
        save_status(DATABRICKS, ConnectionStatus.failed)
        return False

    cmd = [databricks_bin, "auth", "login", "--host", host, "--profile", profile]
    if _run_oauth_login(cmd) != 0:
        _print_oauth_failure(rerun_cmd)
        save_status(DATABRICKS, ConnectionStatus.failed)
        return False

    console.print("[green]✓[/] Databricks authenticated")
    mark_authenticated(DATABRICKS)
    return True


def _auth_athena(athena_config: dict) -> bool:
    """Refresh Athena/AWS credentials using saved config.

    Parameters
    ----------
    athena_config : dict
        The ``[athena]`` section from ``~/.pydatalake.toml``.

    Returns
    -------
    bool
        True on success, False on failure.
    """
    from pydatalake.auth import validate_credentials

    account = athena_config.get("aws_account_id")
    role = athena_config.get("aws_role")
    if not account or not role:
        console.print(
            "[bold red]Error:[/] Athena config incomplete (need aws_account_id and aws_role).\n"
            "Run: pydatalake login  or  pydatalake config --aws-account-id <id> --aws-role <role>"
        )
        save_status(ATHENA, ConnectionStatus.failed)
        return False

    profile = athena_config.get("aws_profile", DEFAULT_AWS_PROFILE)

    try:
        validate_credentials(account, role, profile, force_auth=True)
    except (AuthenticationError, BinaryNotFoundError, subprocess.CalledProcessError) as e:
        maybe_print_exception()
        console.print(f"[bold red]Error:[/] Athena auth failed: {e}")
        save_status(ATHENA, ConnectionStatus.failed)
        return False

    console.print("[green]✓[/] Athena credentials refreshed")
    mark_authenticated(ATHENA)
    return True


def _auth_bigquery(bigquery_config: dict) -> bool:
    """Refresh BigQuery credentials using saved config.

    BigQuery uses Application Default Credentials (ADC). This first validates
    existing ADC non-interactively (a trivial ``SELECT 1`` via the backend's
    :meth:`~pydatalake.backends.bigquery.BigQueryBackend.authenticate`); only
    when that fails does it fall back to the interactive
    ``gcloud auth application-default login`` flow — so a valid session never
    triggers an unexpected browser window.

    Parameters
    ----------
    bigquery_config : dict
        The ``[bigquery]`` section from ``~/.pydatalake.toml``.

    Returns
    -------
    bool
        True on success, False on failure.
    """
    project = bigquery_config.get("project")
    if not project:
        console.print(
            "[bold red]Error:[/] BigQuery config incomplete (need project).\n"
            "Run: pydatalake login -c bigquery"
        )
        save_status(BIGQUERY, ConnectionStatus.failed)
        return False

    from pydatalake.backends.bigquery import BigQueryBackend

    # 1. Validate via a trivial query. This also *silently refreshes* an
    #    expired token when the ADC file still holds a refresh token (the
    #    google-cloud-bigquery client refreshes on the next request) — so the
    #    common "token expired" case heals here with no browser, even in an
    #    agent / non-interactive shell.
    try:
        BigQueryBackend(project=project).authenticate()
        console.print("[green]✓[/] BigQuery authenticated")
        mark_authenticated(BIGQUERY)
        return True
    except AuthenticationError:
        pass  # ADC missing/revoked (no refresh token) — re-establish via gcloud.

    # 2. No usable ADC: re-establish it via the interactive gcloud flow. This
    #    opens a browser (fine in an agent — the link can be surfaced to the
    #    user, mirroring the Databricks in-context OAuth).
    if shutil.which("gcloud") is None:
        console.print(
            "[bold red]Error:[/] BigQuery credentials are stale and the gcloud CLI "
            "was not found to refresh them.\n"
            "  Install it: brew install --cask google-cloud-sdk\n"
            "  Then run:   pydatalake login -c bigquery"
        )
        save_status(BIGQUERY, ConnectionStatus.failed)
        return False

    console.print("  Refreshing BigQuery credentials (a browser window may open)…")
    try:
        # Re-establish ADC; the quota project is set on the ADC file (not via the
        # gcloud CLI config), so a stale CLI session can't hard-fail the refresh.
        _gcloud_adc_login(project)
    except subprocess.CalledProcessError as e:
        maybe_print_exception()
        console.print(f"[bold red]Error:[/] BigQuery auth failed: {e}")
        save_status(BIGQUERY, ConnectionStatus.failed)
        return False

    console.print("[green]✓[/] BigQuery credentials refreshed")
    mark_authenticated(BIGQUERY)
    return True


def _resolve_connection(
    connection: str | None,
    backend: str | None,
) -> str | None:
    """Resolve the effective connection name from ``--connection`` and deprecated ``--backend``."""
    if connection is not None and backend is not None:
        console.print(
            "[bold red]Error:[/] Cannot use both --connection and --backend.\n"
            "Use [bold]--connection[/bold] (--backend is deprecated)."
        )
        raise typer.Exit(1)

    value = connection if connection is not None else backend
    if value is None:
        return None

    if backend is not None:
        warnings.warn(
            "'--backend' is deprecated for 'pydatalake auth', use '--connection' instead.",
            DeprecationWarning,
            stacklevel=3,
        )
        console.print("[yellow]⚠ --backend is deprecated, use --connection instead.[/yellow]")

    if value in _DEPRECATED_CONNECTION_ALIASES:
        canonical = _DEPRECATED_CONNECTION_ALIASES[value]
        warnings.warn(
            f"Connection name '{value}' is deprecated, use '{canonical}' instead.",
            DeprecationWarning,
            stacklevel=3,
        )
        console.print(f"[yellow]⚠ '{value}' is deprecated, use '{canonical}' instead.[/yellow]")
        value = canonical

    return value


@app.command(rich_help_panel="Auth & Setup")
def auth(
    connection: Annotated[
        str | None,
        typer.Option(
            "-c",
            "--connection",
            help="Connection to authenticate: databricks, aws, or bigquery",
        ),
    ] = None,
    backend: Annotated[
        str | None,
        typer.Option("-b", "--backend", help="(deprecated) Use --connection instead", hidden=True),
    ] = None,
    reset_profile: Annotated[
        bool,
        typer.Option(
            "--reset-profile",
            help="Repoint the Databricks profile's host in ~/.databrickscfg "
            "(use after a workspace URL change).",
        ),
    ] = False,
) -> None:
    """Refresh authentication tokens using saved config (no prompts)."""
    resolved = _resolve_connection(connection, backend)

    config = load_config()
    if not config:
        console.print("[bold red]Error:[/] No config found.\n" "Run: pydatalake login")
        raise typer.Exit(1)

    dbx_section = config.get("databricks", {})
    athena_section = config.get("athena", {})
    bigquery_section = config.get("bigquery", {})

    if resolved is not None:
        if resolved not in _VALID_CONNECTIONS:
            console.print(
                f"[bold red]Error:[/] Unknown connection [bold]{resolved}[/bold].\n"
                f"Valid options: {', '.join(_VALID_CONNECTIONS)}"
            )
            raise typer.Exit(1)
        if resolved == "databricks":
            ok = _auth_databricks(dbx_section, reset_profile=reset_profile)
        elif resolved == "bigquery":
            ok = _auth_bigquery(bigquery_section)
        else:  # resolved == "aws"
            ok = _auth_athena(athena_section)
        if not ok:
            raise typer.Exit(1)
        return

    # No --connection flag: auth all configured connections
    dbx_configured = bool(dbx_section.get("host"))
    athena_configured = bool(
        athena_section.get("aws_account_id") and athena_section.get("aws_role")
    )
    bigquery_configured = bool(bigquery_section.get("project"))

    if not dbx_configured and not athena_configured and not bigquery_configured:
        console.print("[bold red]Error:[/] No connections configured.\n" "Run: pydatalake login")
        raise typer.Exit(1)

    results: list[bool] = []
    if dbx_configured:
        results.append(_auth_databricks(dbx_section, reset_profile=reset_profile))
    if athena_configured:
        results.append(_auth_athena(athena_section))
    if bigquery_configured:
        results.append(_auth_bigquery(bigquery_section))

    if not all(results):
        raise typer.Exit(1)
