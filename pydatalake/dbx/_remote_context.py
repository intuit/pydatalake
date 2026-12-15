"""Shared Databricks Commands-API context plumbing.

Both :class:`pydatalake.dbx._sql.DatabricksSQLExecutor` and
:class:`pydatalake.remote_session.RemoteSession` talk to a Databricks
cluster through the Command Execution API (``/api/1.2/contexts/*`` and
``/api/1.2/commands/*``): authenticate a ``WorkspaceClient``, resolve a
running cluster, create an execution context, and dispatch Python code
into it with context-expiry recovery.

This base class owns that shared lifecycle. Subclasses provide their own
``__init__`` (setting ``_cluster_id``, ``_profile``, ``_host``,
``_client``, ``_context_id``, ``_cluster_resolved``) and add their own
higher-level API on top (SQL execution, marshalling, etc.).
"""

from __future__ import annotations

import base64
import contextlib
import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from pydatalake.dbx._auth import raise_if_auth_error
from pydatalake.exceptions import ClusterNotRunningError, RemoteExecutionError

if TYPE_CHECKING:
    from databricks.sdk import WorkspaceClient

_logger = logging.getLogger(__name__)

_RESIZE_WAIT_STATES = {"RESIZING", "STARTING", "PENDING", "RESTARTING"}
_RESIZE_POLL_INTERVAL_S = 15
_RESIZE_MAX_WAIT_S = 600

# A (code, language) command that sets up per-context state, e.g. a session.
_SetupCommand = tuple[str, Literal["python", "scala"]]

# Driver-file transport. The Commands API caps a command's stdout (~50k chars),
# so large payloads can't ride a single base64 print — they are written to a
# file on the driver and downloaded in chunks small enough that each chunk's
# base64 stays under the cap. Every driver path is anchored to ``/tmp/pydatalake_``
# and a closed extension set so a remote ``os.remove`` can never escape it.
_CHUNK_SIZE = 18_000  # bytes per chunk on driver → ~24KB base64
_SAFE_DRIVER_PATH_RE = re.compile(r"^/tmp/pydatalake_[0-9A-Za-z_]+\.(parquet|pkl|png)$")
# The Databricks Commands API injects this when a command's stdout exceeds its
# size cap, dropping the overflow — which corrupts any payload that rides stdout.
_OUTPUT_TRUNCATED_MARKER = "max output size exceeded"


