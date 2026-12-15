"""Long-lived REPL session on a Databricks cluster.

Wraps the Databricks Commands API (``/api/1.2/contexts/*`` and
``/api/1.2/commands/*``) in a session object that persists Python state
across calls. Use it from scripts, notebooks, or as the primitive that
later powers IPython cell magics.

Call ``connect()`` to establish the execution context eagerly (the
``%pdl_connect`` magic does this for you); if the cluster is stopped,
``connect()`` starts it and returns without blocking for the cold start, so
call it again once the cluster is running. Otherwise the session creates the
context lazily the first time you run code. Either way subsequent calls reuse
the same context, so variables defined in one call remain visible to the next::

    from pydatalake.remote_session import RemoteSession

    with RemoteSession() as sess:
        sess.run("x = 41")
        sess.run("x += 1")
        assert sess.get("x") == 42

Local Python values can be marshalled into the remote namespace with
``set()`` and pulled back with ``get()``. Marshalling supports
primitives, ``pandas.DataFrame`` (via Arrow IPC), and any picklable
object. Spark DataFrames and other cluster-bound objects are rejected
with a clear error.

Notes
-----
This is an advanced programmatic API for remote execution. The notebook
cell magics in :mod:`pydatalake.magics` are the interactive front-end
over it. It is not exported from the top-level ``pydatalake`` package;
import the path explicitly to use it.
"""

from __future__ import annotations

import ast
import base64
import logging
import os
import pickle
import sys
import threading
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydatalake._lazy import install_extras_hint
from pydatalake.dbx import _config
from pydatalake.dbx._remote_context import _OUTPUT_TRUNCATED_MARKER, _RemoteContext
from pydatalake.exceptions import RemoteExecutionError

if TYPE_CHECKING:
    from databricks.sdk import WorkspaceClient

_logger = logging.getLogger(__name__)

_MAX_PAYLOAD_BYTES = 50 * 1024 * 1024  # 50 MB post-base64 cap

Codec = Literal["repr", "arrow", "pickle"]
_CODEC_REPR: Codec = "repr"
_CODEC_ARROW: Codec = "arrow"
_CODEC_PICKLE: Codec = "pickle"

# Sentinels framing payloads in the cluster's stdout. ``get`` prints a status
# line the parser reads (last one wins, so user code printing these can't shadow
# the epilogue we append). Primitives ride a single inline ``_REPR_SENTINEL``
# line; larger values (pandas/pickle) are written to a driver file and announced
# with a ``_FILE_SENTINEL`` status line carrying the path, then downloaded in
# chunks so the payload never rides the size-capped stdout.
_REPR_SENTINEL = "__PDL_REPR__"
_FILE_SENTINEL = "__PDL_FILE__"


class MarshallingError(RemoteExecutionError):
    """A value could not be marshalled across the local↔remote boundary."""


