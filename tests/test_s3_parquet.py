"""Tests for the raw S3 parquet read path."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import narwhals as nw
import pyarrow as pa
import pytest

from pydatalake.core._s3_parquet import read_parquet_s3


def _make_mocks(arrow_table: pa.Table | None = None):
    """Build (boto3_session_patch_target, conn) test doubles.

    Returns a fully-wired mocked DuckDB connection whose ``execute().to_arrow_table()``
    returns *arrow_table* (a small default if not supplied), plus a mock session
    that ``open_duckdb_s3_connection`` will use.
    """
    if arrow_table is None:
        arrow_table = pa.table({"col1": [1, 2], "col2": ["a", "b"]})

    conn = MagicMock()
    conn.execute.return_value.to_arrow_table.return_value = arrow_table

    session = MagicMock()
    return session, conn


class TestReadParquetS3:
    def test_rejects_non_s3_uri(self):
        with pytest.raises(ValueError, match="s3://"):
            read_parquet_s3("/local/path/file.parquet")

    @patch("pydatalake.core._s3_parquet.open_duckdb_s3_connection")
    @patch("boto3.Session")
    def test_default_query_shape(self, mock_session_cls, mock_open_conn):
        session, conn = _make_mocks()
        mock_session_cls.return_value = session
        mock_open_conn.return_value = conn

        df = read_parquet_s3("s3://bucket/path/file.parquet")

        assert isinstance(df, nw.DataFrame)
        sql, params = conn.execute.call_args[0]
        assert "SELECT *" in sql
        assert "read_parquet(?, union_by_name=true)" in sql
        assert "WHERE" not in sql.upper()
        assert "LIMIT 10000" in sql
        assert params == ["s3://bucket/path/file.parquet"]
        conn.close.assert_called_once()

    @patch("pydatalake.core._s3_parquet.open_duckdb_s3_connection")
    @patch("boto3.Session")
    def test_columns_projection(self, mock_session_cls, mock_open_conn):
        session, conn = _make_mocks()
        mock_session_cls.return_value = session
        mock_open_conn.return_value = conn

        read_parquet_s3(
            "s3://bucket/path/*.parquet",
            columns=["col1", "col2"],
        )

        sql = conn.execute.call_args[0][0]
        assert "SELECT col1, col2" in sql

    @patch("pydatalake.core._s3_parquet.open_duckdb_s3_connection")
    @patch("boto3.Session")
    def test_where_and_limit(self, mock_session_cls, mock_open_conn):
        session, conn = _make_mocks()
        mock_session_cls.return_value = session
        mock_open_conn.return_value = conn

        read_parquet_s3(
            "s3://bucket/path/*.parquet",
            where="col1 > 5",
            limit=50,
        )

        sql = conn.execute.call_args[0][0]
        assert "WHERE col1 > 5" in sql
        assert sql.rstrip().endswith("LIMIT 50")

    @patch("pydatalake.core._s3_parquet.open_duckdb_s3_connection")
    @patch("boto3.Session")
    def test_limit_none_omits_limit(self, mock_session_cls, mock_open_conn):
        session, conn = _make_mocks()
        mock_session_cls.return_value = session
        mock_open_conn.return_value = conn

        read_parquet_s3("s3://bucket/path/*.parquet", limit=None)

        sql = conn.execute.call_args[0][0]
        assert "LIMIT" not in sql.upper()

    @patch("pydatalake.core._s3_parquet.open_duckdb_s3_connection")
    @patch("boto3.Session")
    def test_passes_aws_profile_and_region(self, mock_session_cls, mock_open_conn):
        session, conn = _make_mocks()
        mock_session_cls.return_value = session
        mock_open_conn.return_value = conn

        read_parquet_s3(
            "s3://bucket/file.parquet",
            aws_profile="myprofile",
            region="us-east-1",
        )

        mock_session_cls.assert_called_once_with(
            profile_name="myprofile",
            region_name="us-east-1",
        )
        # session and region are forwarded to the connection helper
        args, kwargs = mock_open_conn.call_args
        assert args[0] is session
        assert args[1] == "us-east-1"


class TestTopLevelExport:
    """Verify the functional API is exposed at the package root."""

    def test_read_parquet_importable_from_pydatalake(self):
        import pydatalake

        assert pydatalake.read_parquet is read_parquet_s3
        assert "read_parquet" in pydatalake.__all__


class TestOpenDuckDBS3Connection:
    """Verify the connection helper installs httpfs and creates the secret."""

    def test_builds_connection_with_httpfs_and_secret(self):
        from pydatalake.backends import _duckdb_conn as conn_mod

        mock_conn = MagicMock()
        mock_duckdb = MagicMock()
        mock_duckdb.connect.return_value = mock_conn

        creds = MagicMock()
        creds.get_frozen_credentials.return_value = MagicMock(
            access_key="AKIA", secret_key="SECRET", token="TOKEN"
        )
        session = MagicMock()
        session.get_credentials.return_value = creds

        with patch.object(conn_mod, "duckdb", mock_duckdb):
            result = conn_mod.open_duckdb_s3_connection(session, "us-west-2")

        assert result is mock_conn
        mock_conn.install_extension.assert_called_with("httpfs")
        mock_conn.load_extension.assert_called_with("httpfs")
        # CREATE SECRET was issued
        secret_sql = mock_conn.execute.call_args_list[-1][0][0]
        assert "CREATE SECRET" in secret_sql
        assert "us-west-2" in secret_sql

    def test_raises_when_no_credentials(self):
        from pydatalake.backends import _duckdb_conn as conn_mod

        mock_conn = MagicMock()
        mock_duckdb = MagicMock()
        mock_duckdb.connect.return_value = mock_conn

        session = MagicMock()
        session.get_credentials.return_value = None

        with patch.object(conn_mod, "duckdb", mock_duckdb):
            with pytest.raises(RuntimeError, match="No AWS credentials"):
                conn_mod.open_duckdb_s3_connection(session, "us-west-2")
