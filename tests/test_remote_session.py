"""Tests for RemoteSession (long-lived REPL on a Databricks cluster)."""

from __future__ import annotations

import base64
import os
import pickle
from unittest.mock import MagicMock, patch

import pandas as pd
import pyarrow as pa
import pytest

from pydatalake.exceptions import (
    AuthenticationError,
    ClusterNotRunningError,
    RemoteExecutionError,
)

# ---------------------------------------------------------------------------
# Helpers — mirror tests/test_dbx_sql.py conventions
# ---------------------------------------------------------------------------


def _mock_sdk_modules():
    """Return a dict of mocked databricks.sdk modules for patch.dict(sys.modules)."""
    sdk = MagicMock()
    sdk.WorkspaceClient = MagicMock

    compute = MagicMock()
    compute.Language.PYTHON = "python"
    compute.State.RUNNING = "RUNNING"

    return {
        "databricks": MagicMock(),
        "databricks.sdk": sdk,
        "databricks.sdk.service": MagicMock(),
        "databricks.sdk.service.compute": compute,
    }


def _make_session(cluster_id="test-cluster-123", profile=None):
    """Create a RemoteSession with a mocked WorkspaceClient and pre-seeded context."""
    from pydatalake.remote_session import RemoteSession

    sess = RemoteSession(cluster_id=cluster_id, profile=profile)
    sess._cluster_resolved = True

    mock_client = MagicMock()
    mock_cluster = MagicMock()
    mock_cluster.state = MagicMock()
    mock_cluster.state.value = "RUNNING"
    mock_cluster.state.__eq__ = lambda self, other: True
    mock_cluster.state.__ne__ = lambda self, other: False
    mock_client.clusters.get.return_value = mock_cluster

    mock_ctx = MagicMock()
    mock_ctx.id = "ctx-abc123"
    mock_client.command_execution.create.return_value.result.return_value = mock_ctx

    sess._client = mock_client
    return sess, mock_client


def _make_text_result(data: str):
    """Build a fake Commands API result with text stdout."""
    result = MagicMock()
    result.results.result_type.value = "text"
    result.results.data = data
    return result


def _set_execute_responses(mock_client, responses: list[str]):
    """Make the mock cluster return the given stdout values, one per execute call."""
    counter = {"i": 0}

    def _factory(*args, **kwargs):
        i = counter["i"]
        counter["i"] += 1
        return _make_text_result(responses[i])

    mock_client.command_execution.execute.return_value.result = _factory


# ---------------------------------------------------------------------------
# Marshalling codecs (no remote execution involved)
# ---------------------------------------------------------------------------


class _Frame(pd.DataFrame):
    """A DataFrame subclass, defined at module level so it can be pickled."""


