"""Tests for the cluster resolver."""

import time
from unittest.mock import MagicMock, patch

import pytest

from pydatalake import _site
from pydatalake.dbx._cluster import (
    ClusterInfo,
    ClusterNameError,
    ResolvedCluster,
    _cache,
    _fetch_clusters,
    _start_cluster_background,
    cluster_preference_key,
    pick_running_alternative,
    resolve_cluster,
    resolve_cluster_id_by_name,
    to_cluster_info,
)


class TestClusterDataTypes:
    def test_cluster_info_is_frozen(self):
        info = ClusterInfo(cluster_id="abc", name="My Cluster", state="RUNNING")
        assert info.cluster_id == "abc"
        assert info.name == "My Cluster"
        assert info.state == "RUNNING"
        with pytest.raises(AttributeError):
            info.cluster_id = "mutated"  # type: ignore[misc]

    def test_resolved_cluster_fields(self):
        result = ResolvedCluster(
            cluster_id="abc",
            name="My Cluster",
            was_redirected=False,
            original_name="My Cluster",
            original_state="RUNNING",
        )
        assert result.cluster_id == "abc"
        assert result.name == "My Cluster"
        assert result.was_redirected is False
        assert result.original_name == "My Cluster"
        assert result.original_state == "RUNNING"


class TestClusterPreference:
    def test_running_first_then_name(self):
        clusters = [
            ClusterInfo("1", "beta", "RUNNING"),
            ClusterInfo("2", "Alpha", "TERMINATED"),
            ClusterInfo("3", "alpha", "RUNNING"),
        ]
        ordered = sorted(clusters, key=cluster_preference_key)
        assert [c.cluster_id for c in ordered] == ["3", "1", "2"]

    def test_pick_running_alternative_skips_excluded_and_stopped(self):
        clusters = [
            ClusterInfo("1", "alpha", "RUNNING"),
            ClusterInfo("2", "beta", "TERMINATED"),
            ClusterInfo("3", "gamma", "RUNNING"),
        ]
        assert pick_running_alternative(clusters, clusters[0]).cluster_id == "3"
        assert pick_running_alternative(clusters[:2], clusters[0]) is None

    def test_site_rank_orders_clusters_and_blocks_a_worse_alternative(self, monkeypatch):
        monkeypatch.setattr(
            _site, "cluster_rank", lambda c: 0 if c.data_security_mode == "USER_ISOLATION" else 1
        )
        legacy = ClusterInfo("1", "alpha", "RUNNING", "LEGACY_SINGLE_USER")
        modern = ClusterInfo("2", "beta", "RUNNING", "USER_ISOLATION")
        stopped = ClusterInfo("3", "gamma", "TERMINATED", "USER_ISOLATION")

        assert sorted([legacy, modern], key=cluster_preference_key) == [modern, legacy]
        # A legacy primary may move to a better-ranked cluster, never the reverse.
        assert pick_running_alternative([legacy, modern], legacy) is modern
        assert pick_running_alternative([legacy, stopped], stopped) is None

    def test_to_cluster_info_reads_the_security_mode(self):
        sdk_cluster = MagicMock(cluster_id="1", cluster_name="alpha")
        sdk_cluster.state.value = "RUNNING"
        sdk_cluster.data_security_mode.value = "USER_ISOLATION"
        assert to_cluster_info(sdk_cluster) == ClusterInfo(
            "1", "alpha", "RUNNING", "USER_ISOLATION"
        )


