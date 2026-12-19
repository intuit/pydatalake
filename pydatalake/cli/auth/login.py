"""CLI command for authenticating with Databricks and AWS.

Exposes ``pydatalake login`` which configures both connections in sequence:

* **Databricks** -- OAuth via the Databricks CLI, then cluster and SQL
  warehouse selection through the SDK.
* **AWS** -- credential verification against the standard boto3 chain
  (profile, SSO, environment) and AWS profile configuration.

If a connection tool is missing, that step is gracefully skipped.
Use ``--connection databricks`` or ``--connection aws`` to configure a single
connection.
"""

import shutil
import subprocess
import sys
import textwrap
import warnings
from typing import Annotated

import typer
from rich.prompt import Prompt
from rich.table import Table

from pydatalake import _constants, _site
from pydatalake._constants import (
    DEFAULT_AWS_ACCOUNT_ID,
    DEFAULT_AWS_PROFILE,
    DEFAULT_AWS_ROLE,
    DEFAULT_BIGQUERY_PROJECT,
    DEFAULT_DBX_HOST,
    DEFAULT_DBX_PROFILE,
    DEFAULT_WORKGROUP,
    TEAM_PRESETS,
    TeamPreset,
)
from pydatalake._lazy import lazy_import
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
    format_error,
    maybe_print_exception,
    require_databricks_cli,
)
from pydatalake.dbx._cluster import cluster_preference_key, to_interactive_clusters
from pydatalake.dbx._config import get_section as get_config_section
from pydatalake.dbx._config import load_config, replace_sections, save_config, set_team
from pydatalake.dbx._config import update as update_config
from pydatalake.dbx._config import update_bigquery
from pydatalake.dbx._oauth import initiate_browser_auth
from pydatalake.dbx._profile import hosts_match, profile_host, rewrite_profile_host
from pydatalake.dbx._warehouse import _WH_PATH_PREFIX, _fetch_warehouses
from pydatalake.exceptions import AuthenticationError, BinaryNotFoundError

is_authenticated = lazy_import("pydatalake.auth", "is_authenticated")
validate_credentials = lazy_import("pydatalake.auth", "validate_credentials")


# ---------------------------------------------------------------------------
# Rich styling for resource states (cluster / warehouse)
# ---------------------------------------------------------------------------

_STATE_STYLES: dict[str, str] = {
    "RUNNING": "green",
    "PENDING": "yellow",
    "TERMINATED": "red",
    "STOPPED": "red",
}


def _style_state(state: str) -> str:
    """Wrap a resource state string in a Rich colour tag.

    Parameters
    ----------
    state : str
        The state value, e.g. ``"RUNNING"``, ``"TERMINATED"``.

    Returns
    -------
    str
        The state wrapped in a Rich markup colour tag, or the bare string
        when no colour mapping exists.
    """
    colour = _STATE_STYLES.get(state)
    if colour:
        return f"[{colour}]{state}[/{colour}]"
    return state


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _prompt(msg: str, default: str = "") -> str:
    """Thin wrapper around ``Prompt.ask`` for testability.

    Parameters
    ----------
    msg : str
        The message displayed to the user.
    default : str
        Default value shown in the prompt.

    Returns
    -------
    str
        The user's response (or the default).
    """
    return Prompt.ask(msg, default=default, console=console)


def _is_interactive() -> bool:
    """Return ``True`` when stdin is attached to a TTY."""
    return sys.stdin.isatty()


def _pick_running_or_first(resources: list) -> object:  # type: ignore[type-arg]
    """Return the first RUNNING resource, or the first resource overall."""
    running = [r for r in resources if r.state and r.state.value == "RUNNING"]
    return running[0] if running else resources[0]


def _strip_host_scheme(url: str) -> str:
    """Strip ``https://`` or ``http://`` scheme and trailing slash from a URL."""
    return url.replace("https://", "").replace("http://", "").rstrip("/")


def _login_preset_command(name: str) -> str:
    """Return the command that logs in with preset *name*."""
    return f"pydatalake login --{_constants.PRESET_NAME} {name}"


def _print_no_resources_error(
    resource_type: str,
    *,
    team: str | None = None,
    access_help: str | None = None,
) -> None:
    """Print a user-friendly error when no Databricks resources are found.

    When *team* and *access_help* are provided, the message includes
    actionable guidance instead of a generic "set manually" instruction.

    Parameters
    ----------
    resource_type : str
        Human-readable resource name, e.g. ``"SQL warehouses"`` or ``"clusters"``.
    team : str | None
        Team name (used in the re-run hint).
    access_help : str | None
        Help text pointing the user to the access request process.
    """
    if not team:
        console.print(f"No {resource_type} found.")
        return
    help_text = access_help or (
        "Ask whoever administers your Databricks workspace to grant your\n"
        "account access, then re-run this command.\n\n"
        "This message can be pre-filled by setting\n"
        "``access_help`` in the presets file."
    )
    indented = help_text.replace("\n", "\n  ")
    console.print(
        f"\n[bold red]✗[/] No {resource_type} are accessible with your credentials.\n\n"
        "  This usually means you haven't completed the data access request\n"
        "  for your team.\n\n"
        f"  [bold]Next step:[/]\n  {indented}\n\n"
        f"  Once you have access, re-run: [dim]{_login_preset_command(team)}[/dim]\n"
    )
    raise typer.Exit(1)


