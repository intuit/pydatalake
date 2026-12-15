"""CLI command for generating IDE JDBC data sources.

``pdl jdbc-setup`` writes an IntelliJ-family ``dataSources.xml`` entry so
users can open PyCharm/DataGrip/IntelliJ and immediately see their
pydatalake-configured backend in the Database tool.

Supports Athena and Databricks SQL warehouse backends.
"""

from __future__ import annotations

import json
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Annotated

import typer

from pydatalake import _constants
from pydatalake._constants import (
    DEFAULT_AWS_PROFILE,
    DEFAULT_DATA_SOURCE,
    DEFAULT_DBX_PROFILE,
    DEFAULT_REGION,
    DEFAULT_WORKGROUP,
)
from pydatalake._ide import (
    build_athena_datasource,
    build_databricks_sqlwarehouse_datasource,
    datasource_to_string,
    merge_datasource,
)
from pydatalake.cli import app, console
from pydatalake.cli._internal.helpers import (
    format_error,
    maybe_print_exception,
    require_databricks_cli,
)
from pydatalake.cli.auth.auth import _auth_athena, _auth_databricks
from pydatalake.dbx._config import get_athena_config, get_section

_DEFAULT_OUTPUT = Path(".idea") / "dataSources.xml"
_DEFAULT_ATHENA_NAME = "Athena (pydatalake)"
_DEFAULT_DBX_NAME = "Databricks SQL (pydatalake)"
_SUPPORTED_IDES = {"pycharm", "intellij", "datagrip"}
_JDBC_INCOMPATIBLE_BACKENDS = {"sparkremote", "duckdb"}


def _resolve_athena_settings() -> tuple[dict[str, str], str, str, str, str]:
    """Return Athena config and resolved defaults.

    Falls back to the ``pydatalake._constants`` defaults for any key that
    is absent from the ``[athena]`` section.

    Raises
    ------
    typer.Exit
        If no ``[athena]`` section is configured.
    """
    cfg = get_athena_config()
    if not cfg:
        word = _constants.PRESET_NAME
        console.print(
            "[bold red]Error:[/] No [athena] section in ~/.pydatalake.toml.\n"
            f"Run: [bold]pydatalake login --{word} <{word}>[/bold]"
        )
        raise typer.Exit(1)

    region = cfg.get("region", DEFAULT_REGION)
    aws_profile = cfg.get("aws_profile", DEFAULT_AWS_PROFILE)
    workgroup = cfg.get("workgroup", DEFAULT_WORKGROUP)
    data_source = cfg.get("data_source", DEFAULT_DATA_SOURCE)
    return cfg, region, aws_profile, workgroup, data_source


def _print_dry_run(output: Path, ds: ET.Element) -> None:
    """Print dry-run output for a generated datasource entry."""
    console.print(f"[dim]Would write to {output}:[/dim]")
    typer.echo(datasource_to_string(ds))


def _setup_athena(
    *,
    output: Path,
    name: str,
    no_refresh: bool,
    dry_run: bool,
) -> None:
    """Generate (and optionally merge) an Athena data source entry."""
    athena_cfg, region, aws_profile, workgroup, data_source = _resolve_athena_settings()

    if not no_refresh and not dry_run:
        if not athena_cfg.get("aws_account_id") or not athena_cfg.get("aws_role"):
            console.print(
                "[yellow]⚠[/] Skipping credential refresh: [athena] is missing "
                "aws_account_id / aws_role. Run [bold]pydatalake login -c aws[/bold] "
                "to configure them, or [bold]pdl auth -c aws[/bold] to refresh manually."
            )
        elif not _auth_athena(athena_cfg):
            console.print(
                "[yellow]⚠[/] Credential refresh failed; continuing with existing "
                "credentials. Run [bold]pdl auth -c aws[/bold] before querying."
            )

    ds = build_athena_datasource(
        region=region,
        aws_profile=aws_profile,
        workgroup=workgroup,
        name=name,
        data_source=data_source,
    )

    if dry_run:
        _print_dry_run(output, ds)
        return

    merge_datasource(output, ds)

    console.print(
        f"[green]✓[/] Wrote Athena data source [bold]{name}[/bold] to {output}\n"
        f"  Region:    {region}\n"
        f"  Profile:   {aws_profile}\n"
        f"  Workgroup: {workgroup}\n"
        f"  Catalog:   {data_source}\n\n"
        "Open PyCharm → Database tool to use it.\n\n"
        "When credentials expire, just re-run:\n"
        "  [bold]pydatalake jdbc-setup athena[/bold]\n"
        f"[dim]Tip: delete the old '{name}' entry from your IDE's Database tool "
        "after refreshing to avoid stale connections piling up.[/dim]"
    )