class TestFetchClusters:
    def setup_method(self):
        _cache.clear()

    def _make_sdk_cluster(
        self, cluster_id: str, name: str, state: str, source: str = "UI"
    ) -> MagicMock:
        c = MagicMock()
        c.cluster_id = cluster_id
        c.cluster_name = name
        c.state.value = state
        c.cluster_source.value = source
        return c

    def test_fetches_from_sdk_and_caches(self):
        mock_sdk = MagicMock()
        c1 = self._make_sdk_cluster("id1", "Alpha", "RUNNING")
        c2 = self._make_sdk_cluster("id2", "Beta", "TERMINATED")
        mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = [c1, c2]

        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            result = _fetch_clusters(None, "profile1")

        assert len(result) == 2
        assert result[0] == ClusterInfo(cluster_id="id1", name="Alpha", state="RUNNING")
        assert result[1] == ClusterInfo(cluster_id="id2", name="Beta", state="TERMINATED")
        # Second call uses cache
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            result2 = _fetch_clusters(None, "profile1")
        assert result2 == result
        assert mock_sdk.WorkspaceClient.return_value.clusters.list.call_count == 1

    def test_cache_expires_after_ttl(self):
        mock_sdk = MagicMock()
        c1 = self._make_sdk_cluster("id1", "Alpha", "RUNNING")
        mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = [c1]

        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _fetch_clusters(None, "prof")

        # Expire the cache by backdating fetched_at
        key = ("", "prof")
        _cache[key].fetched_at = time.monotonic() - 700  # 700s > 600s TTL

        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _fetch_clusters(None, "prof")

        assert mock_sdk.WorkspaceClient.return_value.clusters.list.call_count == 2

    def test_sdk_import_failure_returns_empty(self):
        with patch.dict("sys.modules", {"databricks.sdk": None}):
            result = _fetch_clusters(None, "prof")
        assert result == []

    def test_api_error_returns_empty(self):
        mock_sdk = MagicMock()
        mock_sdk.WorkspaceClient.return_value.clusters.list.side_effect = RuntimeError(
            "network error"
        )
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            result = _fetch_clusters(None, "prof")
        assert result == []

    def test_filters_out_job_clusters(self):
        mock_sdk = MagicMock()
        c_ui = self._make_sdk_cluster("id1", "Interactive", "RUNNING", source="UI")
        c_job = self._make_sdk_cluster("id2", "Job Cluster", "RUNNING", source="JOB")
        c_api = self._make_sdk_cluster("id3", "API Cluster", "RUNNING", source="API")
        c_pipe = self._make_sdk_cluster("id4", "Pipeline", "RUNNING", source="PIPELINE")
        mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = [
            c_ui,
            c_job,
            c_api,
            c_pipe,
        ]

        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            result = _fetch_clusters(None, "prof")

        assert len(result) == 2
        assert {c.cluster_id for c in result} == {"id1", "id3"}

    def test_profile_takes_precedence_over_host(self):
        mock_sdk = MagicMock()
        mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = []

        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _fetch_clusters("https://my.host.com", "prof")

        mock_sdk.WorkspaceClient.assert_called_once_with(profile="prof")

    def test_host_without_https_prefix(self):
        mock_sdk = MagicMock()
        mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = []

        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _fetch_clusters("my.host.com", None)

        mock_sdk.WorkspaceClient.assert_called_once_with(host="https://my.host.com")


class TestResolveCluster:
    def setup_method(self):
        _cache.clear()

    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_configured_cluster_running(self, mock_fetch):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Alpha", state="RUNNING"),
            ClusterInfo(cluster_id="c2", name="Beta", state="TERMINATED"),
        ]
        result = resolve_cluster("c1", profile="prof")

        assert result.cluster_id == "c1"
        assert result.name == "Alpha"
        assert result.was_redirected is False
        assert result.original_name == "Alpha"
        assert result.original_state == "RUNNING"

    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_fallback_to_running_cluster_alphabetical(self, mock_fetch):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Main", state="RESIZING"),
            ClusterInfo(cluster_id="c2", name="beta-cluster", state="RUNNING"),
            ClusterInfo(cluster_id="c3", name="Alpha", state="RUNNING"),
        ]
        result = resolve_cluster("c1", profile="prof")

        # "Alpha" < "beta-cluster" case-insensitively
        assert result.cluster_id == "c3"
        assert result.name == "Alpha"
        assert result.was_redirected is True
        assert result.original_name == "Main"
        assert result.original_state == "RESIZING"

    @patch("pydatalake.dbx._cluster._start_cluster_background")
    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_explicit_cluster_not_redirected(self, mock_fetch, mock_start):
        """An explicitly-named cluster is honored even when stopped — no swap."""
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Main", state="TERMINATED"),
            ClusterInfo(cluster_id="c3", name="Alpha", state="RUNNING"),
        ]
        result = resolve_cluster("c1", profile="prof", explicit=True)

        # Stays on the requested cluster despite a RUNNING alternative existing.
        assert result.cluster_id == "c1"
        assert result.name == "Main"
        assert result.was_redirected is False
        assert result.original_state == "TERMINATED"
        # resolve_cluster does not start it; connect() owns that.
        mock_start.assert_not_called()

    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_explicit_running_cluster_passthrough(self, mock_fetch):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Main", state="RUNNING"),
            ClusterInfo(cluster_id="c3", name="Alpha", state="RUNNING"),
        ]
        result = resolve_cluster("c1", profile="prof", explicit=True)

        assert result.cluster_id == "c1"
        assert result.was_redirected is False

    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_no_running_alternatives_returns_original(self, mock_fetch):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Main", state="TERMINATED"),
            ClusterInfo(cluster_id="c2", name="Beta", state="TERMINATING"),
        ]
        result = resolve_cluster("c1", profile="prof")

        assert result.cluster_id == "c1"
        assert result.name == "Main"
        assert result.was_redirected is False
        assert result.original_state == "TERMINATED"

    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_cluster_not_found_returns_passthrough(self, mock_fetch):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c2", name="Beta", state="RUNNING"),
        ]
        result = resolve_cluster("deleted-cluster", profile="prof")

        assert result.cluster_id == "deleted-cluster"
        assert result.name == "unknown"
        assert result.was_redirected is False
        assert result.original_name == "unknown"

    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_empty_cluster_list_returns_passthrough(self, mock_fetch):
        mock_fetch.return_value = []
        result = resolve_cluster("c1", profile="prof")

        assert result.cluster_id == "c1"
        assert result.name == "unknown"
        assert result.was_redirected is False