_OAUTH_TIMEOUT_SECONDS = 60


def _run_oauth_login(cmd: list[str]) -> int:
    """Run ``databricks auth login`` with a timeout.

    Callers are responsible for checking :func:`_is_interactive` before
    invoking this function — it assumes an interactive terminal.

    Parameters
    ----------
    cmd : list[str]
        The full ``databricks auth login …`` command list.

    Returns
    -------
    int
        The process exit code (0 on success, 1 on timeout).
    """
    try:
        console.print(
            f"[dim]Waiting for browser login (timeout: {_OAUTH_TIMEOUT_SECONDS}s)...[/dim]"
        )
        result = subprocess.run(cmd, timeout=_OAUTH_TIMEOUT_SECONDS)
        return result.returncode
    except subprocess.TimeoutExpired:
        console.print(
            f"\n[bold yellow]Timed out[/] after {_OAUTH_TIMEOUT_SECONDS}s "
            "waiting for browser login."
        )
        return 1


def _print_oauth_failure(rerun_cmd: str) -> None:
    """Print a user-friendly error after a failed OAuth login attempt."""
    console.print(
        "[bold red]Error:[/] Databricks authentication failed.\n\n"
        "[bold]Troubleshooting steps:[/]\n"
        "  1. Kill any stale OAuth server on port 8020:\n"
        "     [dim]lsof -ti :8020 | xargs kill -9 2>/dev/null[/dim]\n"
        "  2. Clear the Databricks token cache:\n"
        "     [dim]rm -f ~/.databricks/token-cache.json[/dim]\n"
        f"  3. Re-run: [bold]{rerun_cmd}[/bold]"
    )


def _print_non_interactive_skip(login_cmd: str) -> None:
    """Warn that Databricks login was skipped in a non-interactive shell."""
    console.print(
        "[bold yellow]Non-interactive shell detected[/] — skipping Databricks login.\n"
        "Open a terminal and run:\n\n"
        f"  [bold]{login_cmd}[/bold]\n"
    )


def _check_profile_host(profile: str, host: str, rerun_cmd: str) -> bool:
    """Return ``False`` (after printing guidance) on a stale profile host.

    The Databricks CLI refuses ``auth login --host X --profile P`` when ``P``
    already records a different host — its error names both URLs but offers no
    remedy, which is what a workspace rename produces for every saved profile.
    Detect that here and print the fix instead.

    Fails open: when the profile's host cannot be determined (no
    ``~/.databrickscfg``, unreadable, or profile absent) this returns ``True`` so
    the login proceeds exactly as before.

    Parameters
    ----------
    profile : str
        Databricks CLI profile the login will use.
    host : str
        Workspace URL the login will pass as ``--host``.
    rerun_cmd : str
        Command to suggest re-running with ``--reset-profile`` appended.

    Returns
    -------
    bool
        ``True`` when it is safe to proceed with OAuth.
    """
    saved = profile_host(profile)
    if saved is None or hosts_match(saved, host):
        return True

    console.print(
        f"[bold red]Error:[/] Databricks profile [bold]{profile}[/bold] points at a "
        "different workspace.\n\n"
        f"  saved in ~/.databrickscfg: [dim]{saved}[/dim]\n"
        f"  wanted:                    [dim]{host}[/dim]\n\n"
        "The Databricks CLI refuses to log in while these disagree. This usually "
        "means the workspace URL changed.\n"
        f"Repoint the profile (a backup is written to ~/.databrickscfg.bak) with:\n\n"
        f"  [bold]{rerun_cmd} --reset-profile[/bold]"
    )
    return False


def _reset_profile_host(profile: str, host: str) -> None:
    """Repoint *profile* at *host*, reporting the outcome.

    Parameters
    ----------
    profile : str
        Databricks CLI profile to repoint.
    host : str
        Workspace URL to write.
    """
    try:
        backup = rewrite_profile_host(profile, host)
    except OSError as exc:
        console.print(f"[bold red]Error:[/] Could not update ~/.databrickscfg: {exc}")
        raise typer.Exit(1) from exc
    console.print(
        f"[green]✓[/] Repointed profile [bold]{profile}[/bold] to {host} "
        f"[dim](backup: {backup})[/dim]"
    )


def _require_profile_host(profile: str, host: str, rerun_cmd: str) -> None:
    """Abort the login when *profile*'s recorded host is not *host*.

    The raising counterpart to :func:`_check_profile_host`, shared by the two
    login flows.  :func:`~pydatalake.cli.auth.auth._auth_databricks` owes its
    caller a ``bool`` and must never raise, so it calls the check directly.

    An explicit ``--reset-profile`` is applied earlier by the callers (before
    any early return), so this only ever vets the host.

    Parameters
    ----------
    profile : str
        Databricks CLI profile the login will use.
    host : str
        Workspace URL the login will pass as ``--host``.
    rerun_cmd : str
        Command to suggest re-running with ``--reset-profile`` appended.

    Raises
    ------
    typer.Exit
        If the profile records a different host.
    """
    if not _check_profile_host(profile, host, rerun_cmd):
        save_status(DATABRICKS, ConnectionStatus.failed)
        raise typer.Exit(1)


