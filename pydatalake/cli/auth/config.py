"""CLI command for reading and writing ``~/.pydatalake.toml`` settings.

Exposes ``pydatalake config`` which can either display (``--show``) or
update settings across the *databricks*, *databricks_sql*, and *athena*
configuration sections.
"""

from typing import Annotated

import typer
from rich.table import Table

from pydatalake.cli import app, console
from pydatalake.dbx._config import CONFIG_PATH, load_config, save_config
from pydatalake.dbx._config import update as update_config

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _collect_section(pairs: dict[str, str | None]) -> dict[str, str]:
    """Build a config-section dict, keeping only non-``None`` values.

    Parameters
    ----------
    pairs : dict[str, str | None]
        Mapping of config key to the user-supplied CLI value (may be ``None``
        when the flag was not provided).

    Returns
    -------
    dict[str, str]
        Filtered mapping containing only the keys whose values are truthy.
    """
    return {k: v for k, v in pairs.items() if v}


def _print_flat_config(cfg: dict) -> None:
    """Print a nested config dict as flat ``section.key = value`` lines.

    Parameters
    ----------
    cfg : dict
        The configuration dictionary, potentially nested one level deep.
    """
    for key, value in cfg.items():
        if isinstance(value, dict):
            for sub_key, sub_value in value.items():
                console.print(f"  {key}.{sub_key} = {sub_value}")
        else:
            console.print(f"  {key} = {value}")


def _show_config() -> None:
    """Load and display config as a Rich table, or print a hint if empty."""
    cfg = load_config()
    if not cfg:
        console.print(
            "No configuration set. Run: pydatalake config -c <cluster-id> --profile <name>"
        )
        return
    table = Table(title="pydatalake config")
    table.add_column("Key")
    table.add_column("Value")
    for key, value in cfg.items():
        if isinstance(value, dict):
            for sub_key, sub_value in value.items():
                table.add_row(f"{key}.{sub_key}", str(sub_value))
        else:
            table.add_row(key, str(value))
    console.print(table)


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------


