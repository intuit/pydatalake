"""IPython magics for querying the lakehouse and running code remotely.

Load with ``%load_ext pydatalake`` (``%load_ext pydatalake.magics`` is
equivalent). Two families are provided:

``%%pdl_sql`` / ``%pdl_sql`` -- run a SQL query through
:class:`pydatalake.DataFetcher` and render the result inline. Runs locally; no
``%pdl_connect`` needed::

    %%pdl_sql df --backend athena --limit 100
    SELECT id, name FROM analytics.users

A leading bare identifier (``df`` above) binds the result frame locally.

``%pdl_connect`` / ``%%pdl_remote`` / ``%%pdl_local`` -- a thin front-end over
:class:`pydatalake.remote_session.RemoteSession` for running arbitrary Python on
a Databricks cluster::

    %pdl_connect cluster_id=0101-abc-xyz
    %%pdl_remote -i df_local -o result
    result = df_local.describe()
    result

``-i`` ships named local variables to the cluster (``session.set``); ``-o``
pulls named remote variables back (``session.get``); ``-t`` overrides the
default per-command wait (600s) for long-running cells. The cell's final bare
expression is auto-displayed by shipping its ``_repr_html_()`` / ``repr()``
back as text -- the object itself is never auto-pulled, keeping large
cluster-bound data on the cluster unless explicitly requested with ``-o``.

Run SQL on the cluster with the result kept remote (a Spark DataFrame), so big
results stay put and you pull only what you need::

    %%pdl_remote_sql big --preview 5
    SELECT * FROM analytics.huge

``big`` is bound on the cluster and chainable in later ``%%pdl_remote`` cells;
``-o df`` additionally localizes the full result as a pandas DataFrame.

Notes
-----
This is an advanced, interactive-only feature.
"""

from __future__ import annotations

import os
import shlex
from typing import get_args

import pandas as pd
from IPython.core.error import UsageError
from IPython.core.magic import (
    Magics,
    cell_magic,
    line_cell_magic,
    line_magic,
    magics_class,
)
from IPython.core.magic_arguments import argument, magic_arguments, parse_argstring
from IPython.display import HTML, Image, display

from pydatalake import DataFetcher, _site, show, to_pandas
from pydatalake._internal.display_protocol import extract_display as _extract_display
from pydatalake._internal.display_protocol import make_epilogue
from pydatalake.backends.base import BackendStr, SqlDialect
from pydatalake.exceptions import (
    AuthenticationError,
    MutationNotAllowedError,
    RemoteExecutionError,
    SensitiveDataAccessError,
)
from pydatalake.remote_session import (
    MarshallingError,
    RemoteSession,
    rebind_trailing_expr,
)
from pydatalake.sql._pii import assert_pii_allowed
from pydatalake.sql._validate import validate_read_only

_VALID_CONNECT_KEYS = ("cluster_id", "cluster_name", "profile", "host")
_DEFAULT_REMOTE_SQL_VAR = "_pdl_sql_result"

# Temp remote names the SQL magic binds. The preview (and the full result, when
# ``-o`` is given) is pulled back via ``RemoteSession.get``, which transfers the
# data through a driver file in chunks — so neither is bounded by stdout size.
_PREVIEW_VAR = "_pdl_preview"
_PULL_VAR = "_pdl_pulled"

# Derived from the Literal type aliases so the magic's choices never drift.
_BACKEND_CHOICES = get_args(BackendStr)
_DIALECT_CHOICES = get_args(SqlDialect)
# %%pdl_sql is the *local* SQL magic; sparkremote is a remote backend served by
# %%pdl_remote_sql, so it is excluded here. A welcome consequence: every remaining
# backend is eager, so to_pandas() is cheap and the row count is always available.
_SQL_BACKEND_CHOICES = tuple(b for b in _BACKEND_CHOICES if b != "sparkremote")

# Remote epilogue: bind already done (last expr -> _pdl_last). Ship HTML when
# available, else repr -- the notebook can render either.
_EPILOGUE = make_epilogue(html=True)


def _split_names(raw: str | None) -> list[str]:
    """Split a comma-separated ``-i``/``-o`` argument into clean identifiers."""
    if not raw:
        return []
    return [name.strip() for name in raw.split(",") if name.strip()]


def _parse_connect_args(line: str) -> dict[str, str]:
    """Parse ``%pdl_connect`` ``key=value`` tokens into kwargs for RemoteSession.

    Tokens are split with ``shlex`` so quoted values may contain spaces, e.g.
    ``cluster_name="My Cluster"``.
    """
    kwargs: dict[str, str] = {}
    for token in shlex.split(line):
        if "=" not in token:
            raise UsageError(f"Expected key=value, got {token!r}")
        key, value = token.split("=", 1)
        key = key.strip()
        if key not in _VALID_CONNECT_KEYS:
            raise UsageError(
                f"Unknown option {key!r}; valid keys: {', '.join(_VALID_CONNECT_KEYS)}"
            )
        kwargs[key] = value.strip()
    return kwargs