def _print_config() -> None:
    """Print the current saved configuration to the console.

    Loads ``~/.pydatalake.toml`` and renders each key/value pair as a flat
    ``section.key = value`` line, followed by a short usage hint.
    """
    config = load_config()
    console.print("\n[green]✓[/] Saved to ~/.pydatalake.toml")
    for k, v in config.items():
        if isinstance(v, dict):
            for sk, sv in v.items():
                console.print(f"  {k}.{sk} = {sv}")
        else:
            console.print(f"  {k} = {v}")
    console.print("\nSetup complete. Run: fetcher = DataFetcher()")


# ---------------------------------------------------------------------------
# Soft availability checks (for the unified flow)
# ---------------------------------------------------------------------------

_VALID_CONNECTIONS = ("databricks", "aws", "bigquery")
_DEPRECATED_CONNECTION_ALIASES: dict[str, str] = {"athena": "aws"}


def _check_databricks_cli() -> str | None:
    """Return path to the ``databricks`` binary, or ``None`` if not installed."""
    return shutil.which("databricks")


def _check_aws_credentials(aws_profile: str = DEFAULT_AWS_PROFILE) -> bool:
    """Return ``True`` if usable AWS credentials exist for *aws_profile*."""
    return bool(is_authenticated(aws_profile))


# ---------------------------------------------------------------------------
# Databricks resource selection
# ---------------------------------------------------------------------------


def _select_cluster(
    host: str,
    profile: str,
    *,
    team: str | None = None,
    access_help: str | None = None,
    auto: bool = False,
) -> None:
    """List clusters via SDK, prompt user to pick one, save to config.

    When *team* is provided (or *auto* is ``True``) the function
    auto-selects a running cluster (or the first available one) without
    prompting, which is friendlier for non-technical users who don't know
    what a cluster is and required for headless agent flows.

    Parameters
    ----------
    host : str
        Databricks workspace URL.
    profile : str
        Databricks CLI profile name.
    team : str | None
        Team name (enables auto-select mode).
    access_help : str | None
        Help text shown when no resources are found.
    auto : bool
        When ``True``, auto-select without prompting (agent-friendly).
    """
    try:
        from databricks.sdk import WorkspaceClient
    except ImportError:
        console.print("databricks-sdk not installed — skipping cluster selection.")
        console.print("Set your cluster with: pydatalake config -c <cluster-id>")
        return

    try:
        with console.status("[bold]Fetching clusters…[/]"):
            w = WorkspaceClient(host=host, profile=profile)
            clusters = sorted(
                to_interactive_clusters(w.clusters.list()), key=cluster_preference_key
            )
    except Exception as e:
        maybe_print_exception()
        console.print(f"Could not list clusters: {e}")
        console.print("Set your cluster with: pydatalake config -c <cluster-id>")
        return

    if not clusters:
        console.print(
            "[dim]No clusters found — skipping." " (Not needed for SQL Warehouse queries.)[/dim]"
        )
        return

    table = Table(title="Available clusters")
    table.add_column("#", style="dim")
    table.add_column("Name")
    table.add_column("ID")
    table.add_column("State")
    for header in _site.cluster_columns:
        table.add_column(header)

    for i, c in enumerate(clusters, 1):
        extra = [cell(c) for cell in _site.cluster_columns.values()]
        table.add_row(str(i), c.name, c.cluster_id, _style_state(c.state), *extra)

    console.print(table)

    if auto or team or len(clusters) == 1:
        cluster = clusters[0]
        update_config({"databricks": {"cluster_id": cluster.cluster_id}})
        console.print(f"[green]✓[/] Auto-selected cluster: {cluster.name} ({cluster.cluster_id})")
        return

    raw = _prompt("Select cluster", default="1") or "1"
    try:
        cluster = clusters[int(raw) - 1]
    except (ValueError, IndexError):
        console.print("Invalid selection — skipping. Set later: pydatalake config -c <cluster-id>")
        return

    update_config({"databricks": {"cluster_id": cluster.cluster_id}})
    console.print(f"[green]✓[/] Cluster saved: {cluster.name} ({cluster.cluster_id})")


