"""Remote execution of Python code on a Databricks cluster."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from pydatalake.exceptions import ClusterNotRunningError


@dataclass
class RemoteExecutionResult:
    status: str
    stdout: str
    stderr: str
    error_message: str | None
    exit_code: int


def _build_workspace_client(
    host: str | None,
    token: str | None,
    profile: str | None,
) -> Any:
    """Instantiate a Databricks WorkspaceClient with the given auth params.

    Parameters
    ----------
    host : str | None
        Databricks workspace URL.
    token : str | None
        Databricks access token.
    profile : str | None
        Databricks config profile name.

    Returns
    -------
    WorkspaceClient
        Configured Databricks SDK client.
    """
    try:
        from databricks.sdk import WorkspaceClient
    except ImportError:
        raise ImportError(
            "databricks-sdk is required for remote execution. "
            "Install it with: pip install 'pydatalake[databricks]'"
        ) from None
    kwargs: dict = {}
    if host:
        kwargs["host"] = host
    if token:
        kwargs["token"] = token
    if profile:
        kwargs["profile"] = profile
    return WorkspaceClient(**kwargs)


def _run_on_cluster(
    w: Any,
    code: str,
    cluster_id: str,
    *,
    timeout: int = 600,
    on_cluster_resolved: Callable[[str, str], None] | None = None,
) -> RemoteExecutionResult:
    """Execute Python code on a specific cluster using an existing WorkspaceClient.

    Parameters
    ----------
    w : WorkspaceClient
        Already-constructed Databricks SDK client.
    code : str
        Python source code to execute.
    cluster_id : str
        Databricks cluster ID.
    timeout : int
        Max seconds to wait for execution (default 600).
    on_cluster_resolved : Callable[[str, str], None] | None
        Optional callback invoked after cluster state is confirmed RUNNING.
        Called with ``(cluster_name, state_value)``.

    Returns
    -------
    RemoteExecutionResult
        Result with status, stdout, stderr, and exit_code.

    Raises
    ------
    ClusterNotRunningError
        If the cluster is not in RUNNING state.
    """
    from databricks.sdk.service.compute import (  # noqa: F401
        ClusterDetails,
        Language,
        State,
    )

    cluster: ClusterDetails = w.clusters.get(cluster_id)
    if cluster.state is None or cluster.state.value != State.RUNNING.value:
        state_str = cluster.state.value if cluster.state else "unknown"
        raise ClusterNotRunningError(
            f"Cluster {cluster_id} is in state {state_str}, expected RUNNING"
        )

    if on_cluster_resolved is not None:
        on_cluster_resolved(
            cluster.cluster_name or cluster_id,
            cluster.state.value,
        )

    context_id = None
    context = w.command_execution.create(
        cluster_id=cluster_id,
        language=Language.PYTHON,
    ).result()
    context_id = context.id

    try:
        result = w.command_execution.execute(
            cluster_id=cluster_id,
            context_id=context_id,
            language=Language.PYTHON,
            command=code,
        ).result(timeout=timedelta(seconds=timeout))

        status = result.status.value if result.status else "unknown"
        results: Any = result.results or {}
        result_type = getattr(results, "result_type", None)
        data = getattr(results, "data", None) or ""
        cause = getattr(results, "cause", None) or ""
        summary = getattr(results, "summary", None) or ""

        stdout = ""
        stderr = ""
        error_message = None
        exit_code = 0

        if result_type and result_type.value == "error":
            error_message = cause or summary or "Execution failed"
            stderr = cause or summary
            exit_code = 1
        else:
            stdout = str(data) if data else ""

        return RemoteExecutionResult(
            status=status,
            stdout=stdout,
            stderr=stderr,
            error_message=error_message,
            exit_code=exit_code,
        )
    finally:
        if context_id:
            w.command_execution.destroy(cluster_id=cluster_id, context_id=context_id)


def run_on_databricks(
    code: str,
    cluster_id: str,
    *,
    host: str | None = None,
    token: str | None = None,
    profile: str | None = None,
    timeout: int = 600,
    on_cluster_resolved: Callable[[str, str], None] | None = None,
) -> RemoteExecutionResult:
    """Execute Python code on a running Databricks cluster.

    Authentication priority: explicit host/token > env vars > .databrickscfg profile.

    Parameters
    ----------
    code : str
        Python source code to execute.
    cluster_id : str
        Databricks cluster ID.
    host : str | None
        Databricks workspace URL (optional).
    token : str | None
        Databricks access token (optional).
    profile : str | None
        Databricks config profile name (optional).
    timeout : int
        Max seconds to wait for execution (default 600).
    on_cluster_resolved : Callable[[str, str], None] | None
        Optional callback invoked after cluster state is confirmed RUNNING.
        Called with ``(cluster_name, state_value)`` — use to update a spinner.

    Returns
    -------
    RemoteExecutionResult
        Result with status, stdout, stderr, and exit_code.

    Raises
    ------
    ImportError
        If databricks-sdk is not installed.
    ClusterNotRunningError
        If the cluster is not in RUNNING state.
    """
    w = _build_workspace_client(host=host, token=token, profile=profile)
    return _run_on_cluster(
        w, code, cluster_id, timeout=timeout, on_cluster_resolved=on_cluster_resolved
    )


def run_with_fallback(
    code: str,
    cluster_id: str,
    *,
    host: str | None = None,
    token: str | None = None,
    profile: str | None = None,
    timeout: int = 600,
    on_cluster_resolved: Callable[[str, str], None] | None = None,
    on_fallback: Callable[[str, str, str], None] | None = None,
) -> RemoteExecutionResult:
    """Execute Python code, falling back to a running cluster on failure.

    Attempts ``cluster_id`` first. If it raises ``ClusterNotRunningError``,
    lists all clusters in the workspace, selects the first one in ``RUNNING``
    state, and retries there. Raises ``ClusterNotRunningError`` if no running
    cluster is found.

    Parameters
    ----------
    code : str
        Python source code to execute.
    cluster_id : str
        Primary Databricks cluster ID.
    host : str | None
        Databricks workspace URL (optional).
    token : str | None
        Databricks access token (optional).
    profile : str | None
        Databricks config profile name (optional).
    timeout : int
        Max seconds to wait for execution (default 600).
    on_cluster_resolved : Callable[[str, str], None] | None
        Forwarded to ``_run_on_cluster()``. Called with
        ``(cluster_name, state_value)`` after cluster state is confirmed.
    on_fallback : Callable[[str, str, str], None] | None
        Called with ``(original_cluster_id, fallback_cluster_id, fallback_name)``
        just before retrying on the fallback cluster.

    Returns
    -------
    RemoteExecutionResult
        Result from whichever cluster ran the code.

    Raises
    ------
    ClusterNotRunningError
        If the primary cluster is not running and no running cluster is found.
    """
    w = _build_workspace_client(host=host, token=token, profile=profile)

    try:
        return _run_on_cluster(
            w, code, cluster_id, timeout=timeout, on_cluster_resolved=on_cluster_resolved
        )
    except ClusterNotRunningError:
        pass

    # SDK guaranteed available: _build_workspace_client() raises ImportError if not installed
    from databricks.sdk.service.compute import State  # noqa: PLC0415

    fallback = next(
        (
            c
            for c in w.clusters.list()
            if c.cluster_id != cluster_id
            and c.state is not None
            and c.state.value == State.RUNNING.value
        ),
        None,
    )

    if fallback is None:
        raise ClusterNotRunningError(
            f"Cluster {cluster_id} is not running and no other running clusters found in workspace"
        )

    if on_fallback is not None:
        on_fallback(cluster_id, fallback.cluster_id, fallback.cluster_name or fallback.cluster_id)

    return _run_on_cluster(
        w, code, fallback.cluster_id, timeout=timeout, on_cluster_resolved=on_cluster_resolved
    )