def rebind_trailing_expr(code: str, target: str) -> tuple[str, bool]:
    """Rebind a cell's final bare expression to ``target``.

    If the last statement of ``code`` is an expression, rewrite it as
    ``target = <expr>`` and return ``(unparsed_code, True)``. Otherwise return
    ``(code, False)`` unchanged. A ``SyntaxError`` is swallowed and surfaced as
    ``(code, False)`` so the caller can let the remote interpreter report it.

    Shared by :meth:`RemoteSession.run_expr` and the notebook magics'
    last-expression auto-display.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code, False
    if not tree.body or not isinstance(tree.body[-1], ast.Expr):
        return code, False

    last = tree.body[-1]
    assign = ast.Assign(
        targets=[ast.Name(id=target, ctx=ast.Store())],
        value=last.value,
    )
    ast.copy_location(assign, last)
    tree.body[-1] = assign
    ast.fix_missing_locations(tree)
    return ast.unparse(tree), True


class RemoteSession(_RemoteContext):
    """Long-lived Python REPL session on a Databricks cluster.

    Parameters
    ----------
    cluster_id : str, optional
        Databricks cluster ID. Falls back to ``DATABRICKS_CLUSTER_ID``
        env var, then ``cluster_id`` from ``~/.pydatalake.toml``.
    cluster_name : str, optional
        Databricks cluster name, resolved to an ID via the workspace API.
        Mutually exclusive with ``cluster_id``. On duplicate names the
        RUNNING cluster is preferred.
    profile : str, optional
        Databricks CLI profile name. Falls back to ``profile`` from
        ``~/.pydatalake.toml``.
    host : str, optional
        Databricks workspace URL. Used only when ``profile`` is not set.

    Notes
    -----
    The cluster execution context is created lazily on the first
    ``run``/``set``/``get`` call, or eagerly via :meth:`connect`.

    When ``cluster_id`` or ``cluster_name`` is passed explicitly, that exact
    cluster is always used — it is never auto-redirected to a different RUNNING
    cluster. The automatic switch applies only to clusters resolved from the
    ``DATABRICKS_CLUSTER_ID`` env var or ``~/.pydatalake.toml`` config.

    Examples
    --------
    >>> with RemoteSession() as sess:
    ...     sess.run("import pandas as pd")
    ...     sess.set("threshold", 1000)
    ...     sess.run("pdf = pd.DataFrame({'x': [1, 2000, 3]})")
    ...     sess.run("big = pdf[pdf.x > threshold]")
    ...     big = sess.get("big")
    """

    def __init__(
        self,
        cluster_id: str | None = None,
        profile: str | None = None,
        host: str | None = None,
        cluster_name: str | None = None,
    ):
        try:
            import databricks.sdk  # noqa: F401
        except ImportError:
            raise ImportError(
                "databricks-sdk is required for RemoteSession but is not installed.\n"
                f"{install_extras_hint('dbx', 'local')}"
            ) from None

        if cluster_id and cluster_name:
            raise ValueError("Pass either cluster_id or cluster_name, not both.")

        # The user named a cluster directly (vs. relying on env/config defaults)
        # → honor that exact cluster and never auto-redirect away from it.
        self._cluster_explicit = bool(cluster_id or cluster_name)
        self._profile = profile or _config.get("profile")
        self._host = host

        if cluster_name:
            from pydatalake.dbx._cluster import resolve_cluster_id_by_name

            self._cluster_id = resolve_cluster_id_by_name(
                cluster_name, host=self._host, profile=self._profile
            )
        else:
            self._cluster_id = (
                cluster_id or os.environ.get("DATABRICKS_CLUSTER_ID") or _config.get("cluster_id")
            )

        if not self._cluster_id:
            raise ValueError(
                "No cluster_id found. Pass cluster_id/cluster_name, set "
                "DATABRICKS_CLUSTER_ID, or run: pydatalake config -c <cluster-id>"
            )

        self._client: WorkspaceClient | None = None
        self._context_id: str | None = None
        self._cluster_resolved: bool = False
        self._context_lock = threading.RLock()
        self._session_id = uuid4().hex[:8]
        self._created_get_files = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run(self, code: str, timeout: int = 600) -> str:
        """Execute Python code on the cluster and return its stdout.

        State (variables, imports, etc.) persists across calls.

        Parameters
        ----------
        code : str
            Python source to execute on the cluster.
        timeout : int
            Max seconds to wait for the command to finish.

        Returns
        -------
        str
            Captured stdout from the remote execution.
        """
        return self._execute(code, timeout=timeout)

    def set(self, name: str, value: Any) -> None:
        """Bind ``value`` to ``name`` in the remote Python namespace.

        Parameters
        ----------
        name : str
            Python identifier to create on the cluster.
        value : Any
            Local value to ship to the cluster. Supported: primitives,
            ``pandas.DataFrame``, and any picklable object.

        Raises
        ------
        MarshallingError
            If ``value`` is too large or cannot be serialized.
        """
        if not name.isidentifier():
            raise ValueError(f"Not a valid Python identifier: {name!r}")
        snippet = _build_set_snippet(name, value)
        self._execute(snippet, show_status=False)

    def get(self, name: str, timeout: int = 600) -> Any:
        """Pull a value from the remote namespace back to local Python.

        Parameters
        ----------
        name : str
            Name of the remote variable to fetch.
        timeout : int
            Max seconds to wait for serialization + transfer.

        Returns
        -------
        Any
            The reconstructed local value.

        Raises
        ------
        MarshallingError
            If the remote value cannot be serialized (e.g., it's a Spark
            DataFrame or contains an unpicklable object).
        """
        if not name.isidentifier():
            raise ValueError(f"Not a valid Python identifier: {name!r}")
        # Primitives come back inline; pandas/pickle are written to a driver file
        # (this base path, extended with .parquet/.pkl on the cluster) and pulled
        # back via chunked download so the payload never rides the capped stdout.
        base_path = f"/tmp/pydatalake_get_{self._session_id}_{uuid4().hex[:8]}"
        snippet = _build_get_snippet(name, base_path)
        stdout = self._execute(snippet, timeout=timeout)
        result = _decode_payload(stdout, name)
        if not isinstance(result, _FilePayload):
            return result  # inline primitive

        self._created_get_files = True
        local_path = None
        try:
            local_path = self._download_driver_file(result.driver_path)
            return _decode_local_file(result.codec, local_path)
        finally:
            self._cleanup_driver_file(result.driver_path)
            if local_path and os.path.exists(local_path):
                os.remove(local_path)

    def run_expr(self, code: str, timeout: int = 600) -> Any:
        """Run ``code`` and return the value of its final expression.

        If the last statement is a bare expression, it is bound to a temp
        name on the cluster, then pulled back to local Python via the same
        marshalling path as :meth:`get`. If the last statement is not an
        expression, ``None`` is returned.

        Parameters
        ----------
        code : str
            Python source to execute on the cluster.
        timeout : int
            Max seconds to wait for execution and transfer.

        Returns
        -------
        Any
            The reconstructed value of the final expression, or ``None``.
        """
        rewritten, has_expr = rebind_trailing_expr(code, "_pdl_expr")
        self._execute(rewritten, timeout=timeout)
        if not has_expr:
            return None
        return self.get("_pdl_expr", timeout=timeout)

    def close(self) -> None:
        """Sweep up any driver get-files orphaned by a crash, then destroy the context.

        ``get`` already removes each file in its own ``finally``; this is a
        best-effort safety net and only runs if a file transfer ever happened.
        """
        if self._created_get_files and self._client is not None and self._context_id is not None:
            try:
                self._execute(
                    "import glob, os\n"
                    f'for _f in glob.glob("/tmp/pydatalake_get_{self._session_id}_*"):\n'
                    "    os.remove(_f)",
                    show_status=False,
                )
            except Exception:
                _logger.debug("Failed to clean up driver get-files", exc_info=True)
        super().close()


# ----------------------------------------------------------------------
# Marshalling
# ----------------------------------------------------------------------
#
# Every transfer rides on "execute code, capture stdout": set() prepends a
# bind statement, get() appends a serialize-and-print, and the local side
# parses sentinel-framed lines out of the stdout.


def _is_primitive(value: Any) -> bool:
    return isinstance(value, (bool, int, float, str, type(None)))


def _is_pandas_dataframe(value: Any) -> bool:
    """True for an exact ``pandas.DataFrame``; subclasses are pickled to keep their type."""
    pandas = sys.modules.get("pandas")
    return pandas is not None and type(value) is pandas.DataFrame


def _encode_value(value: Any) -> tuple[Codec, str]:
    """Encode ``value`` for transport. Returns ``(codec, payload)``."""
    if _is_primitive(value):
        return _CODEC_REPR, repr(value)

    if _is_pandas_dataframe(value):
        import pyarrow as pa

        table = pa.Table.from_pandas(value)
        sink = pa.BufferOutputStream()
        with pa.ipc.new_stream(sink, table.schema) as writer:
            writer.write_table(table)
        raw = sink.getvalue().to_pybytes()
        b64 = base64.b64encode(raw).decode()
        _check_size(b64, kind="pandas DataFrame")
        return _CODEC_ARROW, b64

    try:
        raw = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    except (pickle.PicklingError, TypeError, AttributeError) as exc:
        raise MarshallingError(
            f"Cannot marshal value of type {type(value).__name__}: {exc}. "
            "Spark DataFrames and other cluster-bound objects must stay on "
            "the cluster; call .toPandas() first to bring them local."
        ) from exc
    b64 = base64.b64encode(raw).decode()
    _check_size(b64, kind=type(value).__name__)
    return _CODEC_PICKLE, b64


def _check_size(b64: str, *, kind: str) -> None:
    if len(b64) > _MAX_PAYLOAD_BYTES:
        raise MarshallingError(
            f"Encoded {kind} payload is {len(b64):,} bytes — exceeds the "
            f"{_MAX_PAYLOAD_BYTES:,}-byte cap. Reduce the payload, or wait "
            "for the storage-backed escape hatch (planned for a later release)."
        )


def _build_set_snippet(name: str, value: Any) -> str:
    """Build the remote code that binds ``name`` to a marshalled local ``value``.

    The payload is interpolated into Python source sent to the cluster.
    Both interpolation paths are injection-safe by construction:
    - ``repr`` payload is ``repr()`` of a primitive (bool/int/float/str/None),
      which always produces a valid Python literal.
    - Arrow / pickle payloads are base64, whose alphabet ``[A-Za-z0-9+/=]``
      cannot break out of the surrounding double-quoted string.
    """
    codec, payload = _encode_value(value)

    if codec == _CODEC_REPR:
        return f"{name} = {payload}\n"

    if codec == _CODEC_ARROW:
        return (
            "import base64 as _b64, pyarrow as _pa\n"
            f'_buf = _b64.b64decode("{payload}")\n'
            f"{name} = _pa.ipc.open_stream(_buf).read_pandas()\n"
            "del _buf\n"
        )

    return (
        "import base64 as _b64, pickle as _pk\n"
        f'{name} = _pk.loads(_b64.b64decode("{payload}"))\n'
    )


class _FilePayload:
    """Marker returned by :func:`_decode_payload` when the value is in a driver file.

    Carries the codec and the driver path so :meth:`RemoteSession.get` can
    download and decode the file outside the stdout-parsing layer.
    """

    __slots__ = ("codec", "driver_path")

    def __init__(self, codec: str, driver_path: str):
        self.codec = codec
        self.driver_path = driver_path


def _build_get_snippet(name: str, base_path: str) -> str:
    """Build the remote code that serializes ``name`` for transfer back to local.

    Primitives are printed inline on a single ``_REPR_SENTINEL`` line. pandas and
    pickle-able values are written to a driver file (``base_path`` + ``.parquet``
    / ``.pkl``) and announced with a ``_FILE_SENTINEL`` status line carrying the
    full path — the payload itself never rides the size-capped stdout. The
    type-dispatch mirrors ``_encode_value`` because it runs inside the cluster's
    interpreter, where local helpers aren't reachable.
    """
    return f"""\
