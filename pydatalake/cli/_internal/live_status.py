"""Live credential probes behind ``pydatalake status --live``.

Each probe checks the saved credentials against the backend under a deadline.
``unreachable`` (timeout, network error) is display-only and never persisted.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from pydatalake import _constants
from pydatalake._constants import DEFAULT_AWS_PROFILE, DEFAULT_DBX_PROFILE
from pydatalake._lazy import lazy_import
from pydatalake.auth import aws_credential_state
from pydatalake.cli._internal.connection_status import (
    ALL_CONNECTIONS,
    ATHENA,
    BIGQUERY,
    DATABRICKS,
    UNREACHABLE,
    ConnectionStatus,
    DisplayState,
    _is_configured,
    save_status,
)
from pydatalake.cli._internal.helpers import format_error
from pydatalake.dbx._auth import dbx_sdk, hard_auth_error_kind, is_network_error
from pydatalake.dbx._host import _token_cache_host_key

dbx_config = lazy_import("databricks.sdk.config")
dbx_errors = lazy_import("databricks.sdk.errors")
google_auth_exceptions = lazy_import("google.auth.exceptions")
BigQueryBackend = lazy_import("pydatalake.backends.bigquery", "BigQueryBackend")

# Per-request timeout (STS uses its own 5s bound in ``pydatalake.auth``).
_PROBE_TIMEOUT_SECONDS = 5
# Whole-probe cap: credential-helper subprocesses have no timeout of their own.
_DEADLINE_SECONDS = 2 * _PROBE_TIMEOUT_SECONDS

_CONNECTED = ConnectionStatus.connected
_FAILED = ConnectionStatus.failed

Outcome = tuple[DisplayState, str | None]


class _MissingPackage(str):
    """``failed`` detail for a client package that is not installed.

    A ``str`` so probes keep returning plain ``(state, detail)`` outcomes;
    ``extra`` is the pydatalake extra that installs the package.
    """

    extra: str

    def __new__(cls, package: str, extra: str) -> _MissingPackage:
        detail = super().__new__(
            cls, f'{package} not installed — pip install "{_constants.PACKAGE_NAME}[{extra}]"'
        )
        detail.extra = extra
        return detail


def _missing(package: str, extra: str) -> Outcome:
    return _FAILED, _MissingPackage(package, extra)


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Outcome of one probe; ``detail`` explains ``failed``/``unreachable``.

    ``missing_extra`` is set when the probe failed only because the client
    package is not installed: the extra to install, not a credential problem.
    """

    state: DisplayState
    detail: str | None = None
    elapsed_s: float = 0.0
    missing_extra: str | None = None


def _with_deadline(probe: Callable[[], Outcome], seconds: float) -> Outcome:
    """Run *probe* on a daemon thread; return ``unreachable`` on timeout or error."""
    outcome: list[Outcome] = []

    def run() -> None:
        try:
            outcome.append(probe())
        except Exception as exc:
            outcome.append((UNREACHABLE, format_error(exc)))

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    return outcome[0] if outcome else (UNREACHABLE, f"timed out after {seconds:g}s")


def _probe_databricks(config: dict) -> Outcome:
    """Resolve a token silently and confirm it with ``current_user.me()``."""
    section = config.get("databricks", {})
    try:
        sdk_config = dbx_config.Config(
            host=_token_cache_host_key(section["host"]),
            profile=section.get("profile", DEFAULT_DBX_PROFILE),
            http_timeout_seconds=_PROBE_TIMEOUT_SECONDS,
            retry_timeout_seconds=_PROBE_TIMEOUT_SECONDS,
        )
        dbx_sdk.WorkspaceClient(config=sdk_config).current_user.me()
    except ImportError:
        # Before the generic branch, which resolves SDK error classes lazily.
        return _missing("databricks-sdk", "dbx")
    except Exception as exc:
        if isinstance(exc, dbx_errors.Unauthenticated | dbx_errors.PermissionDenied):
            return _FAILED, format_error(exc)
        # Checked before the hard-auth patterns, which also match a CLI token
        # refresh that failed only because the network did.
        if is_network_error(exc):
            return UNREACHABLE, format_error(exc)
        match hard_auth_error_kind(exc):
            case "ambiguous":
                return _FAILED, "two ~/.databrickscfg profiles share this host"
            case "expired":
                return _FAILED, "refresh token missing or expired"
        return UNREACHABLE, format_error(exc)
    return _CONNECTED, None


def _probe_aws(config: dict) -> Outcome:
    """Run the STS identity check for the configured AWS profile."""
    profile = config.get("athena", {}).get("aws_profile", DEFAULT_AWS_PROFILE)
    match aws_credential_state(profile):
        case "valid":
            return _CONNECTED, None
        case "invalid":
            return _FAILED, "credentials expired or invalid"
        case "unavailable":
            return _missing("boto3", "athena")
        case _:
            return UNREACHABLE, "AWS STS did not respond"


def _probe_bigquery(config: dict) -> Outcome:
    """Run the backend's ``SELECT 1`` auth check with a request timeout."""
    try:
        backend = BigQueryBackend(project=config["bigquery"]["project"])
    except ImportError:
        return _missing("google-cloud-bigquery", "bigquery")
    try:
        backend.authenticate(timeout=_PROBE_TIMEOUT_SECONDS)
    except Exception as exc:
        # ``authenticate`` wraps every failure in AuthenticationError; classify the cause.
        cause = exc.__cause__ if isinstance(exc.__cause__, Exception) else exc
        # google-auth marks transient token-endpoint failures as retryable.
        if getattr(cause, "retryable", False):
            return UNREACHABLE, format_error(cause)
        credential_errors = (
            google_auth_exceptions.DefaultCredentialsError,
            google_auth_exceptions.RefreshError,
        )
        if isinstance(cause, credential_errors) or backend._is_auth_error(cause):
            return _FAILED, "credentials expired or invalid"
        return UNREACHABLE, format_error(cause)
    return _CONNECTED, None


_PROBES: dict[str, Callable[[dict], Outcome]] = {
    DATABRICKS: _probe_databricks,
    ATHENA: _probe_aws,
    BIGQUERY: _probe_bigquery,
}


def probe_connections(config: dict) -> dict[str, ProbeResult]:
    """Probe each configured connection, in ``ALL_CONNECTIONS`` order.

    ``connected``/``failed`` are saved without stamping ``authed_at``;
    ``unreachable`` is not saved, and neither is a ``failed`` caused only by a
    missing client package, which says nothing about the credentials.
    """
    results: dict[str, ProbeResult] = {}
    for name in ALL_CONNECTIONS:
        if not _is_configured(config, name):
            results[name] = ProbeResult(ConnectionStatus.not_configured)
            continue
        start = time.monotonic()
        state, detail = _with_deadline(partial(_PROBES[name], config), _DEADLINE_SECONDS)
        missing_extra = detail.extra if isinstance(detail, _MissingPackage) else None
        results[name] = ProbeResult(
            state,
            None if detail is None else str(detail),
            time.monotonic() - start,
            missing_extra,
        )
        if state != UNREACHABLE and missing_extra is None:
            save_status(name, state)
    return results