class TestResolveClusterIdByName:
    def setup_method(self):
        _cache.clear()

    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_unique_name_resolves(self, mock_fetch):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Alpha", state="RUNNING"),
            ClusterInfo(cluster_id="c2", name="Beta", state="TERMINATED"),
        ]
        assert resolve_cluster_id_by_name("Beta", profile="prof") == "c2"

    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_no_match_raises_with_available_names(self, mock_fetch):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Alpha", state="RUNNING"),
        ]
        with pytest.raises(ClusterNameError, match="Alpha"):
            resolve_cluster_id_by_name("Missing", profile="prof")

    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_duplicate_names_prefers_running(self, mock_fetch):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Shared", state="TERMINATED"),
            ClusterInfo(cluster_id="c2", name="Shared", state="RUNNING"),
        ]
        assert resolve_cluster_id_by_name("Shared", profile="prof") == "c2"

    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_ambiguous_running_raises(self, mock_fetch):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Shared", state="RUNNING"),
            ClusterInfo(cluster_id="c2", name="Shared", state="RUNNING"),
        ]
        with pytest.raises(ClusterNameError, match="ambiguous"):
            resolve_cluster_id_by_name("Shared", profile="prof")


class TestBackgroundClusterStart:
    def setup_method(self):
        _cache.clear()

    @patch("pydatalake.dbx._cluster._start_cluster_background")
    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_background_start_called_on_redirect_from_terminated(self, mock_fetch, mock_start):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Main", state="TERMINATED"),
            ClusterInfo(cluster_id="c2", name="Alpha", state="RUNNING"),
        ]
        resolve_cluster("c1", profile="prof")

        mock_start.assert_called_once_with("c1", None, "prof")

    @patch("pydatalake.dbx._cluster._start_cluster_background")
    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_background_start_not_called_when_resizing(self, mock_fetch, mock_start):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Main", state="RESIZING"),
            ClusterInfo(cluster_id="c2", name="Alpha", state="RUNNING"),
        ]
        resolve_cluster("c1", profile="prof")

        mock_start.assert_not_called()

    @patch("pydatalake.dbx._cluster._start_cluster_background")
    @patch("pydatalake.dbx._cluster._fetch_clusters")
    def test_background_start_not_called_when_no_redirect(self, mock_fetch, mock_start):
        mock_fetch.return_value = [
            ClusterInfo(cluster_id="c1", name="Main", state="RUNNING"),
        ]
        resolve_cluster("c1", profile="prof")

        mock_start.assert_not_called()

    def test_start_cluster_background_fires_sdk_call(self):
        mock_sdk = MagicMock()
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            t = _start_cluster_background("c1", None, "prof")
            t.join(timeout=5)

        mock_sdk.WorkspaceClient.return_value.clusters.start.assert_called_once_with(
            cluster_id="c1"
        )

    def test_start_cluster_background_swallows_errors(self):
        mock_sdk = MagicMock()
        mock_sdk.WorkspaceClient.return_value.clusters.start.side_effect = RuntimeError(
            "start failed"
        )
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            t = _start_cluster_background("c1", None, "prof")
            t.join(timeout=5)
        # No exception raised — error was swallowed

    def test_start_cluster_background_handles_missing_sdk(self):
        with patch.dict("sys.modules", {"databricks.sdk": None}):
            t = _start_cluster_background("c1", None, "prof")
            t.join(timeout=5)
        # No exception raised — import error was swallowed
