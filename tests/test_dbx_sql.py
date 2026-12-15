"""Tests for DatabricksSQLExecutor."""

import base64
import os
import threading
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from pydatalake import _site
from pydatalake.exceptions import (
    AuthenticationError,
    ClusterNotRunningError,
    RemoteExecutionError,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mock_sdk_modules():
    """Return a dict of mocked databricks.sdk modules for patch.dict(sys.modules)."""
    sdk = MagicMock()
    sdk.WorkspaceClient = MagicMock

    compute = MagicMock()
    compute.Language.PYTHON = "python"
    compute.Language.SCALA = "scala"
    compute.State.RUNNING = "RUNNING"

    return {
        "databricks": MagicMock(),
        "databricks.sdk": sdk,
        "databricks.sdk.service": MagicMock(),
        "databricks.sdk.service.compute": compute,
    }


def _make_executor(cluster_id="test-cluster-123", profile=None):
    """Create a DatabricksSQLExecutor with a mocked WorkspaceClient."""
    from pydatalake.dbx._sql import DatabricksSQLExecutor

    executor = DatabricksSQLExecutor(cluster_id=cluster_id, profile=profile)
    executor._cluster_resolved = True  # skip lazy cluster resolution

    mock_client = MagicMock()
    # Cluster is running
    mock_cluster = MagicMock()
    mock_cluster.state = MagicMock()
    mock_cluster.state.value = "RUNNING"
    # Make state comparison work: state == State.RUNNING → True, != → False
    mock_cluster.state.__eq__ = lambda self, other: True
    mock_cluster.state.__ne__ = lambda self, other: False
    mock_client.clusters.get.return_value = mock_cluster

    # Context creation
    mock_ctx = MagicMock()
    mock_ctx.id = "ctx-abc123"
    mock_client.command_execution.create.return_value.result.return_value = mock_ctx

    executor._client = mock_client
    return executor, mock_client


def _set_execute_responses(mock_client, responses):
    """Make the mock cluster answer each execute call with the next response.

    A response is the command's stdout, ``("error", cause)`` for an error
    result, or ``("raise", message)`` for a command whose wait raises.
    """
    counter = {"i": 0}

    def _factory(*args, **kwargs):
        response = responses[counter["i"]]
        counter["i"] += 1
        kind, payload = response if isinstance(response, tuple) else ("text", response)
        if kind == "raise":
            raise RuntimeError(payload)
        result = MagicMock()
        result.results.result_type.value = kind
        result.results.data = payload
        result.results.cause = payload
        return result

    mock_client.command_execution.execute.return_value.result = _factory


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestDatabricksSQLExecutor:
    def test_run_sql_success(self, tmp_path):
        """Full pipeline: execute SQL, download parquet, return DataFrame."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()

        # Prepare a real parquet file for download simulation
        expected_df = pd.DataFrame({"col_a": [1, 2, 3], "col_b": ["x", "y", "z"]})
        parquet_path = tmp_path / "test.parquet"
        expected_df.to_parquet(parquet_path)
        parquet_bytes = parquet_path.read_bytes()
        b64_encoded = base64.b64encode(parquet_bytes).decode()

        # Mock execute calls in order: SQL (row count), file size + chunk count,
        # one chunk download, cleanup.
        _set_execute_responses(
            mock_client,
            ["ROWS:3", f"SIZE:{len(parquet_bytes)} CHUNKS:1", b64_encoded, ""],
        )

        df = executor.run_sql("SELECT * FROM test_table")
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 3
        assert list(df.columns) == ["col_a", "col_b"]

    def test_run_sql_multichunk_download_reassembles(self, tmp_path):
        """A result split across multiple chunks reassembles correctly (progress path)."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()

        expected_df = pd.DataFrame({"col_a": [1, 2, 3], "col_b": ["x", "y", "z"]})
        parquet_path = tmp_path / "test.parquet"
        expected_df.to_parquet(parquet_path)
        raw = parquet_path.read_bytes()

        # Split the bytes into two chunks at the cluster-side _CHUNK_SIZE boundary.
        from pydatalake.dbx._remote_context import _CHUNK_SIZE

        c0, c1 = raw[:_CHUNK_SIZE], raw[_CHUNK_SIZE:]
        # The ordered list is its own guard: an extra _execute would IndexError.
        _set_execute_responses(
            mock_client,
            [
                "ROWS:3",
                f"SIZE:{len(raw)} CHUNKS:2",
                base64.b64encode(c0).decode(),
                base64.b64encode(c1).decode(),
                "",  # cleanup
            ],
        )

        df = executor.run_sql("SELECT * FROM big_table")
        pd.testing.assert_frame_equal(df, expected_df)

    def test_single_chunk_download_shows_no_progress_bar(self, tmp_path):
        """A one-chunk download must not construct a rich Progress bar."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()

        expected_df = pd.DataFrame({"a": [1]})
        parquet_path = tmp_path / "t.parquet"
        expected_df.to_parquet(parquet_path)
        raw = parquet_path.read_bytes()
        _set_execute_responses(
            mock_client,
            ["ROWS:1", f"SIZE:{len(raw)} CHUNKS:1", base64.b64encode(raw).decode(), ""],
        )

        with patch("rich.progress.Progress") as mock_progress:
            executor.run_sql("SELECT 1")
        mock_progress.assert_not_called()

    def test_context_reuse(self):
        """Second query should reuse the existing context."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()

        # Set up context as already created
        executor._context_id = "ctx-existing"

        mock_result = MagicMock()
        mock_result.results.result_type.value = "text"
        mock_result.results.data = "ROWS:0"
        mock_client.command_execution.execute.return_value.result.return_value = mock_result

        executor.run_sql("SELECT 1")

        # Should NOT create a new context
        mock_client.command_execution.create.assert_not_called()
        # Should use existing context
        call_args = mock_client.command_execution.execute.call_args
        assert call_args.kwargs.get("context_id") == "ctx-existing"

    def test_cluster_not_running(self):
        """Raises ClusterNotRunningError if cluster is not RUNNING."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()

            mock_cluster = MagicMock()
            mock_cluster.state = MagicMock()
            mock_cluster.state.value = "TERMINATED"
            mock_cluster.state.__ne__ = lambda self, other: True
            mock_client.clusters.get.return_value = mock_cluster

            with pytest.raises(ClusterNotRunningError, match="TERMINATED"):
                executor.run_sql("SELECT 1")

    def test_cluster_resizing_retries_then_runs(self):
        """Waits and retries when cluster is RESIZING, succeeds once RUNNING."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()

        resizing = MagicMock()
        resizing.value = "RESIZING"
        resizing.__eq__ = lambda self, other: False  # != State.RUNNING
        resizing.__ne__ = lambda self, other: True

        running = MagicMock()
        running.value = "RUNNING"
        running.__eq__ = lambda self, other: True  # == State.RUNNING
        running.__ne__ = lambda self, other: False

        cluster_resizing = MagicMock()
        cluster_resizing.state = resizing
        cluster_running = MagicMock()
        cluster_running.state = running

        mock_client.clusters.get.side_effect = [cluster_resizing, cluster_running]

        mock_result = MagicMock()
        mock_result.results.result_type.value = "text"
        mock_result.results.data = "ROWS:0"
        mock_client.command_execution.execute.return_value.result.return_value = mock_result

        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor._client = mock_client
            with patch("pydatalake.dbx._remote_context.time.sleep") as mock_sleep:
                executor.run_sql("SELECT 1")

        mock_sleep.assert_called_once_with(15)
        assert mock_client.clusters.get.call_count == 2

    def test_cluster_resizing_timeout_raises(self):
        """Raises ClusterNotRunningError when RESIZING exceeds max wait."""
        resizing = MagicMock()
        resizing.value = "RESIZING"
        resizing.__eq__ = lambda self, other: False
        resizing.__ne__ = lambda self, other: True

        cluster_resizing = MagicMock()
        cluster_resizing.state = resizing

        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()
            mock_client.clusters.get.return_value = cluster_resizing

            with (
                patch("pydatalake.dbx._remote_context.time.sleep"),
                patch(
                    "pydatalake.dbx._remote_context.time.monotonic",
                    side_effect=[0.0, 0.0, 9999.0],
                ),
                pytest.raises(ClusterNotRunningError, match="RESIZING"),
            ):
                executor.run_sql("SELECT 1")

    def test_execution_error(self):
        """RemoteExecutionError raised when execution returns an error result."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()

        executor._context_id = "ctx-123"

        mock_result = MagicMock()
        mock_result.results.result_type.value = "error"
        mock_result.results.cause = "NameError: name 'foo' is not defined"
        mock_client.command_execution.execute.return_value.result.return_value = mock_result

        with pytest.raises(RemoteExecutionError, match="NameError"):
            executor._execute("foo()")

    @pytest.mark.parametrize("language", ["python", "scala"])
    def test_context_not_found_retry(self, language):
        """Auto-recreates context on ContextNotFound error, keeping the language."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()
            executor._context_id = "ctx-expired"
            _set_execute_responses(
                mock_client, [("raise", "ContextNotFound: ctx-expired"), "hello"]
            )

            assert executor._execute("code", language=language) == "hello"

        mock_client.command_execution.create.assert_called_once()
        sent = mock_client.command_execution.execute.call_args_list
        assert [c.kwargs["language"] for c in sent] == [language, language]

    def test_context_recovery_reuses_a_context_another_thread_replaced(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()
            executor._context_id = "ctx-old"
            ok = MagicMock()
            ok.results.result_type.value = "text"
            ok.results.data = "ok"

            def expired(*args, **kwargs):
                executor._context_id = "ctx-new"  # another thread already recovered
                raise RuntimeError("ContextNotFound: ctx-old")

            waiters = [MagicMock(), MagicMock()]
            waiters[0].result.side_effect = expired
            waiters[1].result.return_value = ok
            mock_client.command_execution.execute.side_effect = waiters

            assert executor._execute("code") == "ok"

        mock_client.command_execution.create.assert_not_called()
        sent = mock_client.command_execution.execute.call_args_list
        assert [c.kwargs["context_id"] for c in sent] == ["ctx-old", "ctx-new"]

    def test_close_waits_for_the_context_lock(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, _ = _make_executor()
        executor._context_id = "ctx-1"
        executor._execute = MagicMock(return_value="")  # skip close()'s remote cleanup

        with executor._context_lock:
            closer = threading.Thread(target=executor.close)
            closer.start()
            closer.join(timeout=0.2)
            assert closer.is_alive()
        closer.join()

        assert executor._context_id is None

    def test_new_context_replays_setup(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()
            executor._context_setup = (("setup()", "scala"),)
            _set_execute_responses(mock_client, ["", "ok"])

            assert executor._execute("code") == "ok"

        sent = mock_client.command_execution.execute.call_args_list
        assert [(c.kwargs["language"], c.kwargs["command"]) for c in sent] == [
            ("scala", "setup()"),
            ("python", "code"),
        ]

    def test_failed_setup_replay_does_not_block_the_command(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()
            executor._context_setup = (("setup()", "scala"),)
            _set_execute_responses(mock_client, [("error", "boom"), "ok"])

            assert executor._execute("code") == "ok"

    @pytest.mark.parametrize(
        ("kwargs", "language"), [({}, "python"), ({"language": "scala"}, "scala")]
    )
    def test_execute_language(self, kwargs, language):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()
            _set_execute_responses(mock_client, ["ok"])
            assert executor._execute("code", **kwargs) == "ok"

        assert mock_client.command_execution.execute.call_args.kwargs["language"] == language

    def test_empty_result(self):
        """Returns empty DataFrame when query returns 0 rows."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()

        executor._context_id = "ctx-123"

        call_count = [0]

        def mock_execute_result(*args, **kwargs):
            result = MagicMock()
            results = MagicMock()
            results.result_type = MagicMock()
            results.result_type.value = "text"
            if call_count[0] == 0:
                results.data = "ROWS:0"
            else:
                results.data = ""  # cleanup
            result.results = results
            call_count[0] += 1
            return result

        mock_client.command_execution.execute.return_value.result = mock_execute_result

        df = executor.run_sql("SELECT * FROM empty_table")
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 0

    def test_close_destroys_context(self):
        """close() destroys the execution context."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()

        executor._context_id = "ctx-to-destroy"

        # Mock the cleanup execute call
        mock_result = MagicMock()
        mock_result.results.result_type.value = "text"
        mock_result.results.data = ""
        mock_client.command_execution.execute.return_value.result.return_value = mock_result

        executor.close()

        mock_client.command_execution.destroy.assert_called_once_with(
            cluster_id="test-cluster-123", context_id="ctx-to-destroy"
        )
        assert executor._context_id is None

    def test_cleanup_driver_file_validates_path(self):
        """Only cleans up files matching the expected pattern."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()

        executor._context_id = "ctx-123"

        # Should NOT attempt cleanup for non-matching paths
        executor._cleanup_driver_file("/tmp/evil_path.parquet")
        mock_client.command_execution.execute.assert_not_called()

        # Should attempt cleanup for matching paths
        mock_result = MagicMock()
        mock_result.results.result_type.value = "text"
        mock_result.results.data = ""
        mock_client.command_execution.execute.return_value.result.return_value = mock_result

        executor._cleanup_driver_file("/tmp/pydatalake_sql_abcd1234_ef567890.parquet")
        mock_client.command_execution.execute.assert_called_once()

    def test_missing_sdk_import(self):
        """ImportError with install hint when databricks-sdk is missing."""
        with patch.dict("sys.modules", {"databricks": None, "databricks.sdk": None}):
            from pydatalake.dbx._sql import DatabricksSQLExecutor

            with pytest.raises(ImportError, match="databricks-sdk is required") as exc_info:
                DatabricksSQLExecutor(cluster_id="test")
        msg = str(exc_info.value)
        assert "[dbx]" in msg
        assert "[local]" in msg

    def test_config_resolution(self):
        """Reads cluster_id and profile from ~/.pydatalake.toml when not provided."""
        import pydatalake.dbx._sql as _sql_mod

        config_values = {"cluster_id": "config-cluster", "profile": "config-profile"}
        mock_config = MagicMock()
        mock_config.get.side_effect = config_values.get
        with patch.object(_sql_mod, "_config", mock_config):
            with patch.dict("sys.modules", _mock_sdk_modules()):
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("DATABRICKS_CLUSTER_ID", None)
                    executor = _sql_mod.DatabricksSQLExecutor()
                    assert executor._cluster_id == "config-cluster"
                    assert executor._profile == "config-profile"

    def test_no_cluster_id_raises(self):
        """ValueError when no cluster_id can be resolved."""
        import pydatalake.dbx._sql as _sql_mod

        mock_config = MagicMock()
        mock_config.get.return_value = None
        with patch.object(_sql_mod, "_config", mock_config):
            with patch.dict("sys.modules", _mock_sdk_modules()):
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("DATABRICKS_CLUSTER_ID", None)
                    with pytest.raises(ValueError, match="No cluster_id found"):
                        _sql_mod.DatabricksSQLExecutor()

    def test_context_manager(self):
        """Context manager calls close()."""
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()

        executor._context_id = "ctx-cm"
        mock_result = MagicMock()
        mock_result.results.result_type.value = "text"
        mock_result.results.data = ""
        mock_client.command_execution.execute.return_value.result.return_value = mock_result

        with executor:
            pass

        mock_client.command_execution.destroy.assert_called_once()

    def test_get_client_host_only(self):
        """When host is set and profile is None, WorkspaceClient(host=...) is used."""
        mocks = _mock_sdk_modules()
        mock_wc_cls = MagicMock()
        mocks["databricks.sdk"].WorkspaceClient = mock_wc_cls

        with patch.dict("sys.modules", mocks):
            with patch("pydatalake.dbx._sql._config") as mock_config:
                mock_config.get.return_value = None
                from pydatalake.dbx._sql import DatabricksSQLExecutor

                executor = DatabricksSQLExecutor(
                    cluster_id="c1", host="https://myhost.azuredatabricks.net"
                )

                executor._get_client()

        mock_wc_cls.assert_called_once_with(host="https://myhost.azuredatabricks.net")

    def test_get_client_profile_takes_precedence_over_host(self):
        """profile takes precedence over host when both are set."""
        mocks = _mock_sdk_modules()
        mock_wc_cls = MagicMock()
        mocks["databricks.sdk"].WorkspaceClient = mock_wc_cls

        with patch.dict("sys.modules", mocks):
            with patch("pydatalake.dbx._config.get", return_value=None):
                from pydatalake.dbx._sql import DatabricksSQLExecutor

                executor = DatabricksSQLExecutor(
                    cluster_id="c1", profile="my-profile", host="https://myhost.azuredatabricks.net"
                )

                executor._get_client()

        mock_wc_cls.assert_called_once_with(profile="my-profile")

    def test_get_client_bare_when_no_profile_no_host(self):
        """Bare WorkspaceClient() when neither profile nor host is set."""
        mocks = _mock_sdk_modules()
        mock_wc_cls = MagicMock()
        mocks["databricks.sdk"].WorkspaceClient = mock_wc_cls

        with patch.dict("sys.modules", mocks):
            with patch("pydatalake.dbx._sql._config") as mock_config:
                mock_config.get.return_value = None
                from pydatalake.dbx._sql import DatabricksSQLExecutor

                executor = DatabricksSQLExecutor(cluster_id="c1")

                executor._get_client()

        mock_wc_cls.assert_called_once_with()

    def test_get_client_wraps_auth_error(self):
        """SDK auth error in WorkspaceClient() becomes AuthenticationError."""
        mocks = _mock_sdk_modules()
        mocks["databricks.sdk"].WorkspaceClient = MagicMock(
            side_effect=Exception("default auth: cannot configure default credentials")
        )

        with patch.dict("sys.modules", mocks):
            from pydatalake.dbx._sql import DatabricksSQLExecutor

            executor = DatabricksSQLExecutor(cluster_id="test-cluster")
            executor._client = None
            with pytest.raises(
                AuthenticationError, match="pydatalake auth --connection databricks"
            ):
                executor._get_client()

    def test_get_client_non_auth_error_propagates(self):
        """Non-auth errors from WorkspaceClient() propagate unchanged."""
        mocks = _mock_sdk_modules()
        mocks["databricks.sdk"].WorkspaceClient = MagicMock(
            side_effect=RuntimeError("network error")
        )

        with patch.dict("sys.modules", mocks):
            from pydatalake.dbx._sql import DatabricksSQLExecutor

            executor = DatabricksSQLExecutor(cluster_id="test-cluster")
            executor._client = None
            with pytest.raises(RuntimeError, match="network error"):
                executor._get_client()


class TestClusterResolutionInExecutor:
    """Tests for lazy resolve_cluster integration in DatabricksSQLExecutor."""

    def test_redirect_updates_cluster_id(self):
        import pydatalake.dbx._cluster as _cluster_mod
        from pydatalake.dbx._cluster import ResolvedCluster

        redirected = ResolvedCluster(
            cluster_id="running-cluster",
            name="Running Cluster",
            was_redirected=True,
            original_name="Original",
            original_state="RESIZING",
        )

        with patch.dict("sys.modules", _mock_sdk_modules()):
            from pydatalake.dbx._sql import DatabricksSQLExecutor

            executor = DatabricksSQLExecutor(cluster_id="original-cluster")
            with patch.object(_cluster_mod, "resolve_cluster", return_value=redirected):
                executor._resolve_cluster()

        assert executor._cluster_id == "running-cluster"

    def test_no_redirect_preserves_cluster_id(self):
        import pydatalake.dbx._cluster as _cluster_mod
        from pydatalake.dbx._cluster import ResolvedCluster

        passthrough = ResolvedCluster(
            cluster_id="my-cluster",
            name="My Cluster",
            was_redirected=False,
            original_name="My Cluster",
            original_state="RUNNING",
        )

        with patch.dict("sys.modules", _mock_sdk_modules()):
            from pydatalake.dbx._sql import DatabricksSQLExecutor

            executor = DatabricksSQLExecutor(cluster_id="my-cluster")
            with patch.object(_cluster_mod, "resolve_cluster", return_value=passthrough):
                executor._resolve_cluster()

        assert executor._cluster_id == "my-cluster"

    def test_explicit_cluster_id_passes_explicit_flag(self):
        """A directly-passed cluster_id resolves with explicit=True (no redirect)."""
        import pydatalake.dbx._cluster as _cluster_mod
        from pydatalake.dbx._cluster import ResolvedCluster

        passthrough = ResolvedCluster(
            cluster_id="my-cluster",
            name="My Cluster",
            was_redirected=False,
            original_name="My Cluster",
            original_state="TERMINATED",
        )

        with patch.dict("sys.modules", _mock_sdk_modules()):
            from pydatalake.dbx._sql import DatabricksSQLExecutor

            executor = DatabricksSQLExecutor(cluster_id="my-cluster")
            with patch.object(
                _cluster_mod, "resolve_cluster", return_value=passthrough
            ) as mock_resolve:
                executor._resolve_cluster()

        assert mock_resolve.call_args.kwargs["explicit"] is True

    def test_explicit_stopped_cluster_message_not_misleading(self, capsys):
        """Explicit + stopped must not claim 'No running clusters found'."""
        import pydatalake.dbx._cluster as _cluster_mod
        from pydatalake.dbx._cluster import ResolvedCluster

        # was_redirected=False because redirect was suppressed, not because no
        # RUNNING alternative existed.
        suppressed = ResolvedCluster(
            cluster_id="my-cluster",
            name="My Cluster",
            was_redirected=False,
            original_name="My Cluster",
            original_state="TERMINATED",
        )

        with patch.dict("sys.modules", _mock_sdk_modules()):
            from pydatalake.dbx._sql import DatabricksSQLExecutor

            executor = DatabricksSQLExecutor(cluster_id="my-cluster")
            with patch.object(_cluster_mod, "resolve_cluster", return_value=suppressed):
                executor._resolve_cluster()

        err = capsys.readouterr().err
        assert "No running clusters found" not in err
        assert "Using your specified cluster" in err
        assert "My Cluster" in err

    def test_resolution_failure_preserves_cluster_id(self):
        import pydatalake.dbx._cluster as _cluster_mod

        with patch.dict("sys.modules", _mock_sdk_modules()):
            from pydatalake.dbx._sql import DatabricksSQLExecutor

            executor = DatabricksSQLExecutor(cluster_id="my-cluster")
            with patch.object(
                _cluster_mod, "resolve_cluster", side_effect=RuntimeError("SDK error")
            ):
                executor._resolve_cluster()

        assert executor._cluster_id == "my-cluster"

    def test_resolution_runs_only_once(self):
        import pydatalake.dbx._cluster as _cluster_mod
        from pydatalake.dbx._cluster import ResolvedCluster

        passthrough = ResolvedCluster(
            cluster_id="my-cluster",
            name="My Cluster",
            was_redirected=False,
            original_name="My Cluster",
            original_state="RUNNING",
        )

        with patch.dict("sys.modules", _mock_sdk_modules()):
            from pydatalake.dbx._sql import DatabricksSQLExecutor

            executor = DatabricksSQLExecutor(cluster_id="my-cluster")
            with patch.object(
                _cluster_mod, "resolve_cluster", return_value=passthrough
            ) as mock_resolve:
                executor._resolve_cluster()
                executor._resolve_cluster()

        mock_resolve.assert_called_once()


class TestClusterQueryBuilders:
    """A site can replace the cluster-side code that runs the query."""

    def _sent_code(self, monkeypatch, builders, sql="SELECT 1"):
        monkeypatch.setattr(_site, "cluster_query_builders", builders)
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, _ = _make_executor()
        with patch.object(executor, "_execute", return_value="ROWS:0") as execute:
            executor.run_sql(sql, max_rows=7)
        return execute.call_args_list[0].args[0]

    def test_default_code_without_builders(self, monkeypatch):
        code = self._sent_code(monkeypatch, [])
        assert "_pdf = spark.sql(_sql).limit(7).toPandas()\n" in code

    def test_first_builder_that_returns_code_wins(self, monkeypatch):
        seen = []

        def skip(sql, max_rows):
            seen.append((sql, max_rows))
            return None

        code = self._sent_code(
            monkeypatch, [skip, lambda sql, max_rows: "_pdf = custom(_sql)\n", lambda *_: "no"]
        )
        assert seen == [("SELECT 1", 7)]
        assert "_pdf = custom(_sql)\n\n_nrows = len(_pdf)" in code
        assert "spark.sql(_sql)" not in code


class TestContextSetup:
    """Per-context setup, and the site hook that can request it."""

    def test_setup_runs_once_per_context_and_again_in_a_new_one(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()
            _set_execute_responses(mock_client, ["", "", ""])

            executor.ensure_context_setup("start()", language="scala")
            executor.ensure_context_setup("start()", language="scala")
            executor._context_id = None  # the context expired or was closed
            executor._execute("code")

        sent = mock_client.command_execution.execute.call_args_list
        assert [(c.kwargs["language"], c.kwargs["command"]) for c in sent] == [
            ("scala", "start()"),
            ("scala", "start()"),
            ("python", "code"),
        ]

    def test_failed_setup_raises_and_is_tried_again(self):
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, mock_client = _make_executor()
            _set_execute_responses(mock_client, [("error", "no jar"), ""])

            with pytest.raises(RemoteExecutionError, match="no jar"):
                executor.ensure_context_setup("start()")
            executor.ensure_context_setup("start()")

        assert executor._context_setup_done == (("start()", "python"),)

    def test_preparers_run_before_the_query_is_sent(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            _site, "cluster_query_preparers", [lambda sql, ex: calls.append((sql, ex))]
        )
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, _ = _make_executor()
        with patch.object(executor, "_execute", return_value="ROWS:0") as execute:
            executor.run_sql("SELECT 1")

        assert calls == [("SELECT 1", executor)]
        execute.assert_called()

    def test_a_preparer_error_stops_the_query(self, monkeypatch):
        def refuse(sql, executor):
            raise RemoteExecutionError("setup failed")

        monkeypatch.setattr(_site, "cluster_query_preparers", [refuse])
        with patch.dict("sys.modules", _mock_sdk_modules()):
            executor, _ = _make_executor()
        with (
            patch.object(executor, "_execute") as execute,
            pytest.raises(RemoteExecutionError, match="setup failed"),
        ):
            executor.run_sql("SELECT 1")
        execute.assert_not_called()
