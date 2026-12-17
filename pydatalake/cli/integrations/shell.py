"""CLI command for an interactive Python REPL on a Databricks cluster.

Exposes ``pydatalake shell`` which drops the user into a prompt where each line
is evaluated on the cluster via RemoteSession, state persisting across inputs.
"""

from typing import Annotated

import typer
from rich.markup import escape

from pydatalake.cli import app, console
from pydatalake.cli._internal.helpers import maybe_print_exception
from pydatalake.remote_session import RemoteSession
from pydatalake.repl import RemoteRepl


@app.command(rich_help_panel="execution")
def shell(
    cluster_id: Annotated[
        str | None, typer.Option("-c", "--cluster-id", help="Databricks cluster ID")
    ] = None,
    cluster_name: Annotated[
        str | None, typer.Option("--cluster-name", help="Databricks cluster name")
    ] = None,
    profile: Annotated[str | None, typer.Option(help="Databricks config profile")] = None,
    host: Annotated[str | None, typer.Option(help="Databricks workspace URL")] = None,
) -> None:
    """Start an interactive Python REPL that runs on a Databricks cluster.

    Each line you type is executed on the cluster and its state persists across
    lines. A trailing bare expression echoes its ``repr()``. Use ``:help`` for
    meta-commands, ``:exit`` or Ctrl-D to leave.

    Cluster resolution matches ``RemoteSession``: flag, then
    ``DATABRICKS_CLUSTER_ID``, then ``~/.pydatalake.toml``.
    """
    try:
        session = RemoteSession(
            cluster_id=cluster_id,
            cluster_name=cluster_name,
            profile=profile,
            host=host,
        )
    except Exception as exc:
        maybe_print_exception()
        console.print(f"[bold red]Error:[/] {escape(str(exc))}")
        raise typer.Exit(1) from None

    console.print(f"[green]pydatalake: connected to cluster {session._cluster_id}[/]")
    console.print("[dim]Type :help for commands, :exit or Ctrl-D to leave.[/]")
    RemoteRepl(session).interact()