@app.command(rich_help_panel="Auth & Setup")
def config(
    cluster_id: Annotated[
        str | None, typer.Option("-c", "--cluster-id", help="Databricks cluster ID")
    ] = None,
    profile: Annotated[str | None, typer.Option(help="Databricks config profile")] = None,
    host: Annotated[str | None, typer.Option(help="Databricks workspace URL")] = None,
    server_hostname: Annotated[
        str | None,
        typer.Option("--server-hostname", help="SQL warehouse server hostname"),
    ] = None,
    http_path: Annotated[
        str | None,
        typer.Option("--http-path", help="SQL warehouse HTTP path"),
    ] = None,
    sql_catalog: Annotated[
        str | None,
        typer.Option("--sql-catalog", help="SQL warehouse default catalog"),
    ] = None,
    sql_schema: Annotated[
        str | None,
        typer.Option("--sql-schema", help="SQL warehouse default schema"),
    ] = None,
    database: Annotated[str | None, typer.Option(help="Athena database")] = None,
    data_source: Annotated[str | None, typer.Option(help="Athena data source")] = None,
    workgroup: Annotated[str | None, typer.Option(help="Athena workgroup")] = None,
    aws_profile: Annotated[str | None, typer.Option(help="AWS profile name")] = None,
    region: Annotated[str | None, typer.Option(help="AWS region")] = None,
    aws_account_id: Annotated[str | None, typer.Option(help="AWS account ID")] = None,
    aws_role: Annotated[str | None, typer.Option(help="AWS IAM role")] = None,
    show: Annotated[bool, typer.Option("--show", help="Show current configuration")] = False,
    purge: Annotated[bool, typer.Option("--purge", help="Delete ~/.pydatalake.toml")] = False,
    reset_update_check: Annotated[
        bool,
        typer.Option("--reset-update-check", help="Force next run to check for updates"),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation prompt")] = False,
) -> None:
    """Set pydatalake configuration."""
    # --reset-update-check: remove cached update state so the next run re-checks
    if reset_update_check:
        cfg = load_config()
        if "cli" in cfg:
            cfg["cli"].pop("last_update_check", None)
            cfg["cli"].pop("is_update_available", None)
            cfg["cli"].pop("latest_version", None)
            if not cfg["cli"]:
                del cfg["cli"]
        save_config(cfg)
        console.print("[green]✓[/] Update check reset — next run will check for updates.")
        return

    # --purge: delete config file and exit
    if purge:
        if not CONFIG_PATH.is_file():
            console.print("No config file to delete.")
            return
        if not yes:
            typer.confirm(f"Delete {CONFIG_PATH}?", abort=True)
        CONFIG_PATH.unlink()
        console.print(f"[green]✓[/] Deleted {CONFIG_PATH}")
        return

    # --show: display current config and exit
    if show:
        _show_config()
        return

    # Collect per-section updates, filtering out unset flags
    updates: dict = {}

    dbx_section = _collect_section({"cluster_id": cluster_id, "profile": profile, "host": host})
    if dbx_section:
        updates["databricks"] = dbx_section

    sql_section = _collect_section(
        {
            "server_hostname": server_hostname,
            "http_path": http_path,
            "catalog": sql_catalog,
            "schema": sql_schema,
        }
    )
    if sql_section:
        updates["databricks_sql"] = sql_section

    athena_section = _collect_section(
        {
            "database": database,
            "data_source": data_source,
            "workgroup": workgroup,
            "aws_profile": aws_profile,
            "region": region,
            "aws_account_id": aws_account_id,
            "aws_role": aws_role,
        }
    )
    if athena_section:
        updates["athena"] = athena_section

    if not updates:
        # No setter flags provided — default to showing config
        _show_config()
        return

    cfg = update_config(updates)
    console.print("[green]✓[/] Saved to ~/.pydatalake.toml")
    _print_flat_config(cfg)


@app.command(name="cfg", hidden=True)
def cfg(
    cluster_id: Annotated[
        str | None, typer.Option("-c", "--cluster-id", help="Databricks cluster ID")
    ] = None,
    profile: Annotated[str | None, typer.Option(help="Databricks config profile")] = None,
    host: Annotated[str | None, typer.Option(help="Databricks workspace URL")] = None,
    server_hostname: Annotated[
        str | None,
        typer.Option("--server-hostname", help="SQL warehouse server hostname"),
    ] = None,
    http_path: Annotated[
        str | None,
        typer.Option("--http-path", help="SQL warehouse HTTP path"),
    ] = None,
    sql_catalog: Annotated[
        str | None,
        typer.Option("--sql-catalog", help="SQL warehouse default catalog"),
    ] = None,
    sql_schema: Annotated[
        str | None,
        typer.Option("--sql-schema", help="SQL warehouse default schema"),
    ] = None,
    database: Annotated[str | None, typer.Option(help="Athena database")] = None,
    data_source: Annotated[str | None, typer.Option(help="Athena data source")] = None,
    workgroup: Annotated[str | None, typer.Option(help="Athena workgroup")] = None,
    aws_profile: Annotated[str | None, typer.Option(help="AWS profile name")] = None,
    region: Annotated[str | None, typer.Option(help="AWS region")] = None,
    aws_account_id: Annotated[str | None, typer.Option(help="AWS account ID")] = None,
    aws_role: Annotated[str | None, typer.Option(help="AWS IAM role")] = None,
    show: Annotated[bool, typer.Option("--show", help="Show current configuration")] = False,
    purge: Annotated[bool, typer.Option("--purge", help="Delete ~/.pydatalake.toml")] = False,
    reset_update_check: Annotated[
        bool,
        typer.Option("--reset-update-check", help="Force next run to check for updates"),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation prompt")] = False,
) -> None:
    """Set pydatalake configuration (alias for 'config')."""
    config(
        cluster_id=cluster_id,
        profile=profile,
        host=host,
        server_hostname=server_hostname,
        http_path=http_path,
        sql_catalog=sql_catalog,
        sql_schema=sql_schema,
        database=database,
        data_source=data_source,
        workgroup=workgroup,
        aws_profile=aws_profile,
        region=region,
        aws_account_id=aws_account_id,
        aws_role=aws_role,
        show=show,
        purge=purge,
        reset_update_check=reset_update_check,
        yes=yes,
    )