class TestMarshallingEncode:
    def test_primitive_int_uses_repr(self):
        from pydatalake.remote_session import _encode_value

        kind, payload = _encode_value(42)
        assert kind == "repr"
        assert payload == "42"

    def test_primitive_float_uses_repr(self):
        from pydatalake.remote_session import _encode_value

        kind, payload = _encode_value(3.14)
        assert kind == "repr"
        assert payload == "3.14"

    def test_primitive_bool_uses_repr(self):
        from pydatalake.remote_session import _encode_value

        kind, payload = _encode_value(True)
        assert kind == "repr"
        assert payload == "True"

    def test_primitive_str_uses_repr(self):
        from pydatalake.remote_session import _encode_value

        kind, payload = _encode_value("hello")
        assert kind == "repr"
        assert payload == "'hello'"

    def test_primitive_none_uses_repr(self):
        from pydatalake.remote_session import _encode_value

        kind, payload = _encode_value(None)
        assert kind == "repr"
        assert payload == "None"

    def test_pandas_subclass_is_pickled_to_keep_its_type(self):
        from pydatalake.remote_session import _encode_value

        kind, _ = _encode_value(_Frame({"a": [1]}))
        assert kind == "pickle"

    def test_pandas_dataframe_uses_arrow(self):
        from pydatalake.remote_session import _encode_value

        df = pd.DataFrame({"a": [1, 2, 3], "b": ["x", "y", "z"]})
        kind, payload = _encode_value(df)
        assert kind == "arrow"
        # Round-trip through Arrow to verify the bytes are valid
        buf = base64.b64decode(payload)
        round_tripped = pa.ipc.open_stream(buf).read_pandas()
        pd.testing.assert_frame_equal(round_tripped, df)

    def test_dict_falls_back_to_pickle(self):
        from pydatalake.remote_session import _encode_value

        value = {"nested": [1, 2, 3], "key": "val"}
        kind, payload = _encode_value(value)
        assert kind == "pickle"
        assert pickle.loads(base64.b64decode(payload)) == value

    def test_list_falls_back_to_pickle(self):
        from pydatalake.remote_session import _encode_value

        kind, payload = _encode_value([1, 2, "three"])
        assert kind == "pickle"
        assert pickle.loads(base64.b64decode(payload)) == [1, 2, "three"]

    def test_unpicklable_raises_marshalling_error(self):
        from pydatalake.remote_session import MarshallingError, _encode_value

        # Lambdas are not picklable
        with pytest.raises(MarshallingError, match="Cannot marshal"):
            _encode_value(lambda x: x)

    def test_oversized_payload_rejected(self):
        from pydatalake.remote_session import MarshallingError, _encode_value

        # 60 MB string → b64 ~80 MB, exceeds the 50 MB cap
        big = "x" * (60 * 1024 * 1024)
        with pytest.raises(MarshallingError, match="exceeds"):
            _encode_value(big.encode())  # bytes are picklable, will fall to pickle path


# ---------------------------------------------------------------------------
# Snippet construction
# ---------------------------------------------------------------------------


class TestSnippetConstruction:
    def test_set_snippet_for_primitive(self):
        from pydatalake.remote_session import _build_set_snippet

        snippet = _build_set_snippet("threshold", 1000)
        assert "threshold = 1000" in snippet

    def test_set_snippet_for_pandas_includes_arrow_decode(self):
        from pydatalake.remote_session import _build_set_snippet

        df = pd.DataFrame({"a": [1, 2]})
        snippet = _build_set_snippet("pdf", df)
        assert "pyarrow" in snippet
        assert "pdf =" in snippet
        assert "open_stream" in snippet

    def test_set_snippet_for_pickle_includes_pickle_decode(self):
        from pydatalake.remote_session import _build_set_snippet

        snippet = _build_set_snippet("config", {"a": 1})
        assert "pickle" in snippet
        assert "config =" in snippet

    def test_get_snippet_references_name(self):
        from pydatalake.remote_session import _build_get_snippet

        snippet = _build_get_snippet("my_var", "/tmp/pydatalake_get_s_q")
        # The snippet must read the name and emit a sentinel-framed status line
        assert "_val = my_var" in snippet
        assert '"my_var"' in snippet


# ---------------------------------------------------------------------------
# Payload decode
# ---------------------------------------------------------------------------