def _select_warehouse(
    host: str,
    profile: str,
    *,
    team: str | None = None,
    access_help: str | None = None,
    auto: bool = False,
) -> None:
    """List SQL warehouses via SDK, prompt user to pick one, save to config.

    When *team* is provided (or *auto* is ``True``) the function
    auto-selects a running warehouse (or the first available one) without
    prompting.

    Parameters
    ----------
    host : str
        Databricks workspace URL.
    profile : str
        Databricks CLI profile name.
    team : str | None
        Team name (enables auto-select mode).
    access_help : str | None
        Help text shown when no resources are found.
    auto : bool
        When ``True``, auto-select without prompting (agent-friendly).
    """
    try:
        from databricks.sdk import WorkspaceClient
    except ImportError:
        return

    try:
        with console.status("[bold]Fetching SQL warehouses…[/]"):
            w = WorkspaceClient(host=host, profile=profile)
            warehouses = sorted(w.warehouses.list(), key=lambda wh: wh.name or "")
    except Exception as e:
        maybe_print_exception()
        console.print(f"Could not list SQL warehouses: {e}")
        console.print("Set manually: pydatalake config --server-hostname <host> --http-path <path>")
        return

    if not warehouses:
        _print_no_resources_error("SQL warehouses", team=team, access_help=access_help)
        # In auto mode (no team), the helper above prints a generic message and
        # returns — escalate to a hard failure so agents get a non-zero exit
        # instead of a config silently missing http_path.
        if auto:
            save_status(DATABRICKS, ConnectionStatus.failed)
            raise typer.Exit(1)
        return

    table = Table(title="Available SQL warehouses")
    table.add_column("#", style="dim")
    table.add_column("Name")
    table.add_column("ID")
    table.add_column("State")

    for i, wh in enumerate(warehouses, 1):
        state = wh.state.value if wh.state else "UNKNOWN"
        table.add_row(str(i), wh.name, wh.id, _style_state(state))

    console.print(table)

    if auto or team or len(warehouses) == 1:
        warehouse = _pick_running_or_first(warehouses)
        server_hostname = _strip_host_scheme(host)
        http_path = f"{_WH_PATH_PREFIX}{warehouse.id}"
        update_config(
            {"databricks_sql": {"server_hostname": server_hostname, "http_path": http_path}}
        )
        console.print(f"[green]✓[/] Auto-selected SQL warehouse: {warehouse.name} ({warehouse.id})")
        return

    raw = _prompt("Select SQL warehouse", default="1")
    if not raw:
        return

    try:
        warehouse = warehouses[int(raw) - 1]
    except (ValueError, IndexError):
        console.print("Invalid selection — skipping.")
        return

    server_hostname = _strip_host_scheme(host)
    http_path = f"{_WH_PATH_PREFIX}{warehouse.id}"

    update_config(
        {
            "databricks_sql": {
                "server_hostname": server_hostname,
                "http_path": http_path,
            }
        }
    )
    console.print(f"[green]✓[/] SQL warehouse saved: {warehouse.name} ({warehouse.id})")


# ---------------------------------------------------------------------------
# Login flows
# ---------------------------------------------------------------------------


def _login_databricks(
    host: str | None = None,
    profile: str | None = None,
    *,
    auto: bool = False,
    reset_profile: bool = False,
) -> None:
    """Run the Databricks login flow (OAuth + cluster/warehouse selection).

    Parameters
    ----------
    host : str | None
        Workspace URL override.  When ``None`` the flow falls back to
        :data:`DEFAULT_DBX_HOST`, then to the saved ``[databricks]`` host, and
        finally prompts — no workspace is assumed, since there is no universal
        default.  (Refresh of the saved workspace is ``pydatalake auth``.)
    profile : str | None
        CLI profile override.  When ``None`` defaults to
        :data:`DEFAULT_DBX_PROFILE`.
    auto : bool
        When ``True``, run agent-friendly: in a headless shell use the
        in-context browser OAuth flow (clickable link) instead of bailing
        out, and auto-select cluster + warehouse without prompts.
    reset_profile : bool
        When ``True``, repoint the profile's host in ``~/.databrickscfg`` before
        authenticating (needed after a workspace URL change).
    """
    console.print("[bold]Authenticating with Databricks...[/]")

    # 1. Resolve host: flag, then packaged default, then saved config, then prompt.
    # There is no universal workspace, so ask rather than guess.
    resolved_host = host or DEFAULT_DBX_HOST or get_config_section("databricks").get("host")
    if not resolved_host:
        resolved_host = _prompt("Databricks workspace URL (https://...)")
        if not resolved_host:
            console.print(
                "[bold red]Error:[/] A Databricks workspace URL is required.\n"
                "Pass [bold]--host https://...[/bold] or set one up with "
                "[bold]pydatalake login[/bold]."
            )
            raise typer.Exit(1)
    resolved_host = resolved_host.rstrip("/")

    # 2. Resolve profile: flag overrides; otherwise prod default (paired with the host).
    resolved_profile = profile or DEFAULT_DBX_PROFILE

    # An explicit --reset-profile is a requested side effect: apply it before the
    # branch below, so the headless/in-context path cannot succeed while leaving
    # the stale profile untouched.
    if reset_profile:
        _reset_profile_host(resolved_profile, resolved_host)

    # 3. OAuth. Headless shells cannot complete subprocess browser OAuth.
    if not _is_interactive():
        if not auto:
            # Plain `login` keeps the legacy behavior: bail with guidance.
            _print_non_interactive_skip("pydatalake login")
            save_status(DATABRICKS, ConnectionStatus.failed)
            raise typer.Exit(1)
        # Agent path: in-context OAuth flow prints a clickable link and writes
        # the token to ~/.databricks/token-cache.json (read by WorkspaceClient).
        try:
            initiate_browser_auth(host=resolved_host)
        except Exception as exc:
            console.print(f"[bold red]Error:[/] In-context OAuth failed: {exc}")
            save_status(DATABRICKS, ConnectionStatus.failed)
            raise typer.Exit(1) from None
    else:
        databricks_bin = require_databricks_cli()
        if not reset_profile:
            _require_profile_host(resolved_profile, resolved_host, "pydatalake login")
        cmd = [
            databricks_bin,
            "auth",
            "login",
            "--host",
            resolved_host,
            "--profile",
            resolved_profile,
        ]
        if _run_oauth_login(cmd) != 0:
            _print_oauth_failure("pydatalake login")
            save_status(DATABRICKS, ConnectionStatus.failed)
            raise typer.Exit(1)

    # 4. Persist host + profile to ~/.pydatalake.toml
    update_config({"databricks": {"host": resolved_host, "profile": resolved_profile}})
    console.print("[green]✓[/] Databricks authentication successful")
    mark_authenticated(DATABRICKS)

    # 5. Resource selection (auto-select without prompts when auto=True)
    _select_cluster(resolved_host, resolved_profile, auto=auto)
    _select_warehouse(resolved_host, resolved_profile, auto=auto)