def _split_cell_for_display(cell: str) -> tuple[str, bool]:
    """Rewrite a cell so its final bare expression is auto-displayed.

    If the last statement is an expression, rebind it to ``_pdl_last`` and
    append the display epilogue. Otherwise return the cell unchanged.

    Returns ``(code_to_run, has_display)``.
    """
    rewritten, has_expr = rebind_trailing_expr(cell, "_pdl_last")
    if not has_expr:
        return cell, False
    return rewritten + "\n" + _EPILOGUE, True


def _render_display(disp: tuple[str, str] | None, session: RemoteSession) -> None:
    """Render a decoded display payload in the local notebook.

    For the ``png`` kind, ``body`` is a driver-file path: the PNG bytes are
    pulled back via the session's chunked transfer (a real PNG exceeds the
    Commands API stdout cap), rendered, then both the driver-side file and the
    local temp file are removed.
    """
    if disp is None:
        return
    kind, body = disp
    if kind == "html":
        display(HTML(body))
    elif kind == "png":
        # A second binary kind (svg, jpeg) would slot in here: download once,
        # then dispatch the IPython renderer by kind. The driver-side file is
        # removed even if the download itself fails, mirroring how every other
        # _download_driver_file caller pairs the download with cleanup.
        try:
            local_path = session._download_driver_file(body)
            try:
                with open(local_path, "rb") as f:
                    display(Image(data=f.read()))
            finally:
                if os.path.exists(local_path):
                    os.remove(local_path)
        finally:
            session._cleanup_driver_file(body)
    else:
        print(body)


def _validate_remote_var(name: str) -> None:
    """Raise a notebook-friendly error if ``name`` is not a valid identifier."""
    if not name.isidentifier():
        raise UsageError(f"Remote variable name {name!r} is not a valid Python identifier.")


def _build_remote_sql_code(remote_var: str, preview_n: int, *, pull: bool) -> str:
    """Build the remote code that binds the result and a small pandas preview.

    The query is shipped separately and injection-safely via
    ``RemoteSession.set("_pdl_query", sql)``; this body only references that
    name. The full Spark result is bound to ``remote_var`` and stays on the
    cluster.

    When ``pull`` is true the full frame is materialized into ``_pdl_pulled`` for
    an ``-o`` pull (the magic slices the preview from it locally). Otherwise only
    a ``preview_n``-row preview is materialized into ``_pdl_preview`` and the full
    frame is never pulled. Both are pulled back via ``RemoteSession.get`` (chunked
    file transfer, so width is not a problem).
    """
    bind = f"{remote_var} = spark.sql(_pdl_query)\n"
    if pull:
        return f"{bind}{_PULL_VAR} = {remote_var}.toPandas()\n"
    return f"{bind}{_PREVIEW_VAR} = {remote_var}.limit({preview_n}).toPandas()\n"