class _RemoteContext:
    """Connection, cluster resolution, and command dispatch over the Commands API.

    Subclasses must set the following attributes in their own ``__init__``:
    ``_cluster_id``, ``_profile``, ``_host``, ``_client``, ``_context_id``,
    ``_cluster_resolved``, ``_session_id``, ``_cluster_explicit``,
    ``_context_lock`` (a ``threading.RLock``).
    """

    _cluster_id: str | None
    _profile: str | None
    _host: str | None
    _client: WorkspaceClient | None
    _context_id: str | None
    _cluster_resolved: bool
    _session_id: str
    # True when the user named the cluster directly (vs. an env/config default);
    # suppresses auto-redirect to a different RUNNING cluster.
    _cluster_explicit: bool
    # Serialises context creation and per-context setup across threads
    # (``sql_async`` runs queries on worker threads). Reentrant: setup runs
    # commands, which re-enter ``_ensure_context``. Held while a cluster starts,
    # so ``close()`` from another thread waits for that.
    _context_lock: threading.RLock
    # Setup commands replayed in every new context (after expiry or close()),
    # and the ones that have succeeded in the current context.
    _context_setup: tuple[_SetupCommand, ...] = ()
    _context_setup_done: tuple[_SetupCommand, ...] = ()

    def _get_client(self):
        """Return a lazy-initialized WorkspaceClient."""
        if self._client is None:
            from databricks.sdk import WorkspaceClient

            try:
                if self._profile:
                    # When a profile is named, env-var auth must not silently
                    # override it — strip the relevant vars first.
                    for var in (
                        "DATABRICKS_HOST",
                        "DATABRICKS_AUTH_TYPE",
                        "DATABRICKS_TOKEN",
                        "DATABRICKS_CLUSTER_ID",
                    ):
                        os.environ.pop(var, None)
                    self._client = WorkspaceClient(profile=self._profile)
                elif self._host:
                    self._client = WorkspaceClient(host=self._host)
                else:
                    self._client = WorkspaceClient()
            except Exception as exc:
                raise_if_auth_error(exc)
                raise
        return self._client

    def _resolve_cluster(self) -> None:
        """Swap to a running cluster if the configured one is not available."""
        if self._cluster_resolved:
            return
        self._cluster_resolved = True

        try:
            from pydatalake.dbx._cluster import resolve_cluster

            resolved = resolve_cluster(
                self._cluster_id,
                host=self._host,
                profile=self._profile,
                explicit=self._cluster_explicit,
            )
        except Exception:
            _logger.debug("Cluster resolution failed, using original cluster_id", exc_info=True)
            return

        from rich.console import Console

        _stderr = Console(stderr=True)

        if resolved.was_redirected:
            self._cluster_id = resolved.cluster_id
            _logger.info(
                "Cluster %r is %s — switched to %r (RUNNING)",
                resolved.original_name,
                resolved.original_state,
                resolved.name,
            )
            _stderr.print(
                f'[bold]⚡ Cluster "{resolved.original_name}" is '
                f"{resolved.original_state} — automatically switched to "
                f'"{resolved.name}" (RUNNING) to save you the wait.[/bold]'
            )
        elif resolved.original_state not in ("RUNNING", "UNKNOWN"):
            if self._cluster_explicit:
                # Redirect was intentionally suppressed — don't claim there are
                # no running clusters (there may well be); we're honoring the
                # cluster the user named.
                _logger.info(
                    "Using explicitly selected cluster %r (%s)",
                    resolved.original_name,
                    resolved.original_state,
                )
                _stderr.print(
                    f'[bold]⏳ Using your specified cluster "{resolved.original_name}" '
                    f"({resolved.original_state}). It may take a few minutes to "
                    f"start.[/bold]"
                )
            else:
                _logger.info(
                    "No running clusters found — using %r (%s)",
                    resolved.original_name,
                    resolved.original_state,
                )
                _stderr.print(
                    f"[bold]⏳ No running clusters found — using configured "
                    f'cluster "{resolved.original_name}" ({resolved.original_state}). '
                    f"It may take a few minutes to start.[/bold]"
                )

    def _ensure_context(self, on_state: Callable[[str], None] | None = None) -> None:
        """Create or reuse an execution context on the cluster.

        A new context replays the registered context setup. Holds
        ``_context_lock``, so concurrent callers share one context.

        Parameters
        ----------
        on_state : callable, optional
            Invoked with each polled cluster state (e.g. ``"STARTING"``,
            ``"RUNNING"``) and with ``"CREATING_CONTEXT"`` just before the
            execution context is created. Lets :meth:`connect` surface a live
            status line; lazy callers pass nothing and see no UI change.
        """
        with self._context_lock:
            self._resolve_cluster()

            if self._context_id is not None:
                return

            from databricks.sdk.service.compute import Language, State

            def notify(state: str) -> None:
                # Status reporting must never abort the connection it is narrating.
                if on_state is None:
                    return
                try:
                    on_state(state)
                except Exception:
                    _logger.debug("on_state callback raised, ignoring", exc_info=True)

            w = self._get_client()
            deadline = time.monotonic() + _RESIZE_MAX_WAIT_S
            while True:
                cluster = w.clusters.get(self._cluster_id)
                notify(cluster.state.value)
                if cluster.state == State.RUNNING:
                    break
                if cluster.state.value in _RESIZE_WAIT_STATES and time.monotonic() < deadline:
                    _logger.warning(
                        "Cluster %s is %s, retrying in %ds...",
                        self._cluster_id,
                        cluster.state.value,
                        _RESIZE_POLL_INTERVAL_S,
                    )
                    time.sleep(_RESIZE_POLL_INTERVAL_S)
                else:
                    raise ClusterNotRunningError(
                        f"Cluster {self._cluster_id} is in state {cluster.state.value}, "
                        f"expected RUNNING"
                    )

            notify("CREATING_CONTEXT")
            ctx = w.command_execution.create(
                cluster_id=self._cluster_id, language=Language.PYTHON
            ).result()
            self._context_id = ctx.id
            _logger.info("Created execution context %s on cluster %s", ctx.id, self._cluster_id)
            self._replay_context_setup()

    def _replay_context_setup(self) -> None:
        """Re-run every registered setup command in a newly created context.

        A failed command is logged, not raised, so commands that don't need
        its state still run. It stays out of ``_context_setup_done``, so a
        caller that needs it runs it again and surfaces the real error.
        """
        self._context_setup_done = ()
        for command in self._context_setup:
            code, language = command
            try:
                self._execute(code, language=language, show_status=False)
            except Exception:
                _logger.warning(
                    "Context setup failed in context %s", self._context_id, exc_info=True
                )
            else:
                self._context_setup_done = (*self._context_setup_done, command)

    def connect(self) -> None:
        """Establish the execution context, or kick off a cold start and return.

        Resolves the cluster (which may auto-redirect to a RUNNING alternative),
        then inspects the target cluster's state once:

        - ``RUNNING`` → create the execution context now, surfacing a live
          status line on stderr while it builds.
        - a transient warming state (``STARTING``/``PENDING``/``RESIZING``/
          ``RESTARTING``) → report it and return; re-run once it is RUNNING.
        - anything else (``TERMINATED``/``ERROR``/…) → fire a non-blocking start
          request and return so the user re-runs once the cluster is up.

        Unlike the lazy first-command path (:meth:`_execute` →
        :meth:`_ensure_context`), ``connect()`` never blocks for a full cold
        start. Idempotent: a no-op once the context exists.
        """
        if self._context_id is not None:
            return

        self._resolve_cluster()  # may switch _cluster_id to a RUNNING alternative
        console = self._stderr_console()

        w = self._get_client()
        try:
            state = w.clusters.get(self._cluster_id).state.value
        except Exception as exc:
            raise_if_auth_error(exc)
            raise

        if state == "RUNNING":
            from rich.status import Status

            status_line = Status("Connecting to cluster…", console=console)

            def on_state(s: str) -> None:
                if s == "CREATING_CONTEXT":
                    status_line.update("⚙️  Creating execution context…")
                elif s == "RUNNING":
                    status_line.update(f"⚡ Cluster {self._cluster_id} is RUNNING…")
                else:
                    status_line.update(f"⏳ Cluster {self._cluster_id} is {s} — waiting…")

            with status_line:
                self._ensure_context(on_state=on_state)
            return

        if state in _RESIZE_WAIT_STATES:
            console.print(
                f"[bold]⏳ Cluster {self._cluster_id} is {state} — re-run "
                f"[cyan]%pdl_connect[/cyan] in a few minutes once it's RUNNING.[/bold]"
            )
            return

        # TERMINATED / TERMINATING / ERROR / UNKNOWN — kick off a start and return.
        # Safe vs. _resolve_cluster's own start: it only background-starts when it
        # redirects to a RUNNING alternative, in which case the state read above is
        # RUNNING and we never reach here. clusters.start is idempotent regardless.
        from pydatalake.dbx._cluster import _start_cluster_background

        _start_cluster_background(self._cluster_id, host=self._host, profile=self._profile)
        console.print(
            f"[bold]⚡ Cluster {self._cluster_id} is {state} — starting it now. "
            f"Re-run [cyan]%pdl_connect[/cyan] in a few minutes once it's RUNNING.[/bold]"
        )

    def _execute(
        self,
        code: str,
        timeout: int = 600,
        *,
        show_status: bool = True,
        language: Literal["python", "scala"] = "python",
    ) -> str:
        """Execute code on the cluster and return stdout.

        Surfaces a live status line while the command is ``Queued`` (cluster
        scaling up / contended) or ``Running`` (slow query), and recovers from
        an expired context. On timeout, raises an actionable
        :class:`RemoteExecutionError` rather than the SDK's cryptic
        ``TimeoutError``.

        Parameters
        ----------
        show_status : bool
            Render the live status spinner. Internal chunked transfers
            (download/upload/cleanup) pass ``False`` — they fire many tiny
            commands already covered by the outer download progress bar, so a
            per-command spinner would just spawn churn.
        language : {"python", "scala"}
            REPL the command runs in. One execution context accepts both, and
            they share its Spark session.
        """
        from databricks.sdk.service.compute import Language

        sdk_language = getattr(Language, language.upper())

        with self._context_lock:
            self._ensure_context()
            context_id = self._context_id
        w = self._get_client()
        last_status: dict = {"value": None}  # mutated by the status callback

        def _run():
            waiter = w.command_execution.execute(
                cluster_id=self._cluster_id,
                context_id=context_id,
                language=sdk_language,
                command=code,
            )
            with self._command_status_reporter(last_status, show=show_status) as on_poll:
                return waiter.result(timeout=timedelta(seconds=timeout), callback=on_poll)

        try:
            result = _run()
        except TimeoutError as exc:
            _logger.debug("SDK command wait timed out: %s", exc)
            status = getattr(last_status["value"], "value", None) or "running"
            raise RemoteExecutionError(
                f"Command did not finish within {timeout}s (last status: {status}). "
                f"The cluster may be scaling up or busy. Raise the timeout "
                f"(e.g. timeout={timeout * 2}), pre-warm the cluster, "
                f"or use a less contended cluster."
            ) from None
        except Exception as exc:
            if type(exc).__name__ == "ContextNotFound" or "ContextNotFound" in str(exc):
                _logger.warning("Context expired, recreating...")
                with self._context_lock:
                    # Another thread may already have replaced the expired context.
                    if self._context_id == context_id:
                        self._context_id = None
                    self._ensure_context()
                    context_id = self._context_id
                result = _run()
            else:
                raise

        results = result.results
        if (
            results
            and getattr(results, "result_type", None)
            and results.result_type.value == "error"
        ):
            cause = getattr(results, "cause", "") or getattr(results, "summary", "") or ""
            raise RemoteExecutionError(f"Execution error on cluster: {cause}")

        return getattr(results, "data", "") or ""

    def close(self) -> None:
        """Destroy the remote execution context. Safe to call multiple times."""
        with self._context_lock:
            if (
                self._client is not None
                and self._context_id is not None
                and self._cluster_id is not None
            ):
                try:
                    self._client.command_execution.destroy(
                        cluster_id=self._cluster_id, context_id=self._context_id
                    )
                except Exception:
                    _logger.debug("Failed to destroy context %s", self._context_id, exc_info=True)
                self._context_id = None

    # ------------------------------------------------------------------
    # Driver-file transport (shared by SQL execution and value marshalling)
    # ------------------------------------------------------------------

    def _new_driver_path(self, kind: str, ext: str) -> str:
        """Return a unique, session-scoped driver path under ``/tmp/pydatalake_``."""
        return f"/tmp/pydatalake_{kind}_{self._session_id}_{uuid4().hex[:8]}.{ext}"

    def _download_driver_file(self, driver_path: str) -> str:
        """Download a file from the driver node via base64-encoded chunks.

        Each chunk is a separate command whose base64 stays under the Commands
        API stdout cap, so the transfer works for arbitrarily large files.
        Returns the path to a local temp file (caller is responsible for
        deleting it).
        """
        if not _SAFE_DRIVER_PATH_RE.match(driver_path):
            raise RemoteExecutionError(f"Unexpected driver path: {driver_path!r}")
        size_code = (
            f"import os, math\n"
            f'_size = os.path.getsize("{driver_path}")\n'
            f"_chunks = math.ceil(_size / {_CHUNK_SIZE})\n"
            f'print(f"SIZE:{{_size}} CHUNKS:{{_chunks}}")'
        )
        size_out = self._execute(size_code, show_status=False)
        size_match = re.search(r"SIZE:(\d+) CHUNKS:(\d+)", size_out)
        if not size_match:
            raise RuntimeError(f"Failed to get file size: {size_out}")

        file_size = int(size_match.group(1))
        num_chunks = int(size_match.group(2))
        _logger.info("Downloading %d bytes in %d chunks", file_size, num_chunks)

        suffix = os.path.splitext(driver_path)[1] or ".tmp"
        fd, local_path = tempfile.mkstemp(suffix=suffix, prefix="pydatalake_")
        try:
            with os.fdopen(fd, "wb") as f, self._download_progress(num_chunks, file_size) as bar:
                for i in range(num_chunks):
                    offset = i * _CHUNK_SIZE
                    chunk_code = (
                        f"import base64\n"
                        f'with open("{driver_path}", "rb") as _f:\n'
                        f"    _f.seek({offset})\n"
                        f"    _chunk = _f.read({_CHUNK_SIZE})\n"
                        f"print(base64.b64encode(_chunk).decode())"
                    )
                    decoded = base64.b64decode(self._execute(chunk_code, show_status=False).strip())
                    f.write(decoded)
                    bar(len(decoded))
        except Exception:
            if os.path.exists(local_path):
                os.remove(local_path)
            raise

        return local_path

    @staticmethod
    def _stderr_console():
        """Build the stderr ``rich`` Console used for transient progress UI.

        ``force_jupyter=False`` keeps rich on its plain ANSI renderer in
        notebooks too — the widget-based Jupyter renderer warns when ipywidgets
        is absent, and ANSI renders fine in a notebook output cell.
        """
        from rich.console import Console

        return Console(stderr=True, force_jupyter=False)

    @contextlib.contextmanager
    def _command_status_reporter(
        self, last_status: dict, *, show: bool = True
    ) -> Iterator[Callable[[object], None]]:
        """Yield an ``on_poll(resp)`` callback that surfaces a live command status.

        Always records ``last_status["value"]`` from each poll (used to build the
        timeout message). When ``show`` is true it also updates a transient
        ``rich`` status line on stderr, distinguishing ``Queued`` (cluster
        scaling up / contended) from ``Running`` (slow query) — a
        spinner-with-message rather than a progress bar, since the wait has no
        known total. Renders nothing useful off-TTY and clears on exit,
        mirroring :meth:`_download_progress`.

        ``show=False`` skips the spinner entirely (no Console, no refresh
        thread) for internal chunked transfers that fire many tiny commands.
        """
        start = time.monotonic()

        def make_on_poll(status_line) -> Callable[[object], None]:
            def on_poll(resp: object) -> None:
                last_status["value"] = getattr(resp, "status", None)
                if status_line is None:
                    return
                state = getattr(last_status["value"], "value", "") or ""
                elapsed = int(time.monotonic() - start)
                if state == "Queued":
                    status_line.update(
                        f"⏳ Queued on cluster — waiting for executors… ({elapsed}s)"
                    )
                else:  # Running (or any other non-terminal state)
                    status_line.update(f"⚙️  Running on cluster… ({elapsed}s)")

            return on_poll

        if not show:
            yield make_on_poll(None)
            return

        from rich.status import Status

        status_line = Status("Submitting to cluster…", console=self._stderr_console())
        with status_line:
            yield make_on_poll(status_line)

    @contextlib.contextmanager
    def _download_progress(
        self, num_chunks: int, total_bytes: int
    ) -> Iterator[Callable[[int], None]]:
        """Yield a ``advance(n_bytes)`` callback that drives a download progress bar.

        Shows a ``rich`` progress bar (size + ETA) only for multi-chunk downloads;
        for a single chunk it yields a no-op so tiny pulls don't flash a bar. The
        bar is ``transient`` so it clears on completion, and renders to stderr (a
        no-op animation off-TTY; renders inline in Jupyter).
        """
        if num_chunks <= 1:
            yield lambda _n: None
            return

        from rich.progress import (
            BarColumn,
            DownloadColumn,
            Progress,
            TextColumn,
            TimeRemainingColumn,
        )

        with Progress(
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TimeRemainingColumn(),
            console=self._stderr_console(),
            transient=True,
        ) as progress:
            task = progress.add_task("Downloading from cluster", total=total_bytes)
            yield lambda n: progress.advance(task, n)

    def _cleanup_driver_file(self, driver_path: str) -> None:
        """Remove a temp file from the driver (best-effort)."""
        if not _SAFE_DRIVER_PATH_RE.match(driver_path):
            return
        try:
            self._execute(f'import os; os.remove("{driver_path}")', show_status=False)
        except Exception:
            _logger.debug("Failed to remove driver file %s", driver_path, exc_info=True)

    def __enter__(self):
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