def _login_athena(*, allow_skip: bool = False) -> bool:
    """Run the Athena login flow (verify credentials + save config).

    Prompts for AWS account ID, role, and profile, verifies that usable AWS
    credentials are available (via the standard boto3 chain), then persists the
    values to ``~/.pydatalake.toml``.

    When a saved ``[athena]`` section exists in ``~/.pydatalake.toml``,
    previously configured values are shown as prompt defaults so the user
    can press Enter to keep them.

    Parameters
    ----------
    allow_skip : bool
        When ``True``, the first prompt defaults to ``"skip"`` and shows a
        format hint so users who don't know their AWS account can press
        Enter to skip straight to Databricks.

    Returns
    -------
    bool
        ``True`` if Athena was configured, ``False`` if the user skipped.
    """
    saved = get_config_section("athena")

    if allow_skip and not saved.get("aws_account_id"):
        example = DEFAULT_AWS_ACCOUNT_ID or "000000000000"
        console.print(f"  [dim]Looks like a 12-digit number, e.g. {example}[/dim]")
        account = _prompt("AWS account ID (enter to skip)", default="skip")
        if not account or account.strip().lower() == "skip":
            return False
    elif allow_skip:
        account = (
            _prompt("AWS account ID", default=saved["aws_account_id"]) or saved["aws_account_id"]
        )
    else:
        account = (
            _prompt("AWS account ID", default=saved.get("aws_account_id", DEFAULT_AWS_ACCOUNT_ID))
            or DEFAULT_AWS_ACCOUNT_ID
        )
    role = _prompt("AWS role", default=saved.get("aws_role", DEFAULT_AWS_ROLE)) or DEFAULT_AWS_ROLE
    aws_profile = saved.get("aws_profile", DEFAULT_AWS_PROFILE)
    workgroup = (
        _prompt("Athena workgroup", default=saved.get("workgroup", DEFAULT_WORKGROUP))
        or DEFAULT_WORKGROUP
    )

    console.print("[bold]Authenticating with Athena...Please check browser. [/]")
    validate_credentials(account, role, aws_profile, force_auth=True)

    update_config(
        {
            "athena": {
                "aws_account_id": account,
                "aws_role": role,
                "aws_profile": aws_profile,
                "workgroup": workgroup,
            }
        }
    )

    console.print("[green]✓[/] Athena authentication successful")
    mark_authenticated(ATHENA)
    return True