@magics_class
class PydatalakeMagics(Magics):
    """Cell magics that dispatch code to a Databricks cluster via RemoteSession."""

    def __init__(self, shell=None):
        super().__init__(shell)
        self._session: RemoteSession | None = None
        # Cache DataFetcher instances by (backend, dialect) so repeated %%pdl_sql
        # cells don't re-read config or re-trigger auto-auth each time.
        self._fetchers: dict[tuple[str | None, str | None], DataFetcher] = {}

    @line_magic
    def pdl_connect(self, line: str) -> None:
        """Bind a RemoteSession.

        ``%pdl_connect [cluster_id=..] [cluster_name=..] [profile=..] [host=..]``.
        With no arguments, connects to the cluster from your config
        (``DATABRICKS_CLUSTER_ID`` env var, then ``cluster_id`` in
        ``~/.pydatalake.toml``); any argument passed overrides it. Use
        ``cluster_name`` (quote it if it has spaces) to connect by name instead
        of ID.
        """
        kwargs = _parse_connect_args(line)
        # Unbind first, so a failed (re)connect never leaves a stale/closed
        # session bound for the next %%pdl_remote to silently reuse.
        prior, self._session = self._session, None
        if prior is not None:
            try:
                prior.close()
            except Exception:  # noqa: BLE001, S110 - replacing a dead session
                pass
        session = RemoteSession(**kwargs)
        try:
            session.connect()
        except Exception as exc:
            try:
                session.close()  # tear down any half-built client/context
            except Exception:  # noqa: BLE001, S110 - already handling the real error
                pass
            if isinstance(exc, AuthenticationError):
                raise UsageError(f"Authentication failed: {exc}") from None
            raise UsageError(f"Failed to connect: {exc}") from None
        self._session = session
        if session._context_id is not None:
            print(
                f"pydatalake: connected to cluster {session._cluster_id} "
                f"(execution context ready)"
            )
        else:
            # connect() kicked off a cold start (or the cluster is still
            # warming) and returned without a context; it already printed the
            # actionable status, so just record the binding.
            print(f"pydatalake: session bound to cluster {session._cluster_id}")

    @magic_arguments()
    @argument("-i", "--input", default=None, help="Comma-separated local vars to ship to cluster.")
    @argument("-o", "--output", default=None, help="Comma-separated remote vars to pull back.")
    @argument(
        "-t",
        "--timeout",
        type=int,
        default=None,
        help="Seconds to wait for the cluster command before raising (default: 600).",
    )
    @cell_magic
    def pdl_remote(self, line: str, cell: str) -> None:
        """Run a cell on the cluster, with optional ``-i`` inputs and ``-o`` outputs."""
        session = self._require_session()
        args = parse_argstring(self.pdl_remote, line)

        for name in _split_names(args.input):
            if name not in self.shell.user_ns:
                raise UsageError(f"-i variable not found in local namespace: {name!r}")
            session.set(name, self.shell.user_ns[name])

        code, _ = _split_cell_for_display(cell)
        run_kwargs = {} if args.timeout is None else {"timeout": args.timeout}
        try:
            stdout = session.run(code, **run_kwargs)
        except RemoteExecutionError as exc:
            raise UsageError(f"Remote Traceback (cluster):\n{exc}") from None

        for name in _split_names(args.output):
            self.shell.user_ns[name] = session.get(name)

        clean, disp = _extract_display(stdout)
        if clean.strip():
            print(clean)
        _render_display(disp, session)

    @magic_arguments()
    @argument(
        "var",
        nargs="?",
        default=None,
        help=(
            "Remote Spark DataFrame variable to bind the result to "
            f"(default: {_DEFAULT_REMOTE_SQL_VAR}). Persists on the cluster for chaining."
        ),
    )
    @argument(
        "-o",
        "--output",
        default=None,
        help="Local var to receive the FULL result via toPandas() (a pandas DataFrame).",
    )
    @argument(
        "--preview",
        type=int,
        default=10,
        help="Rows shown in the local preview (default: 10). The full frame stays remote.",
    )
    @argument(
        "-t",
        "--timeout",
        type=int,
        default=None,
        help="Seconds to wait for the cluster command before raising (default: 600).",
    )
    @cell_magic
    def pdl_remote_sql(self, line: str, cell: str) -> None:
        """Run SQL on the cluster, keeping the result remote as a Spark DataFrame.

        The query runs via ``spark.sql`` on the connected cluster (run
        ``%pdl_connect`` first). The result is bound to a remote variable and
        only a bounded preview is rendered locally; the full frame stays on the
        cluster unless pulled with ``-o`` (which localizes it via ``.toPandas()``
        as a pandas DataFrame). Read-only queries only.
        """
        session = self._require_session()
        args = parse_argstring(self.pdl_remote_sql, line)

        sql = cell.strip()
        if not sql:
            raise UsageError("No SQL query provided.")
        try:
            validate_read_only(sql)
            assert_pii_allowed(sql)
        except (MutationNotAllowedError, SensitiveDataAccessError) as exc:
            raise UsageError(str(exc)) from None
        _site.validate_query(sql, "spark")

        remote_var = args.var or _DEFAULT_REMOTE_SQL_VAR
        _validate_remote_var(remote_var)
        run_kwargs = {} if args.timeout is None else {"timeout": args.timeout}

        try:
            session.set("_pdl_query", sql)
            code = _build_remote_sql_code(remote_var, args.preview, pull=bool(args.output))
            session.run(code, **run_kwargs)
            # Pull results back via get(), which transfers through a driver file
            # in chunks — no stdout-size limit. With -o we pull the full frame
            # once and slice the preview from it locally (one download, not two).
            if args.output:
                full = session.get(_PULL_VAR, **run_kwargs)
                self.shell.user_ns[args.output] = full
                preview = full.head(args.preview)
            else:
                preview = session.get(_PREVIEW_VAR, **run_kwargs)
        except MarshallingError as exc:
            raise UsageError(
                f"{exc}\nThe result is bound remotely as {remote_var!r} — query it "
                f"with %%pdl_remote, or lower --preview."
            ) from None
        except RemoteExecutionError as exc:
            raise UsageError(f"Remote Traceback (cluster):\n{exc}") from None

        show(preview, num_rows=args.preview)

    @cell_magic
    def pdl_local(self, line: str, cell: str) -> None:
        """Run a cell in the local shell."""
        self.shell.run_cell(cell)

    @magic_arguments()
    @argument(
        "var",
        nargs="?",
        default=None,
        help="Local variable to assign the result frame to (cell form only).",
    )
    @argument("--backend", choices=_SQL_BACKEND_CHOICES, default=None, help="Backend to query.")
    @argument("--dialect", choices=_DIALECT_CHOICES, default=None, help="SQL dialect of the query.")
    @argument("--limit", type=int, default=None, help="Row limit (applied locally; default 10000).")
    @argument(
        "--no-show",
        action="store_true",
        help="Suppress inline rendering (useful when only assigning to a variable).",
    )
    @line_cell_magic
    def pdl_sql(self, line: str, cell: str | None = None) -> None:
        """Run a SQL query via :class:`~pydatalake.DataFetcher` and render it inline.

        Drives ``DataFetcher`` locally -- it does **not** use ``RemoteSession`` and
        needs no ``%pdl_connect``. Read-only by default.

        Cell form (``%%pdl_sql [var] [flags]``) renders the result and, when a
        leading ``var`` identifier is given, also binds the result frame to it::

            %%pdl_sql df --backend athena --limit 100
            SELECT id, name FROM analytics.users

        Line form (``%pdl_sql SELECT ...``) runs the whole line as SQL with all
        defaults and never assigns.
        """
        if cell is None:
            return self._run_sql(
                line, var=None, backend=None, dialect=None, limit=None, show_result=True
            )

        args = parse_argstring(self.pdl_sql, line)
        var = args.var
        if var is not None and not var.isidentifier():
            raise UsageError(
                f"First token {var!r} is not a valid variable name. To assign the "
                f"result, start the cell with a bare identifier, e.g. '%%pdl_sql df'."
            )
        return self._run_sql(
            cell,
            var=var,
            backend=args.backend,
            dialect=args.dialect,
            limit=args.limit,
            show_result=not args.no_show,
        )

    def _run_sql(
        self,
        query: str,
        *,
        var: str | None,
        backend: str | None,
        dialect: str | None,
        limit: int | None,
        show_result: bool,
    ) -> None:
        """Execute *query*, optionally assign it to *var*, and render it."""
        fetcher = self._get_fetcher(backend, dialect)
        sql_kwargs = {} if limit is None else {"limit": limit}
        try:
            df = fetcher.sql(query, **sql_kwargs)
        except AuthenticationError as exc:
            raise UsageError(f"Authentication failed: {exc}") from None
        except MutationNotAllowedError as exc:
            raise UsageError(str(exc)) from None
        except Exception as exc:
            raise UsageError(f"Query failed: {exc}") from None

        # Hand back a pandas DataFrame -- the type notebook users expect. The
        # eager backends (sparkremote is excluded above) make this conversion cheap.
        pdf = to_pandas(df)
        if var is not None:
            self.shell.user_ns[var] = pdf
        if show_result:
            show(pdf)
        print(self._caption(pdf, fetcher))

    def _get_fetcher(self, backend: str | None, dialect: str | None) -> DataFetcher:
        """Return a cached DataFetcher for ``(backend, dialect)``, constructing if needed."""
        key = (backend, dialect)
        fetcher = self._fetchers.get(key)
        if fetcher is None:
            kwargs: dict[str, str] = {}
            if backend is not None:
                kwargs["backend"] = backend
            if dialect is not None:
                kwargs["sql_dialect"] = dialect
            try:
                fetcher = DataFetcher(**kwargs)
            except AuthenticationError as exc:
                raise UsageError(f"Authentication failed: {exc}") from None
            self._fetchers[key] = fetcher
        return fetcher

    @staticmethod
    def _caption(pdf: pd.DataFrame, fetcher: DataFetcher) -> str:
        """Build a one-line summary of the query result for display under the table."""
        parts = [f"{len(pdf):,} rows"]
        if fetcher.last_backend_name:
            parts.append(f"backend={fetcher.last_backend_name}")
        if fetcher.last_cache_hit:
            parts.append("cache hit")
        return f"pydatalake: {' · '.join(parts)}"

    def _require_session(self) -> RemoteSession:
        if self._session is None:
            raise UsageError("No active session. Run %pdl_connect first.")
        return self._session


def load_ipython_extension(ipython) -> None:
    """Register the magics for ``%load_ext pydatalake[.magics]``."""
    ipython.register_magics(PydatalakeMagics)