import pickle as _pk
_val = {name}
_t = type(_val)
_is_primitive = isinstance(_val, (bool, int, float, str, type(None)))
_is_pandas = _t is getattr(__import__("sys").modules.get("pandas"), "DataFrame", None)
_is_spark = _t.__module__.startswith("pyspark.") and _t.__name__ in (
    "DataFrame", "Column", "GroupedData",
)
if _is_spark:
    raise TypeError(
        "Cannot pull a {{}} from the cluster. Call .toPandas() first to bring "
        "it local as a pandas DataFrame.".format(_t.__name__)
    )
if _is_primitive:
    print("{_REPR_SENTINEL}", "{name}", "{_CODEC_REPR}", repr(_val))
elif _is_pandas:
    _path = "{base_path}.parquet"
    _val.to_parquet(_path)
    print("{_FILE_SENTINEL}", "{name}", "{_CODEC_ARROW}", _path)
    del _path
else:
    try:
        _raw = _pk.dumps(_val, protocol=_pk.HIGHEST_PROTOCOL)
    except Exception as _exc:
        raise TypeError(
            "Cannot marshal {{}}: {{}}".format(_t.__name__, _exc)
        ) from _exc
    _path = "{base_path}.pkl"
    with open(_path, "wb") as _f:
        _f.write(_raw)
    print("{_FILE_SENTINEL}", "{name}", "{_CODEC_PICKLE}", _path)
    del _raw, _path