def _gcloud_adc_login(project: str) -> None:
    """Establish BigQuery Application Default Credentials (ADC) via gcloud.

    Runs ``gcloud auth application-default login`` (fatal — the browser auth is
    the credential the BigQuery client reads) followed by a best-effort
    ``gcloud auth application-default set-quota-project`` to record the quota
    project *on the ADC file itself*.

    The quota-project step is deliberately *not* fatal: it commonly fails with a
    missing ``serviceusage.services.use`` permission, but ADC still works for
    queries, so a failure only warns. ``gcloud config set project`` is *not*
    used — it writes a CLI-local value the client never reads and routes through
    the gcloud CLI credential, so a stale CLI session would make it demand
    ``gcloud auth login`` and hard-fail a login whose ADC step already succeeded.

    Parameters
    ----------
    project : str
        The GCP project to set as the ADC quota project.

    Raises
    ------
    subprocess.CalledProcessError
        If ``gcloud auth application-default login`` fails (cancelled/denied).
        Callers own the messaging and status for this fatal case.
    """
    subprocess.run(["gcloud", "auth", "application-default", "login"], check=True)
    try:
        subprocess.run(
            ["gcloud", "auth", "application-default", "set-quota-project", project],
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        maybe_print_exception()
        console.print(
            f"[bold yellow]⚠[/] Could not set quota project '{project}' on ADC "
            "(usually a missing 'serviceusage.services.use' permission). "
            "Queries will still work against ADC.\n"
            f"  [dim]{format_error(exc)}[/dim]"
        )


def _login_bigquery(*, allow_skip: bool = False) -> bool:
    """Run the BigQuery login flow.

    Verifies the ``gcloud`` CLI is installed, runs the interactive
    :func:`_gcloud_adc_login` flow, then persists the ``[bigquery]`` config
    section.

    Only Application Default Credentials (ADC) are set up — that is the sole
    credential the ``google-cloud-bigquery`` client (and therefore the
    ``bigquery`` backend) reads. ``gcloud auth login`` is intentionally *not*
    run: it authenticates the ``gcloud``/``bq`` CLI, which pydatalake never
    invokes, so requiring it would mean a second, redundant browser login.
    The project is recorded on the ADC file via
    ``gcloud auth application-default set-quota-project`` rather than
    ``gcloud config set project`` (see :func:`_gcloud_adc_login`).

    Parameters
    ----------
    allow_skip : bool
        Unused for now; accepted for signature parity with the other login
        flows in the unified path.

    Returns
    -------
    bool
        ``True`` once BigQuery is configured.

    Raises
    ------
    typer.Exit
        With code 1 if ``gcloud`` is missing (status left ``not_configured``
        — a setup gap, not an auth failure) or if the ``gcloud`` login fails
        (status ``failed``). Errors are owned here, matching
        :func:`_login_databricks`, so the caller stays a bare call.
    """
    try:
        if shutil.which("gcloud") is None:
            raise BinaryNotFoundError(
                "gcloud CLI not found. Install it first:\n"
                "  brew install --cask google-cloud-sdk\n"
                "Then re-run: pdl login -c bigquery"
            )

        saved = get_config_section("bigquery")
        default_project = saved.get("project", DEFAULT_BIGQUERY_PROJECT)
        project = _prompt("BigQuery project", default=default_project)

        console.print("\n  Running gcloud application-default login (a browser window may open)…\n")
        _gcloud_adc_login(project)
    except BinaryNotFoundError as exc:
        # Missing gcloud is a setup gap, not bad creds — print the install
        # guidance verbatim (format_error would collapse the multi-line hint).
        maybe_print_exception()
        console.print(f"\n[bold yellow]⚠[/] {exc}")
        save_status(BIGQUERY, ConnectionStatus.not_configured)
        raise typer.Exit(1) from None
    except subprocess.CalledProcessError as exc:
        # gcloud ran but the login itself failed (cancelled/denied).
        maybe_print_exception()
        console.print(
            f"[bold red]✗[/] BigQuery login failed: {format_error(exc)}\n"
            "  Re-run: [dim]pydatalake login --connection bigquery[/dim]"
        )
        save_status(BIGQUERY, ConnectionStatus.failed)
        raise typer.Exit(1) from None

    update_bigquery({"project": project})
    mark_authenticated(BIGQUERY)
    console.print(f"\n[green]✓[/] BigQuery configured (project={project})")
    return True


def _validate_warehouse_access(preset: TeamPreset, team: str) -> None:
    """Check that the preset warehouse is accessible to the authenticated user.

    Parameters
    ----------
    preset : TeamPreset
        Team preset with ``server_hostname``, ``http_path``, and ``profile``.
    team : str
        Team name, used in error messages.
    """
    if not preset.server_hostname or not preset.http_path:
        return

    warehouse_id = preset.http_path.removeprefix(_WH_PATH_PREFIX)
    with console.status("[bold]Validating warehouse access…[/]"):
        warehouses = _fetch_warehouses(preset.server_hostname, preset.profile)

    # SDK unavailable or API call failed — skip validation gracefully
    if not warehouses:
        return

    accessible_ids = {wh.id for wh in warehouses}
    if warehouse_id not in accessible_ids:
        save_status(DATABRICKS, ConnectionStatus.failed)
        word = _constants.PRESET_NAME
        console.print(
            f"\n[bold red]✗[/] You don't have access to the SQL warehouse for"
            f" {word} [bold]{team}[/].\n\n"
            f"  You may have selected the wrong {word}. View available {word}s:\n"
            f"  [dim]pydatalake {word}s[/dim]\n\n"
            "  Then re-run with the correct one:\n"
            f"  [dim]{_login_preset_command('<name>')}[/dim]\n\n"
            "  Or configure manually with prompts:\n"
            "  [dim]pydatalake login[/dim]\n"
        )
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# Team preset login
# ---------------------------------------------------------------------------


def _login_team(team: str, *, reset_profile: bool = False) -> None:
    """Run the full login flow for a predefined team preset.

    Writes preset config for all backend sections, then verifies AWS
    authentication followed by Databricks OAuth.  Skips host/profile prompts.
    If the preset omits ``http_path``, interactively prompts for cluster and
    warehouse after OAuth.

    Parameters
    ----------
    team : str
        Team name matching a key in ``TEAM_PRESETS``.
    """
    preset = TEAM_PRESETS[team]

    # 1. Write config sections from preset, REPLACING them wholesale so a prior
    #    team's keys (e.g. cluster_id, data_source) never leak through. Defer
    #    databricks_sql until warehouse access is validated.
    cfg = preset.to_config()
    deferred_sql = cfg.pop("databricks_sql", None)
    replace_sections(cfg)
    set_team(team)  # merges into [cli], preserving update-check/connection keys
    console.print(f"[green]✓[/] Config saved for {_constants.PRESET_NAME} [bold]{team}[/bold]")

    # 2. Athena auth (skipped for Databricks-only teams)
    if preset.has_aws:
        console.print("\n[bold]Authenticating with Athena...[/]")
        try:
            validate_credentials(
                preset.aws_account_id, preset.aws_role, preset.aws_profile, force_auth=True
            )
            console.print("[green]✓[/] Athena authentication successful")
            mark_authenticated(ATHENA)
        except (AuthenticationError, BinaryNotFoundError, subprocess.CalledProcessError) as exc:
            maybe_print_exception()
            help_text = preset.aws_access_help
            hint = textwrap.indent(help_text.strip(), "  ") + "\n" if help_text else ""
            console.print(
                f"[bold yellow]⚠[/] AWS authentication failed: {format_error(exc)}\n"
                f"{hint}"
                "  Continuing with Databricks.\n"
                "  Fix later with: [dim]pydatalake login --connection aws[/dim]\n"
            )
            save_status(ATHENA, ConnectionStatus.failed)
    else:
        console.print(f"\n[dim]Skipping AWS — {_constants.PRESET_NAME} is Databricks-only[/dim]")
        save_status(ATHENA, ConnectionStatus.not_configured)
        # Clear any stale [athena] section from a prior login. Reload fresh —
        # replace_sections()/set_team() above already wrote to disk.
        current = load_config()
        if "athena" in current:
            del current["athena"]
            save_config(current)

    # 3. Databricks login
    if preset.has_databricks:
        # Preset includes host/profile → run OAuth without prompting for workspace URL
        console.print("\n[bold]Authenticating with Databricks...[/]")
        if reset_profile:
            _reset_profile_host(preset.profile, preset.host)
        if not _is_interactive():
            _print_non_interactive_skip(_login_preset_command(team))
        else:
            databricks_bin = require_databricks_cli()
            rerun_cmd = _login_preset_command(team)
            if not reset_profile:
                _require_profile_host(preset.profile, preset.host, rerun_cmd)
            cmd = [
                databricks_bin,
                "auth",
                "login",
                "--host",
                preset.host,
                "--profile",
                preset.profile,
            ]
            if _run_oauth_login(cmd) != 0:
                _print_oauth_failure(rerun_cmd)
                save_status(DATABRICKS, ConnectionStatus.failed)
                raise typer.Exit(1)
            console.print("[green]✓[/] Databricks authentication successful")
            mark_authenticated(DATABRICKS)
            if not preset.http_path:
                _select_warehouse(
                    preset.host, preset.profile, team=team, access_help=preset.access_help
                )
            else:
                _validate_warehouse_access(preset, team)
                if deferred_sql:
                    update_config({"databricks_sql": deferred_sql})
            # A cluster is needed regardless of how the warehouse was resolved.
            # When the preset omits cluster_id, persist one (auto-selected) so
            # sparkremote / RemoteSession work; to_config() already wrote it
            # otherwise, so skip the needless SDK call.
            if not preset.cluster_id:
                _select_cluster(
                    preset.host, preset.profile, team=team, access_help=preset.access_help
                )
    else:
        # No Databricks preset → interactive flow (user picks host/cluster/warehouse)
        _login_databricks()

    _print_config()


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------


def _resolve_login_connection(
    connection: str | None,
    only: str | None,
) -> str | None:
    """Resolve the effective connection name from ``--connection`` and deprecated ``--only``."""
    if connection is not None and only is not None:
        console.print(
            "[bold red]Error:[/] Cannot use both --connection and --only.\n"
            "Use [bold]--connection[/bold] (--only is deprecated)."
        )
        raise typer.Exit(1)

    value = connection if connection is not None else only
    if value is None:
        return None

    if value == "bq":
        value = "bigquery"

    if only is not None:
        warnings.warn(
            "'--only' is deprecated for 'pydatalake login', use '--connection' instead.",
            DeprecationWarning,
            stacklevel=3,
        )
        console.print("[yellow]⚠ --only is deprecated, use --connection instead.[/yellow]")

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


# Steps a site's own ``login`` command can reuse (docs/user-guide/site-customization.md).
resolve_login_connection = _resolve_login_connection
check_databricks_cli = _check_databricks_cli
login_databricks = _login_databricks
login_athena = _login_athena
print_config = _print_config


@app.command(rich_help_panel="Auth & Setup")
def login(
    host: Annotated[str | None, typer.Option(help="Databricks workspace URL")] = None,
    profile: Annotated[str | None, typer.Option(help="Databricks config profile")] = None,
    team: Annotated[
        str | None,
        typer.Option("--preset", "--team", help="Preset to apply (skips all prompts)"),
    ] = None,
    connection: Annotated[
        str | None,
        typer.Option(
            "-c", "--connection", help="Configure a single connection: databricks, aws, or bigquery"
        ),
    ] = None,
    auto: Annotated[
        bool,
        typer.Option(
            "--auto",
            help="Skip prompts and auto-select best defaults (agent-friendly). "
            "Implies --connection databricks.",
        ),
    ] = False,
    only: Annotated[
        str | None,
        typer.Option(help="(deprecated) Use --connection instead", hidden=True),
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
    """Authenticate with Databricks and AWS."""
    # --auto is Databricks-only and cannot combine with a preset.
    if auto and team:
        console.print(
            f"[bold red]Error:[/] --auto cannot be combined with --{_constants.PRESET_NAME}.\n"
            "Use [bold]--connection databricks --auto[/bold]."
        )
        raise typer.Exit(1)

    # --preset: use a predefined preset (no prompts)
    if team:
        if team not in TEAM_PRESETS:
            available = ", ".join(sorted(TEAM_PRESETS.keys()))
            console.print(
                f"[bold red]Error:[/] Unknown {_constants.PRESET_NAME} [bold]{team}[/bold].\n"
                f"Available {_constants.PRESET_NAME}s: {available}"
            )
            raise typer.Exit(1)
        _login_team(team, reset_profile=reset_profile)
        return

    resolved = _resolve_login_connection(connection, only)

    if resolved is not None and resolved not in _VALID_CONNECTIONS:
        console.print(
            f"[bold red]Error:[/] Unknown connection [bold]{resolved}[/bold].\n"
            f"Valid options: {', '.join(_VALID_CONNECTIONS)}"
        )
        raise typer.Exit(1)

    # --auto implies the Databricks flow; it cannot target AWS. When no
    # connection/host/profile is given, --auto defaults to Databricks.
    if auto:
        if resolved == "aws":
            console.print(
                "[bold red]Error:[/] --auto is not supported with "
                "[bold]--connection aws[/bold] — it is Databricks-only."
            )
            raise typer.Exit(1)
        if resolved is None and not host and not profile:
            resolved = "databricks"

    # --host or --profile: go straight to Databricks only (backward compat)
    if host or profile:
        _login_databricks(host, profile, auto=auto, reset_profile=reset_profile)
        set_team(None)
        _print_config()
        return

    # --connection databricks
    if resolved == "databricks":
        _login_databricks(host, profile, auto=auto, reset_profile=reset_profile)
        set_team(None)
        _print_config()
        return

    # --connection aws
    if resolved == "aws":
        _login_athena()
        set_team(None)
        _print_config()
        return

    # --connection bigquery
    if resolved == "bigquery":
        _login_bigquery()
        set_team(None)
        _print_config()
        return

    # Default: configure both connections in sequence
    console.print("\n  [bold]Setting up pydatalake[/]\n")
    console.print("  [dim]Press Enter to accept defaults shown in brackets.[/dim]")
    console.print(
        "  [dim]Use --connection databricks or --connection aws to configure one.[/dim]\n"
    )

    any_configured = False

    # --- Step 1: AWS ---
    console.rule("[bold]Step 1/2: AWS[/]  (Athena)")
    try:
        if _login_athena(allow_skip=True):
            any_configured = True
        else:
            console.print(
                "\n  [dim]Skipping AWS.[/dim]\n"
                "  [dim]Configure later with:[/dim] "
                "[bold]pydatalake login --connection aws[/bold]\n"
            )
            save_status(ATHENA, ConnectionStatus.not_configured)
    except (AuthenticationError, BinaryNotFoundError, subprocess.CalledProcessError) as exc:
        maybe_print_exception()
        console.print(
            f"[bold yellow]⚠[/] AWS authentication failed: {format_error(exc)}\n"
            "  Continuing with Databricks.\n"
            "  Fix later with: [dim]pydatalake login --connection aws[/dim]\n"
        )
        save_status(ATHENA, ConnectionStatus.failed)

    # --- Step 2: Databricks ---
    console.rule("[bold]Step 2/2: Databricks[/]  (SQL warehouse + cluster)")
    if _check_databricks_cli() is None:
        console.print(
            "\n  [yellow]⚠[/] Databricks CLI not found — skipping Databricks setup.\n"
            "    Install later: [dim]brew tap databricks/tap && brew install databricks[/dim]\n"
            "    Then run: [dim]pydatalake login --connection databricks[/dim]\n"
        )
    else:
        _login_databricks(host, profile, reset_profile=reset_profile)
        any_configured = True

    if not any_configured:
        console.print(
            "\n[bold red]Error:[/] No connection was configured.\n"
            "Install the Databricks CLI or configure AWS credentials to continue."
        )
        raise typer.Exit(1)

    set_team(None)
    _print_config()