def _resolve_sqlwarehouse_settings() -> tuple[str, str, str, str | None, str | None]:
    """Return SQL warehouse settings from config.

    Returns
    -------
    tuple[str, str, str, str | None, str | None]
        ``(server_hostname, http_path, profile, sql_catalog, sql_schema)``.

    Raises
    ------
    typer.Exit
        If required Databricks SQL warehouse config is missing.
    """
    sql_cfg = get_section("databricks_sql")
    if not sql_cfg:
        console.print(
            "[bold red]Error:[/] No databricks_sql section in ~/.pydatalake.toml.\n"
            "Run: [bold]pydatalake login --connection databricks[/bold]"
        )
        raise typer.Exit(1)

    server_hostname = sql_cfg.get("server_hostname")
    http_path = sql_cfg.get("http_path")
    if not server_hostname or not http_path:
        console.print(
            "[bold red]Error:[/] Missing databricks_sql.server_hostname/http_path.\n"
            "Run: [bold]pydatalake config --server-hostname <host> --http-path <path>[/bold]"
        )
        raise typer.Exit(1)

    server_hostname = server_hostname.replace("https://", "").replace("http://", "").rstrip("/")

    profile = get_section("databricks").get("profile", DEFAULT_DBX_PROFILE)
    sql_catalog = sql_cfg.get("catalog")
    sql_schema = sql_cfg.get("schema")
    return server_hostname, http_path, profile, sql_catalog, sql_schema