class TestDecodePayload:
    def test_decode_primitive(self):
        from pydatalake.remote_session import _REPR_SENTINEL, _decode_payload

        stdout = f"{_REPR_SENTINEL} answer repr 42\n"
        assert _decode_payload(stdout, "answer") == 42

    def test_decode_string(self):
        from pydatalake.remote_session import _REPR_SENTINEL, _decode_payload

        stdout = f"{_REPR_SENTINEL} greeting repr 'hello'\n"
        assert _decode_payload(stdout, "greeting") == "hello"

    def test_decode_ignores_unrelated_stdout(self):
        from pydatalake.remote_session import _REPR_SENTINEL, _decode_payload

        stdout = (
            "some print statement\n"
            "another line\n"
            f"{_REPR_SENTINEL} x repr 7\n"
            "trailing chatter\n"
        )
        assert _decode_payload(stdout, "x") == 7

    def test_decode_uses_last_sentinel_for_name(self):
        """If the cell printed the sentinel twice for the same name, take the last."""
        from pydatalake.remote_session import _REPR_SENTINEL, _decode_payload

        stdout = f"{_REPR_SENTINEL} x repr 1\n{_REPR_SENTINEL} x repr 2\n"
        assert _decode_payload(stdout, "x") == 2

    def test_decode_missing_payload_raises(self):
        from pydatalake.remote_session import MarshallingError, _decode_payload

        with pytest.raises(MarshallingError, match="No payload"):
            _decode_payload("just some text\n", "missing")

    def test_decode_file_sentinel_returns_filepayload(self):
        from pydatalake.remote_session import (
            _FILE_SENTINEL,
            _decode_payload,
            _FilePayload,
        )

        stdout = f"{_FILE_SENTINEL} pdf arrow /tmp/pydatalake_get_s_q.parquet\n"
        result = _decode_payload(stdout, "pdf")
        assert isinstance(result, _FilePayload)
        assert result.codec == "arrow"
        assert result.driver_path == "/tmp/pydatalake_get_s_q.parquet"

    def test_decode_truncation_marker_raises(self):
        from pydatalake.remote_session import MarshallingError, _decode_payload

        with pytest.raises(MarshallingError, match="too large"):
            _decode_payload("*** WARNING: max output size exceeded ***\n", "x")


# ---------------------------------------------------------------------------
# RemoteSession lifecycle and state
# ---------------------------------------------------------------------------


