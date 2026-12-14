"""Shared CLI helpers."""

from __future__ import annotations

import json
import logging
import re
import shutil
import sys
import warnings
from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import typer
from rich.markup import escape

import pydatalake.cli as _cli_mod
from pydatalake import _site
from pydatalake.cli import console
from pydatalake.cli._internal.connection_status import ATHENA, BIGQUERY, _is_configured
from pydatalake.dbx._config import load_config
from pydatalake.exceptions import QueryRefusedError

if TYPE_CHECKING:
    from rich.console import Console


def require_databricks_cli() -> str:
    """Return the path to the ``databricks`` binary, or exit with an error.

    Returns
    -------
    str
        Absolute path to the ``databricks`` executable.

    Raises
    ------
    typer.Exit
        If the binary is not found on ``$PATH``.
    """
    databricks_bin = shutil.which("databricks")
    if databricks_bin:
        return databricks_bin

    console.print(
        "[bold red]Error:[/] Databricks CLI not found.\n"
        "Install it with:\n"
        "   brew tap databricks/tap\n"
        "   brew install databricks\n"
        "More info: https://docs.databricks.com/aws/en/dev-tools/cli/install",
    )
    raise typer.Exit(1)


def format_error(exc: Exception) -> str:
    """Extract a human-readable message from a backend exception.

    Strips ANSI escape codes (common in remote Spark tracebacks) and walks
    the traceback lines in reverse to surface the final ``Exception`` or
    ``Error`` line.
    """
    if isinstance(exc, QueryRefusedError):
        # Written for the user, and may span several lines.
        return str(exc)
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(exc))
    lines = [ln.strip() for ln in msg.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if "Exception" in ln or "Error" in ln:
            return ln
    return msg


def is_auth_failure(exc: Exception) -> bool:
    """Return ``True`` only for authentication/credential failures.

    Distinguishes a genuine auth/credential problem (expired token, access
    denied) from a transient or operational error (cold-start, network blip,
    timeout, query error). Connection-status persistence uses this so a
    non-auth failure does not flip a backend's stored status to ``failed`` --
    the credentials are still fine. Composes the existing backend-specific
    classifiers rather than re-matching their patterns.

    Parameters
    ----------
    exc : Exception
        The exception raised by a connection attempt.

    Returns
    -------
    bool
        ``True`` if *exc* indicates an authentication/credential failure.
    """
    from pydatalake.auth import is_expired_aws_credentials_error
    from pydatalake.backends.duckdb import DuckDBBackend
    from pydatalake.core._fetcher import _is_access_denied_error
    from pydatalake.exceptions import AuthenticationError

    return (
        isinstance(exc, AuthenticationError)
        or _is_access_denied_error(exc)
        or DuckDBBackend._is_expired_token_error(exc)
        or is_expired_aws_credentials_error(exc)
    )


def validate_backend_config(backend_name: str) -> None:
    """Check that required backend config exists, or exit with an error."""
    config = load_config()

    if backend_name == "sqlwarehouse":
        sql_cfg = config.get("databricks_sql", {})
        if not sql_cfg.get("server_hostname") or not sql_cfg.get("http_path"):
            console.print(
                "[bold red]Error:[/] SQL warehouse not configured. Run: "
                "pydatalake config --server-hostname <host> --http-path <path>"
            )
            raise typer.Exit(1)
    elif backend_name == "sparkremote":
        if not config.get("databricks", {}).get("cluster_id"):
            console.print(
                "[bold red]Error:[/] No cluster_id configured.\n"
                "Run with [bold]--backend athena[/] or set a cluster ID with:\n"
                "  pydatalake config -c <cluster-id>"
            )
            raise typer.Exit(1)
    elif backend_name == "athena":
        if not _is_configured(config, ATHENA):
            console.print(
                "[bold yellow]Warning:[/] Athena not configured.\n"
                "Run [bold]pydatalake login --connection aws[/bold] to set up AWS credentials."
            )
            raise typer.Exit(1)
    elif backend_name == "bigquery":
        if not _is_configured(config, BIGQUERY):
            console.print(
                "[bold yellow]Warning:[/] BigQuery not configured.\n"
                "Run [bold]pdl login -c bigquery[/bold] to authenticate and set "
                "the project."
            )
            raise typer.Exit(1)


def maybe_print_exception() -> None:
    """Print a Rich traceback to stderr when DEBUG mode is active."""
    if _cli_mod.DEBUG:
        console.print_exception()


def error_envelope(
    exc: Exception,
    backend_name: str | None,
    fallback_name: str,
) -> dict[str, object]:
    """Build the error envelope for CLI JSON output."""
    envelope: dict[str, object] = {
        "status": "FAILED",
        "error": format_error(exc),
        "backend": backend_name if isinstance(backend_name, str) else fallback_name,
    }
    if isinstance(exc, QueryRefusedError) and exc.findings is not None:
        envelope["findings"] = exc.findings
    return envelope


def handle_error(
    exc: Exception,
    *,
    is_json: bool = False,
    backend_name: str | None = None,
    fallback_name: str = "",
) -> None:
    """Print an error (or JSON envelope) and exit.

    When ``DEBUG`` is enabled the full traceback is rendered to stderr
    via Rich's ``print_exception``.

    Parameters
    ----------
    exc : Exception
        The caught exception.
    is_json : bool
        Whether to emit a JSON error envelope to stdout.
    backend_name : str | None
        Resolved backend name (may be ``None`` if the fetcher was never created).
    fallback_name : str
        Backend name to use in the envelope when *backend_name* is ``None``.
    """
    maybe_print_exception()

    if is_json:
        env = error_envelope(exc, backend_name, fallback_name)
        sys.stdout.write(json.dumps(env, indent=2, default=str))
    else:
        console.print(f"[bold red]Error:[/] {escape(format_error(exc))}")

    raise typer.Exit(1)


def build_fetcher_kwargs(
    backend_name: str,
    database: str,
    sql_dialect: str | None,
    fallback_backend: str | None,
    *,
    no_cache: bool = False,
    workgroup: str | None = None,
    aws_profile: str | None = None,
    region: str | None = None,
    data_source: str | None = None,
) -> dict[str, Any]:
    """Build keyword arguments for ``DataFetcher`` from CLI options."""
    kwargs: dict[str, Any] = {
        "backend": backend_name,
        "database": database,
        "fallback_backend": fallback_backend,
    }
    if no_cache:
        kwargs["athena_cache_seconds"] = None
        kwargs["athena_result_reuse_minutes"] = None
        kwargs["query_cache_seconds"] = None
    for key, value in [
        ("sql_dialect", sql_dialect),
        ("workgroup", workgroup),
        ("aws_profile", aws_profile),
        ("region", region),
        ("data_source", data_source),
    ]:
        if value is not None:
            kwargs[key] = value
    return kwargs


@contextmanager
def surfaced_warnings(target_console: Console) -> Generator[None, None, None]:
    """Print warnings raised inside the block whose category is in ``_site.surfaced_warnings``."""
    categories = tuple(_site.surfaced_warnings)
    with warnings.catch_warnings(record=True) as caught:
        for category in categories:
            warnings.simplefilter("always", category)
        try:
            yield
        finally:
            for warning in caught:
                if issubclass(warning.category, categories):
                    target_console.print(f"[bold yellow]Warning:[/] {escape(str(warning.message))}")


@contextmanager
def status_from_logs(
    target_console: Console,
    initial_message: str,
    logger_name: str = "pydatalake",
) -> Generator[None, None, None]:
    """Rich spinner whose text updates from log messages.

    Attaches a temporary ``logging.Handler`` to *logger_name* that forwards
    each INFO-level record to ``status.update()``.  The handler and any
    logger-level override are cleaned up on exit.

    Parameters
    ----------
    target_console
        The Rich ``Console`` instance (typically stderr) to display the spinner on.
    initial_message
        Text shown until the first log message arrives.
    logger_name
        Dotted logger name to listen on.
    """

    class _SpinnerHandler(logging.Handler):
        def __init__(self, status: Any) -> None:
            super().__init__(level=logging.INFO)
            self._status = status

        def emit(self, record: logging.LogRecord) -> None:
            try:
                self._status.update(f"[bold blue]{record.getMessage()}[/]")
            except Exception:
                self.handleError(record)

    logger = logging.getLogger(logger_name)
    with target_console.status(f"[bold blue]{initial_message}[/]", spinner="dots") as status:
        handler = _SpinnerHandler(status)
        logger.addHandler(handler)
        prev_propagate = logger.propagate
        logger.propagate = False
        prev_level = logger.level
        logger.setLevel(logging.INFO)
        try:
            yield
        finally:
            logger.removeHandler(handler)
            logger.setLevel(prev_level)
            logger.propagate = prev_propagate