def _mint_databricks_access_token(
    *,
    server_hostname: str,
    profile: str,
) -> tuple[str, str | None]:
    """Mint a short-lived Databricks access token from CLI auth context."""
    databricks_bin = require_databricks_cli()
    cmd = [
        databricks_bin,
        "auth",
        "token",
        "--host",
        f"https://{server_hostname}",
        "--profile",
        profile,
        "--output",
        "json",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        payload = json.loads(result.stdout)
    except subprocess.CalledProcessError as exc:
        maybe_print_exception()
        console.print(
            "[bold red]Error:[/] Could not mint Databricks access token.\n"
            f"{format_error(exc)}\n"
            "Run [bold]pydatalake auth -c databricks[/bold] and try again."
        )
        raise typer.Exit(1) from exc
    except json.JSONDecodeError as exc:
        console.print("[bold red]Error:[/] Databricks token response was not valid JSON.")
        raise typer.Exit(1) from exc

    token = payload.get("access_token")
    if not token:
        console.print("[bold red]Error:[/] Databricks token response missing access_token.")
        raise typer.Exit(1)
    return token, payload.get("expiry")


def _setup_sqlwarehouse(
    *,
    output: Path,
    name: str,
    no_refresh: bool,
    dry_run: bool,
) -> None:
    """Generate (and optionally merge) a Databricks SQL warehouse data source entry."""
    project_dir = Path.cwd()
    server_hostname, http_path, profile, sql_catalog, sql_schema = _resolve_sqlwarehouse_settings()

    if not no_refresh and not dry_run:
        dbx_cfg = get_section("databricks")
        if not dbx_cfg.get("host"):
            console.print(
                "[yellow]⚠[/] Skipping OAuth refresh: [databricks] is missing host. "
                "Run [bold]pydatalake login -c databricks[/bold] to configure it."
            )
        elif not _auth_databricks(dbx_cfg):
            console.print(
                "[yellow]⚠[/] OAuth refresh failed; continuing with existing token. "
                "Run [bold]pydatalake auth -c databricks[/bold] manually if minting fails."
            )

    if dry_run:
        access_token = "<TOKEN_FROM_pydatalake_jdbc_setup>"
        expiry = None
    else:
        access_token, expiry = _mint_databricks_access_token(
            server_hostname=server_hostname,
            profile=profile,
        )

    ds = build_databricks_sqlwarehouse_datasource(
        server_hostname=server_hostname,
        http_path=http_path,
        access_token=access_token,
        name=name,
        sql_catalog=sql_catalog,
        sql_schema=sql_schema,
    )

    if dry_run:
        _print_dry_run(output, ds)
        return

    merge_datasource(output, ds)
    expiry_line = f"\n  Token expires: {expiry}" if expiry else ""
    console.print(
        f"[green]✓[/] Wrote Databricks SQL data source [bold]{name}[/bold] to {output}\n"
        f"  Host:      {server_hostname}\n"
        f"  HTTP Path: {http_path}\n"
        f"  Profile:   {profile}{expiry_line}\n\n"
        "Next steps:\n"
        "  1. Open any JetBrains IDE.\n"
        f"  2. Open this folder: [bold]{project_dir}[/bold]\n"
        "  3. Open the [bold]Database[/bold] tool window.\n"
        f"  4. Select [bold]{name}[/bold].\n"
        "  5. Run a query.\n\n"
        "When token expires, just re-run:\n"
        "  [bold]pydatalake jdbc-setup sqlwarehouse[/bold]\n"
        f"[dim]Tip: delete the old '{name}' entry from your IDE's Database tool "
        "after refreshing to avoid stale connections piling up.[/dim]"
    )


@app.command(name="jdbc-setup", rich_help_panel="integrations", no_args_is_help=True)
def jdbc_setup(
    backend: Annotated[
        str,
        typer.Argument(help="Backend to configure: athena or sqlwarehouse."),
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "-o",
            "--output",
            help="Target dataSources.xml path. Defaults to ./.idea/dataSources.xml.",
        ),
    ] = None,
    name: Annotated[
        str | None,
        typer.Option("--name", help="Display name for the data source."),
    ] = None,
    no_refresh: Annotated[
        bool,
        typer.Option(
            "--no-refresh",
            help="Skip automatic credential refresh before writing the data source.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Print the XML entry without writing any files."),
    ] = False,
    ide: Annotated[
        str,
        typer.Option(
            "--ide", help="Target IDE (pycharm, intellij, datagrip). All produce the same output."
        ),
    ] = "pycharm",
) -> None:
    """Generate an IDE Database-tool data source entry (PyCharm, DataGrip, IntelliJ)."""
    ide_lower = ide.lower()
    if ide_lower not in _SUPPORTED_IDES:
        console.print(
            f"[bold red]Error:[/] Unsupported IDE [bold]{ide}[/bold]. "
            f"Choose one of: {', '.join(sorted(_SUPPORTED_IDES))}."
        )
        raise typer.Exit(1)

    backend_lower = backend.lower()
    if backend_lower in _JDBC_INCOMPATIBLE_BACKENDS:
        console.print(
            f"[bold red]Error:[/] Backend [bold]{backend}[/bold] is not JDBC-compatible. "
            "Use 'athena' or 'sqlwarehouse'."
        )
        raise typer.Exit(1)
    if backend_lower not in {"athena", "sqlwarehouse"}:
        console.print(
            f"[bold red]Error:[/] Unknown backend [bold]{backend}[/bold]. "
            "Use [bold]athena[/bold] or [bold]sqlwarehouse[/bold]."
        )
        raise typer.Exit(1)

    resolved_output = (output or _DEFAULT_OUTPUT).expanduser()
    resolved_name = name or (
        _DEFAULT_ATHENA_NAME if backend_lower == "athena" else _DEFAULT_DBX_NAME
    )

    try:
        if backend_lower == "athena":
            _setup_athena(
                output=resolved_output,
                name=resolved_name,
                no_refresh=no_refresh,
                dry_run=dry_run,
            )
        else:
            _setup_sqlwarehouse(
                output=resolved_output,
                name=resolved_name,
                no_refresh=no_refresh,
                dry_run=dry_run,
            )
    except ET.ParseError as exc:
        console.print(
            f"[bold red]Error:[/] {resolved_output} is not valid XML: {exc}.\n"
            "Delete or fix the file and try again."
        )
        raise typer.Exit(1) from exc
    except OSError as exc:
        console.print(f"[bold red]Error:[/] Could not write {resolved_output}: {exc}")
        raise typer.Exit(1) from exc