class TestRemoteSessionLifecycle:
    def test_run_executes_and_returns_stdout(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()

        _set_execute_responses(mock_client, ["hello"])
        assert sess.run("print('hello')") == "hello"

    def test_connect_creates_context_eagerly(self):
        """connect() builds the execution context up front, before any run()."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()
            sess._context_id = None  # not yet created

            with patch("pydatalake.dbx._cluster._start_cluster_background") as start:
                sess.connect()

        mock_client.command_execution.create.assert_called_once()
        assert sess._context_id == "ctx-abc123"
        start.assert_not_called()  # RUNNING cluster needs no start

    def test_connect_is_idempotent(self):
        """A second connect() (context already created) does no extra work."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()
            sess._context_id = "ctx-existing"

            with patch("pydatalake.dbx._cluster._start_cluster_background") as start:
                sess.connect()

        mock_client.command_execution.create.assert_not_called()
        mock_client.clusters.get.assert_not_called()  # short-circuits before any API call
        start.assert_not_called()
        assert sess._context_id == "ctx-existing"

    @pytest.mark.parametrize("state", ["TERMINATED", "TERMINATING", "ERROR", "UNKNOWN"])
    def test_connect_stopped_starts_and_returns(self, state):
        """A stopped cluster is started in the background; connect returns at once."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()
            sess._context_id = None
            mock_client.clusters.get.return_value.state.value = state

            with (
                patch("pydatalake.dbx._cluster._start_cluster_background") as start,
                patch("time.sleep") as sleep,
            ):
                sess.connect()

        start.assert_called_once_with("test-cluster-123", host=sess._host, profile=sess._profile)
        mock_client.command_execution.create.assert_not_called()
        assert sess._context_id is None
        sleep.assert_not_called()  # never entered the poll loop
        mock_client.clusters.get.assert_called_once()  # single state read, no loop

    @pytest.mark.parametrize("state", ["STARTING", "PENDING", "RESIZING", "RESTARTING"])
    def test_connect_warming_does_not_start_or_create(self, state):
        """A cluster already warming up is left alone; connect just reports and returns."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()
            sess._context_id = None
            mock_client.clusters.get.return_value.state.value = state

            with (
                patch("pydatalake.dbx._cluster._start_cluster_background") as start,
                patch("time.sleep") as sleep,
            ):
                sess.connect()

        start.assert_not_called()
        mock_client.command_execution.create.assert_not_called()
        assert sess._context_id is None
        sleep.assert_not_called()

    def test_connect_then_run_reuses_context(self):
        """run() after connect() reuses the context — no second create."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()
            sess._context_id = None
            sess.connect()

        _set_execute_responses(mock_client, [""])
        sess.run("x = 1")

        mock_client.command_execution.create.assert_called_once()

    def test_state_persists_across_calls(self):
        """Two separate run() calls reuse the same context_id."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()

        _set_execute_responses(mock_client, ["", ""])
        sess.run("x = 1")
        sess.run("x += 1")

        # Context created exactly once; both executes reused it.
        mock_client.command_execution.create.assert_called_once()
        assert mock_client.command_execution.execute.call_count == 2
        for call in mock_client.command_execution.execute.call_args_list:
            assert call.kwargs.get("context_id") == "ctx-abc123"

    def test_close_destroys_context(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()

        sess._context_id = "ctx-to-destroy"
        sess.close()

        mock_client.command_execution.destroy.assert_called_once_with(
            cluster_id="test-cluster-123", context_id="ctx-to-destroy"
        )
        assert sess._context_id is None

    def test_close_is_idempotent(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()

        sess._context_id = "ctx-x"
        sess.close()
        sess.close()  # second call must not raise and must not call destroy again

        mock_client.command_execution.destroy.assert_called_once()

    def test_context_manager_calls_close(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()

        sess._context_id = "ctx-cm"
        with sess:
            pass

        mock_client.command_execution.destroy.assert_called_once()

    def test_context_not_found_recovers(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()

        sess._context_id = "ctx-stale"

        ok = _make_text_result("recovered")
        call_count = {"i": 0}

        def side_effect(*args, **kwargs):
            waiter = MagicMock()
            if call_count["i"] == 0:
                call_count["i"] += 1
                waiter.result.side_effect = Exception("ContextNotFound: ctx-stale")
                return waiter
            waiter.result.return_value = ok
            return waiter

        mock_client.command_execution.execute.side_effect = side_effect

        assert sess.run("print('recovered')") == "recovered"
        # Context recreated exactly once after the expiry
        mock_client.command_execution.create.assert_called_once()

    def test_cluster_not_running_raises(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()

            mock_cluster = MagicMock()
            mock_cluster.state = MagicMock()
            mock_cluster.state.value = "TERMINATED"
            mock_cluster.state.__ne__ = lambda self, other: True
            mock_client.clusters.get.return_value = mock_cluster

            # Force ensure_context to actually run by clearing the cached context_id
            sess._context_id = None
            # The lazy path fails fast and does NOT start the cluster — only
            # connect() does that.
            with patch("pydatalake.dbx._cluster._start_cluster_background") as start:
                with pytest.raises(ClusterNotRunningError, match="TERMINATED"):
                    sess.run("print('x')")
            start.assert_not_called()

    def test_execution_error_raises(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()

        sess._context_id = "ctx-err"

        err = MagicMock()
        err.results.result_type.value = "error"
        err.results.cause = "NameError: name 'foo' is not defined"
        mock_client.command_execution.execute.return_value.result.return_value = err

        with pytest.raises(RemoteExecutionError, match="NameError"):
            sess.run("foo()")


# ---------------------------------------------------------------------------
# RemoteSession.set / get end-to-end (round-trip the snippet through the mock)
# ---------------------------------------------------------------------------


class TestRemoteSessionSetGet:
    """Integration-flavour: locally execute the snippet RemoteSession sends.

    The remote side is mocked, but the snippet itself is real Python — when
    fed to the mock, we can exec() it locally to verify it's well-formed
    and produces the right sentinel-framed output. This catches snippet
    bugs without needing a real cluster.
    """

    def _exec_snippet_locally(self, snippet: str, namespace: dict) -> str:
        """Run a snippet in `namespace`, capturing stdout."""
        import io
        import sys

        buf = io.StringIO()
        old = sys.stdout
        sys.stdout = buf
        try:
            exec(snippet, namespace)
        finally:
            sys.stdout = old
        return buf.getvalue()

    def test_set_primitive_emits_valid_python(self):
        from pydatalake.remote_session import _build_set_snippet

        snippet = _build_set_snippet("threshold", 1000)
        ns: dict = {}
        self._exec_snippet_locally(snippet, ns)
        assert ns["threshold"] == 1000

    def test_set_pandas_round_trips_via_arrow(self):
        from pydatalake.remote_session import _build_set_snippet

        df = pd.DataFrame({"a": [1, 2, 3], "b": ["x", "y", "z"]})
        snippet = _build_set_snippet("pdf", df)
        ns: dict = {}
        self._exec_snippet_locally(snippet, ns)
        pd.testing.assert_frame_equal(ns["pdf"], df)

    def test_set_dict_round_trips_via_pickle(self):
        from pydatalake.remote_session import _build_set_snippet

        value = {"nested": [1, 2, 3], "key": "val"}
        snippet = _build_set_snippet("cfg", value)
        ns: dict = {}
        self._exec_snippet_locally(snippet, ns)
        assert ns["cfg"] == value

    def test_get_primitive_round_trips(self):
        # Primitives ride the inline repr path — _decode_payload returns directly.
        from pydatalake.remote_session import _build_get_snippet, _decode_payload

        snippet = _build_get_snippet("answer", "/tmp/pydatalake_get_s_q")
        ns = {"answer": 42}
        stdout = self._exec_snippet_locally(snippet, ns)
        assert _decode_payload(stdout, "answer") == 42

    def test_get_pandas_round_trips(self, tmp_path):
        # pandas is written to a driver file; the snippet prints a _FilePayload
        # status line. Exec it with a real base path, then decode the file locally.
        from pydatalake.remote_session import (
            _build_get_snippet,
            _decode_local_file,
            _decode_payload,
            _FilePayload,
        )

        df = pd.DataFrame({"x": [1, 2, 3], "y": [4.0, 5.0, 6.0]})
        base = str(tmp_path / "pydatalake_get_s_q")
        snippet = _build_get_snippet("pdf", base)
        stdout = self._exec_snippet_locally(snippet, {"pdf": df})
        payload = _decode_payload(stdout, "pdf")
        assert isinstance(payload, _FilePayload)
        assert payload.driver_path == base + ".parquet"
        pd.testing.assert_frame_equal(_decode_local_file(payload.codec, payload.driver_path), df)

    def test_get_dict_round_trips(self, tmp_path):
        from pydatalake.remote_session import (
            _build_get_snippet,
            _decode_local_file,
            _decode_payload,
            _FilePayload,
        )

        value = {"nested": [1, 2, 3]}
        base = str(tmp_path / "pydatalake_get_s_q")
        snippet = _build_get_snippet("cfg", base)
        stdout = self._exec_snippet_locally(snippet, {"cfg": value})
        payload = _decode_payload(stdout, "cfg")
        assert isinstance(payload, _FilePayload)
        assert payload.driver_path == base + ".pkl"
        assert _decode_local_file(payload.codec, payload.driver_path) == value

    def test_get_rejects_spark_dataframe(self):
        """Snippet must refuse to marshal a Spark DataFrame with a clear error."""
        from pydatalake.remote_session import _build_get_snippet

        # Fake a Spark DataFrame: a class in module pyspark.sql.dataframe named DataFrame
        class FakeSparkDF:
            pass

        FakeSparkDF.__module__ = "pyspark.sql.dataframe"
        FakeSparkDF.__name__ = "DataFrame"

        snippet = _build_get_snippet("sdf", "/tmp/pydatalake_get_s_q")
        ns = {"sdf": FakeSparkDF()}
        with pytest.raises(TypeError, match="Cannot pull"):
            self._exec_snippet_locally(snippet, ns)


class TestRemoteSessionPublicAPI:
    """Exercise set()/get() through the mock to confirm the full call path."""

    def test_set_executes_snippet_on_cluster(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()

        _set_execute_responses(mock_client, [""])
        sess.set("threshold", 1000)

        # The execute call should have received a snippet that binds threshold
        call = mock_client.command_execution.execute.call_args
        sent_code = call.kwargs.get("command", "")
        assert "threshold = 1000" in sent_code

    def test_get_decodes_response(self):
        from pydatalake.remote_session import _REPR_SENTINEL

        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()

        _set_execute_responses(mock_client, [f"{_REPR_SENTINEL} answer repr 42\n"])
        assert sess.get("answer") == 42

    def test_get_pandas_via_file_downloads_and_cleans_up(self, tmp_path):
        # pandas comes back through a driver file: get() runs the snippet (status
        # line), downloads the file, decodes it, and cleans up both ends.
        from pydatalake.remote_session import _FILE_SENTINEL

        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, mock_client = _make_session()

        df = pd.DataFrame({"x": [1, 2, 3]})
        driver_path = "/tmp/pydatalake_get_s_q.parquet"
        local = tmp_path / "local.parquet"
        df.to_parquet(local)

        _set_execute_responses(mock_client, [f"{_FILE_SENTINEL} big arrow {driver_path}\n"])
        sess._download_driver_file = MagicMock(return_value=str(local))
        sess._cleanup_driver_file = MagicMock()

        result = sess.get("big")
        pd.testing.assert_frame_equal(result, df)
        sess._download_driver_file.assert_called_once_with(driver_path)
        sess._cleanup_driver_file.assert_called_once_with(driver_path)

    def test_set_rejects_invalid_identifier(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, _ = _make_session()

        with pytest.raises(ValueError, match="identifier"):
            sess.set("not an identifier!", 1)

    def test_get_rejects_invalid_identifier(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            sess, _ = _make_session()

        with pytest.raises(ValueError, match="identifier"):
            sess.get("123bad")


# ---------------------------------------------------------------------------
# Constructor / config resolution
# ---------------------------------------------------------------------------


class TestConstructor:
    def test_explicit_cluster_id_wins(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            from pydatalake.remote_session import RemoteSession

            sess = RemoteSession(cluster_id="explicit-id")
            assert sess._cluster_id == "explicit-id"
            # A directly-passed cluster_id is explicit → never auto-redirected.
            assert sess._cluster_explicit is True

    def test_env_var_used_when_no_explicit(self):
        import pydatalake.remote_session as mod

        mock_config = MagicMock()
        mock_config.get.return_value = None
        with patch.object(mod, "_config", mock_config):
            with patch.dict("sys.modules", _mock_sdk_modules()):
                with patch.dict(os.environ, {"DATABRICKS_CLUSTER_ID": "from-env"}):
                    sess = mod.RemoteSession()
                    assert sess._cluster_id == "from-env"
                    # An env-var default is implicit → still redirectable.
                    assert sess._cluster_explicit is False

    def test_config_used_when_no_explicit_or_env(self):
        import pydatalake.remote_session as mod

        config_values = {"cluster_id": "from-config", "profile": "prof"}
        mock_config = MagicMock()
        mock_config.get.side_effect = config_values.get
        with patch.object(mod, "_config", mock_config):
            with patch.dict("sys.modules", _mock_sdk_modules()):
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("DATABRICKS_CLUSTER_ID", None)
                    sess = mod.RemoteSession()
                    assert sess._cluster_id == "from-config"
                    assert sess._profile == "prof"
                    # A config default is implicit → still redirectable.
                    assert sess._cluster_explicit is False

    def test_cluster_name_resolved_to_id(self):
        import pydatalake.remote_session as mod

        mock_config = MagicMock()
        mock_config.get.return_value = None
        with patch.object(mod, "_config", mock_config):
            with patch.dict("sys.modules", _mock_sdk_modules()):
                with patch(
                    "pydatalake.dbx._cluster.resolve_cluster_id_by_name",
                    return_value="resolved-id",
                ) as mock_resolve:
                    sess = mod.RemoteSession(cluster_name="My Cluster", profile="prof")
        assert sess._cluster_id == "resolved-id"
        mock_resolve.assert_called_once_with("My Cluster", host=None, profile="prof")
        # A directly-passed cluster_name is explicit → never auto-redirected.
        assert sess._cluster_explicit is True

    def test_cluster_id_and_name_together_raises(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            from pydatalake.remote_session import RemoteSession

            with pytest.raises(ValueError, match="not both"):
                RemoteSession(cluster_id="c1", cluster_name="My Cluster")

    def test_no_cluster_id_raises(self):
        import pydatalake.remote_session as mod

        mock_config = MagicMock()
        mock_config.get.return_value = None
        with patch.object(mod, "_config", mock_config):
            with patch.dict("sys.modules", _mock_sdk_modules()):
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("DATABRICKS_CLUSTER_ID", None)
                    with pytest.raises(ValueError, match="No cluster_id"):
                        mod.RemoteSession()

    def test_missing_sdk_raises_import_error(self):
        with patch.dict("sys.modules", {"databricks": None, "databricks.sdk": None}):
            from pydatalake.remote_session import RemoteSession

            with pytest.raises(ImportError, match="databricks-sdk is required") as exc_info:
                RemoteSession(cluster_id="c1")
        msg = str(exc_info.value)
        assert "[dbx]" in msg
        assert "[local]" in msg

    def test_get_client_with_profile(self):
        mocks = _mock_sdk_modules()
        wc_cls = MagicMock()
        mocks["databricks.sdk"].WorkspaceClient = wc_cls

        with patch.dict("sys.modules", mocks):
            with patch("pydatalake.remote_session._config") as mock_config:
                mock_config.get.return_value = None
                from pydatalake.remote_session import RemoteSession

                sess = RemoteSession(cluster_id="c1", profile="my-profile")
                sess._get_client()

        wc_cls.assert_called_once_with(profile="my-profile")

    def test_get_client_with_host(self):
        mocks = _mock_sdk_modules()
        wc_cls = MagicMock()
        mocks["databricks.sdk"].WorkspaceClient = wc_cls

        with patch.dict("sys.modules", mocks):
            with patch("pydatalake.remote_session._config") as mock_config:
                mock_config.get.return_value = None
                from pydatalake.remote_session import RemoteSession

                sess = RemoteSession(cluster_id="c1", host="https://h.databricks.net")
                sess._get_client()

        wc_cls.assert_called_once_with(host="https://h.databricks.net")

    def test_get_client_wraps_auth_error(self):
        mocks = _mock_sdk_modules()
        mocks["databricks.sdk"].WorkspaceClient = MagicMock(
            side_effect=Exception("default auth: cannot configure default credentials")
        )

        with patch.dict("sys.modules", mocks):
            from pydatalake.remote_session import RemoteSession

            sess = RemoteSession(cluster_id="c1")
            sess._client = None
            with pytest.raises(AuthenticationError):
                sess._get_client()


# ---------------------------------------------------------------------------
# Integration test (skip-by-default)
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.skipif(
    not os.environ.get("PYDATALAKE_INTEGRATION"),
    reason="Set PYDATALAKE_INTEGRATION=1 to run integration tests against a real cluster",
)
def test_integration_full_roundtrip():
    """End-to-end against a real cluster. Requires PYDATALAKE_INTEGRATION=1."""
    from pydatalake.remote_session import RemoteSession

    with RemoteSession() as sess:
        sess.run("x = 41")
        sess.run("x += 1")
        assert sess.get("x") == 42

        sess.set("threshold", 8_750_000.0)
        sess.run("y = threshold * 2")
        assert sess.get("y") == 17_500_000.0

        sess.run("import pandas as pd; pdf = pd.DataFrame({'a': [1, 2, 3]})")
        pdf = sess.get("pdf")
        assert list(pdf["a"]) == [1, 2, 3]