del _val, _t
"""


def _decode_payload(stdout: str, name: str) -> Any:
    """Parse the status line for ``name`` from ``stdout``.

    Returns the decoded value directly for inline primitives, or a
    :class:`_FilePayload` (``codec`` + driver path) for values that were written
    to a driver file and must be downloaded by the caller.
    """
    # The Commands API caps a command's stdout (~50k chars) and replaces the
    # overflow with this marker. Inline primitives could in principle be huge;
    # detect truncation and fail with an actionable message. (File transfers no
    # longer ride stdout, so this is now mainly defense in depth.)
    if _OUTPUT_TRUNCATED_MARKER in stdout:
        raise MarshallingError(
            f"The value for {name!r} was too large to bring back — the cluster "
            "truncated its output. Reduce the data first (e.g. fewer rows/columns, "
            "an aggregation, or `.head(...)`) before pulling it local."
        )

    sentinels = (_FILE_SENTINEL, _REPR_SENTINEL)
    found: tuple[str, str, str] | None = None  # (sentinel, codec, payload)
    for line in stdout.splitlines():
        if not any(line.startswith(s + " ") for s in sentinels):
            continue
        # Format: "<sentinel> <name> <codec> <payload>"
        parts = line.split(" ", 3)
        if len(parts) != 4:
            continue
        sentinel, var_name, codec, payload = parts
        if var_name == name:
            found = (sentinel, codec, payload)
    if found is None:
        raise MarshallingError(f"No payload returned for {name!r}. Remote stdout: {stdout!r}")

    sentinel, codec, payload = found
    if sentinel == _FILE_SENTINEL:
        return _FilePayload(codec, payload)
    # The only inline sentinel is _REPR_SENTINEL for primitives.
    # ast.literal_eval is safe over arbitrary input; only literals decode.
    return ast.literal_eval(payload)


def _decode_local_file(codec: str, local_path: str) -> Any:
    """Decode a downloaded driver file into a local Python value."""
    if codec == _CODEC_ARROW:
        import pandas as pd

        return pd.read_parquet(local_path)
    if codec == _CODEC_PICKLE:
        with open(local_path, "rb") as f:
            # Only reached for codec="pickle": trusts the remote. See ROADMAP.md.
            return pickle.loads(f.read())  # noqa: S301
    raise MarshallingError(f"Unknown codec: {codec!r}")
