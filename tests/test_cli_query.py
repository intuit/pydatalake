"""Tests for pydatalake query CLI command."""

import json
import warnings
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from pydatalake import _site
from pydatalake.cli import main
from pydatalake.exceptions import QueryRefusedError


def _run_main(argv):
    """Run CLI main() with the given argv list.

    Typer always calls sys.exit(0) on success in standalone mode,
    so we swallow that to keep tests clean.
    """
    with patch("sys.argv", ["pydatalake"] + argv):
        try:
            main()
        except SystemExit as exc:
            if exc.code != 0:
                raise


@pytest.fixture
def query_env():
    """Mock DataFetcher, to_pandas, and config for query tests."""
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={
                "databricks": {"cluster_id": "abc-123"},
                "databricks_sql": {
                    "server_hostname": "test.cloud.databricks.com",
                    "http_path": "/sql/1.0/warehouses/test",
                },
            },
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as mock_cls,
        patch("pydatalake.core._dataframe.to_pandas") as mock_to_pandas,
    ):
        fetcher = MagicMock()
        mock_cls.return_value = fetcher
        fetcher.sql.return_value = MagicMock()
        yield mock_cls, fetcher, mock_to_pandas


# ---------------------------------------------------------------------------
# Basic query execution
# ---------------------------------------------------------------------------


def test_query_basic_csv(capsys, query_env):
    mock_cls, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})

    _run_main(["query", "SELECT 1", "--format", "csv"])

    out = capsys.readouterr().out
    assert "a,b" in out
    assert "1,x" in out


# ---------------------------------------------------------------------------
# --file flag reads SQL from file
# ---------------------------------------------------------------------------


def test_query_file_flag(tmp_path, query_env):
    mock_cls, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"col": [42]})

    sql_file = tmp_path / "query.sql"
    sql_file.write_text("SELECT * FROM t")

    _run_main(["query", "-f", str(sql_file)])

    fetcher.sql.assert_called_once_with("SELECT * FROM t", limit=100)


# ---------------------------------------------------------------------------
# --format json
# ---------------------------------------------------------------------------


def test_query_format_json(capsys, query_env):
    _, fetcher, mock_to_pandas = query_env
    fetcher.last_backend_name = "sparkremote"
    fetcher.last_cache_hit = False
    mock_to_pandas.return_value = pd.DataFrame({"x": [1]})

    _run_main(["query", "SELECT 1", "--format", "json"])

    out = capsys.readouterr().out
    envelope = json.loads(out)
    assert envelope["status"] == "SUCCESS"
    assert envelope["columns"] == ["x"]
    assert envelope["rows"] == [{"x": 1}]
    assert envelope["row_count"] == 1
    assert envelope["backend"] == "sparkremote"
    assert "execution_time_ms" in envelope
    assert envelope["cache_hit"] is False


def test_query_format_json_writes_missing_values_as_null(capsys, query_env):
    _, fetcher, mock_to_pandas = query_env
    fetcher.last_backend_name = "athena"
    fetcher.last_cache_hit = False
    mock_to_pandas.return_value = pd.DataFrame({"x": [1.5, float("nan")], "t": [pd.NaT, pd.NaT]})

    _run_main(["query", "SELECT 1", "--format", "json"])

    out = capsys.readouterr().out
    assert "NaN" not in out and "NaT" not in out
    assert json.loads(out)["rows"] == [{"x": 1.5, "t": None}, {"x": None, "t": None}]


def test_query_format_json_with_timestamps(capsys, query_env):
    """Timestamp columns must be serialised to strings, not raise TypeError."""
    _, fetcher, mock_to_pandas = query_env
    fetcher.last_backend_name = "athena"
    fetcher.last_cache_hit = False
    mock_to_pandas.return_value = pd.DataFrame(
        {"load_ts": [pd.Timestamp("2026-02-20 12:00:00")], "val": [42]}
    )

    _run_main(["query", "SELECT 1", "--format", "json"])

    out = capsys.readouterr().out
    envelope = json.loads(out)
    assert envelope["rows"][0]["val"] == 42
    assert "2026-02-20" in envelope["rows"][0]["load_ts"]


# ---------------------------------------------------------------------------
# --format table
# ---------------------------------------------------------------------------


def test_query_format_table(capsys, query_env):
    _, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"col": [10, 20]})

    _run_main(["query", "SELECT 1", "--format", "table"])

    out = capsys.readouterr().out
    assert "col" in out
    assert "10" in out
    assert "20" in out


# ---------------------------------------------------------------------------
# Missing config → error message
# ---------------------------------------------------------------------------


def test_query_missing_config_exits(capsys):
    with patch("pydatalake.cli._internal.helpers.load_config", return_value={}):
        with pytest.raises(SystemExit) as exc:
            _run_main(["query", "SELECT 1", "--backend", "sparkremote"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "cluster_id" in err
    assert "pydatalake config" in err


# ---------------------------------------------------------------------------
# --limit 0 passes None (no limit)
# ---------------------------------------------------------------------------


def test_query_limit_zero_means_no_limit(query_env):
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    _run_main(["query", "SELECT 1", "--limit", "0"])

    fetcher.sql.assert_called_once_with("SELECT 1", limit=None)


# ---------------------------------------------------------------------------
# Both query and --file → error
# ---------------------------------------------------------------------------


def test_query_both_sql_and_file_errors(capsys, tmp_path):
    sql_file = tmp_path / "q.sql"
    sql_file.write_text("SELECT 1")

    with pytest.raises(SystemExit) as exc:
        _run_main(["query", "SELECT 1", "-f", str(sql_file)])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "not both" in err


# ---------------------------------------------------------------------------
# No query and no file → error
# ---------------------------------------------------------------------------


def test_query_no_sql_errors(capsys):
    with pytest.raises(SystemExit) as exc:
        _run_main(["query"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "SQL query" in err


# ---------------------------------------------------------------------------
# Backend error → clean error message on stderr
# ---------------------------------------------------------------------------


def test_query_backend_error_clean_message(capsys):
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={
                "databricks": {"cluster_id": "abc-123"},
                "databricks_sql": {
                    "server_hostname": "test.cloud.databricks.com",
                    "http_path": "/sql/1.0/warehouses/test",
                },
            },
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as MockFetcher,
    ):
        mock_fetcher = MagicMock()
        MockFetcher.return_value = mock_fetcher
        mock_fetcher.sql.side_effect = Exception("table not found: bad_table")

        with pytest.raises(SystemExit) as exc:
            _run_main(["query", "SELECT * FROM bad_table"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "table not found" in err


# ---------------------------------------------------------------------------
# --database and --sql-dialect passed through
# ---------------------------------------------------------------------------


def test_query_passes_database_and_dialect(query_env):
    mock_cls, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    _run_main(["query", "SELECT 1", "--database", "my_db", "--sql-dialect", "trino"])

    mock_cls.assert_called_once_with(
        backend="sqlwarehouse", database="my_db", sql_dialect="trino", fallback_backend=None
    )


# ---------------------------------------------------------------------------
# --backend athena skips cluster_id requirement
# ---------------------------------------------------------------------------


def test_query_backend_athena_skips_cluster_id(capsys):
    config = {"athena": {"aws_account_id": "123456789", "aws_role": "my-role"}}
    with (
        patch("pydatalake.cli._internal.helpers.load_config", return_value=config),
        patch("pydatalake.core._fetcher.DataFetcher") as mock_cls,
        patch("pydatalake.core._dataframe.to_pandas") as mock_to_pandas,
    ):
        fetcher = MagicMock()
        mock_cls.return_value = fetcher
        fetcher.sql.return_value = MagicMock()
        mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

        _run_main(["query", "SELECT 1", "--backend", "athena"])

    mock_cls.assert_called_once_with(backend="athena", database="default", fallback_backend=None)


# ---------------------------------------------------------------------------
# New flags pass through to DataFetcher
# ---------------------------------------------------------------------------


def test_query_athena_flags_pass_through(query_env):
    mock_cls, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    _run_main(
        [
            "query",
            "SELECT 1",
            "--workgroup",
            "my_wg",
            "--aws-profile",
            "my_profile",
            "--region",
            "eu-west-1",
            "--data-source",
            "my_src",
        ]
    )

    mock_cls.assert_called_once_with(
        backend="sqlwarehouse",
        database="default",
        fallback_backend=None,
        workgroup="my_wg",
        aws_profile="my_profile",
        region="eu-west-1",
        data_source="my_src",
    )


# ---------------------------------------------------------------------------
# --backend sqlwarehouse validates config
# ---------------------------------------------------------------------------


def test_query_backend_sqlwarehouse_missing_config(capsys):
    with patch("pydatalake.cli._internal.helpers.load_config", return_value={}):
        with pytest.raises(SystemExit) as exc:
            _run_main(["query", "SELECT 1", "--backend", "sqlwarehouse"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "SQL warehouse not configured" in err


def test_query_backend_sqlwarehouse_with_config(capsys):
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={
                "databricks_sql": {
                    "server_hostname": "test.databricks.com",
                    "http_path": "/sql/1.0/warehouses/wh1",
                }
            },
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as mock_cls,
        patch("pydatalake.core._dataframe.to_pandas") as mock_to_pandas,
    ):
        fetcher = MagicMock()
        mock_cls.return_value = fetcher
        fetcher.sql.return_value = MagicMock()
        mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

        _run_main(["query", "SELECT 1", "--backend", "sqlwarehouse"])

    mock_cls.assert_called_once_with(
        backend="sqlwarehouse", database="default", fallback_backend=None
    )


# ---------------------------------------------------------------------------
# --format auto: TTY → table, pipe → csv
# ---------------------------------------------------------------------------


def test_query_format_auto_tty(capsys, query_env):
    _, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"col": [10, 20]})

    with patch("sys.stdout.isatty", return_value=True):
        _run_main(["query", "SELECT 1"])

    out = capsys.readouterr().out
    # Rich table output contains the column name and values, but NOT csv commas
    assert "col" in out
    assert "10" in out
    assert "2 rows" in out


def test_query_format_auto_pipe(capsys, query_env):
    _, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})

    with patch("sys.stdout.isatty", return_value=False):
        _run_main(["query", "SELECT 1"])

    out = capsys.readouterr().out
    assert "a,b" in out
    assert "1,x" in out


# ---------------------------------------------------------------------------
# Table format: truncation and numeric formatting
# ---------------------------------------------------------------------------


def test_query_table_truncation(capsys, query_env):
    _, _, mock_to_pandas = query_env
    long_val = "x" * 100
    mock_to_pandas.return_value = pd.DataFrame({"text": [long_val]})

    _run_main(["query", "SELECT 1", "--format", "table"])

    out = capsys.readouterr().out
    # Value should be truncated — full string should NOT appear
    assert long_val not in out
    assert "\u2026" in out


def test_query_table_numeric_formatting(capsys, query_env):
    _, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"val": [1.23456789]})

    _run_main(["query", "SELECT 1", "--format", "table"])

    out = capsys.readouterr().out
    assert "1.2346" in out


def test_query_table_caps_columns(capsys, query_env):
    _, _, mock_to_pandas = query_env
    cols = {f"col_{i}": [i] for i in range(12)}
    mock_to_pandas.return_value = pd.DataFrame(cols)

    _run_main(["query", "SELECT 1", "--format", "table"])

    out = capsys.readouterr().out
    # First columns visible, columns beyond cap are hidden
    assert "col_0" in out
    assert "4 more column(s) hidden" in out


# ---------------------------------------------------------------------------
# --format parquet
# ---------------------------------------------------------------------------


def test_query_format_parquet(tmp_path, query_env):
    _, fetcher, _ = query_env
    import pyarrow as pa

    arrow_table = pa.table({"a": [1, 2], "b": ["x", "y"]})
    result_mock = MagicMock()
    result_mock.to_arrow.return_value = arrow_table
    del result_mock.collect  # ensure eager path (no .collect())
    fetcher.sql.return_value = result_mock

    out_path = tmp_path / "out.parquet"
    _run_main(["query", "SELECT 1", "--format", "parquet", "-o", str(out_path)])

    import pyarrow.parquet as pq

    table = pq.read_table(out_path)
    assert table.num_rows == 2
    assert table.column_names == ["a", "b"]


def test_query_format_parquet_missing_output_errors(capsys, query_env):
    with pytest.raises(SystemExit) as exc:
        _run_main(["query", "SELECT 1", "--format", "parquet"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "--output" in err


# ---------------------------------------------------------------------------
# --format gsheet
# ---------------------------------------------------------------------------


def test_query_format_gsheet_prints_url(capsys, query_env):
    _, fetcher, mock_to_pandas = query_env

    with patch("pydatalake.gsheet.to_gsheet", return_value="https://docs.google.com/sheet") as mock:
        _run_main(["query", "SELECT 1", "--format", "gsheet"])

    out = capsys.readouterr().out
    assert out == "https://docs.google.com/sheet\n"
    mock.assert_called_once()
    assert mock.call_args.args[0] is fetcher.sql.return_value
    assert mock.call_args.kwargs["title"].startswith("pydatalake query ")
    mock_to_pandas.assert_not_called()


def test_query_format_gsheet_prints_rich_success(capsys, query_env):
    with patch("pydatalake.gsheet.to_gsheet", return_value="https://docs.google.com/sheet"):
        _run_main(["query", "SELECT 1", "--format", "gsheet"])

    err = capsys.readouterr().err
    assert "Google Sheets" in err
    assert "Google Sheet created" in err
    assert "Raw URL written to stdout" in err


def test_query_format_gsheet_rejects_output_file(capsys, tmp_path, query_env):
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    out_path = tmp_path / "out.txt"
    with pytest.raises(SystemExit) as exc:
        _run_main(["query", "SELECT 1", "--format", "gsheet", "-o", str(out_path)])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "gsheet" in err
    assert "--output" in err
    fetcher.sql.assert_not_called()


def test_query_format_gsheet_time_keeps_url_on_stdout(capsys, query_env):
    _, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    with patch("pydatalake.gsheet.to_gsheet", return_value="https://docs.google.com/sheet"):
        _run_main(["query", "SELECT 1", "--format", "gsheet", "--time"])

    captured = capsys.readouterr()
    assert captured.out == "https://docs.google.com/sheet\n"
    assert "ms" in captured.err


def test_query_format_gsheet_handles_write_errors(capsys, query_env):
    _, fetcher, mock_to_pandas = query_env

    with (
        patch(
            "pydatalake.gsheet.to_gsheet", side_effect=Exception("GoogleAuthError: token expired")
        ),
        pytest.raises(SystemExit) as exc,
    ):
        _run_main(["query", "SELECT 1", "--format", "gsheet"])

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "GoogleAuthError: token expired" in captured.err
    assert "Traceback" not in captured.err
    fetcher.sql.assert_called_once()
    mock_to_pandas.assert_not_called()


def test_table_format_gsheet_delegates_to_query(capsys, query_env):
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    with patch("pydatalake.gsheet.to_gsheet", return_value="https://docs.google.com/sheet"):
        _run_main(["table", "my_schema.my_table", "--format", "gsheet"])

    fetcher.sql.assert_called_once_with("SELECT * FROM my_schema.my_table", limit=10)
    assert capsys.readouterr().out == "https://docs.google.com/sheet\n"


def test_describe_format_gsheet_delegates_to_query(capsys, query_env):
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"col_name": ["id"], "data_type": ["bigint"]})

    with patch("pydatalake.gsheet.to_gsheet", return_value="https://docs.google.com/sheet"):
        _run_main(["describe", "my_schema.my_table", "--format", "gsheet"])

    fetcher.sql.assert_called_once_with("DESCRIBE my_schema.my_table", limit=None)
    assert capsys.readouterr().out == "https://docs.google.com/sheet\n"


def test_q_alias_format_gsheet(capsys, query_env):
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"x": [1]})

    with patch("pydatalake.gsheet.to_gsheet", return_value="https://docs.google.com/sheet"):
        _run_main(["q", "SELECT 1", "--format", "gsheet"])

    fetcher.sql.assert_called_once()
    assert capsys.readouterr().out == "https://docs.google.com/sheet\n"


# ---------------------------------------------------------------------------
# -o / --output flag with csv and json
# ---------------------------------------------------------------------------


def test_query_csv_output_file(tmp_path, query_env):
    _, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1], "b": [2]})

    out_path = tmp_path / "out.csv"
    _run_main(["query", "SELECT 1", "--format", "csv", "-o", str(out_path)])

    content = out_path.read_text()
    assert "a,b" in content
    assert "1,2" in content


def test_query_basic_tsv(capsys, query_env):
    mock_cls, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})

    _run_main(["query", "SELECT 1", "--format", "tsv"])

    out = capsys.readouterr().out
    assert "a\tb" in out
    assert "1\tx" in out


def test_query_tsv_output_file(tmp_path, query_env):
    _, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1], "b": [2]})

    out_path = tmp_path / "out.tsv"
    _run_main(["query", "SELECT 1", "--format", "tsv", "-o", str(out_path)])

    content = out_path.read_text()
    assert "a\tb" in content
    assert "1\t2" in content


def test_query_json_output_file(tmp_path, query_env):
    _, fetcher, mock_to_pandas = query_env
    fetcher.last_backend_name = "sparkremote"
    fetcher.last_cache_hit = False
    mock_to_pandas.return_value = pd.DataFrame({"x": [42]})

    out_path = tmp_path / "out.json"
    _run_main(["query", "SELECT 1", "--format", "json", "-o", str(out_path)])

    envelope = json.loads(out_path.read_text())
    assert envelope["status"] == "SUCCESS"
    assert envelope["rows"] == [{"x": 42}]


def test_query_format_json_error(capsys):
    """--format json outputs a JSON error envelope instead of Rich text."""
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={
                "databricks": {"cluster_id": "abc-123"},
                "databricks_sql": {
                    "server_hostname": "test.cloud.databricks.com",
                    "http_path": "/sql/1.0/warehouses/test",
                },
            },
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as MockFetcher,
    ):
        mock_fetcher = MagicMock()
        MockFetcher.return_value = mock_fetcher
        mock_fetcher.sql.side_effect = Exception("table not found: bad_table")

        with pytest.raises(SystemExit) as exc:
            _run_main(["query", "SELECT * FROM bad_table", "--format", "json"])

    assert exc.value.code == 1
    out = capsys.readouterr().out
    envelope = json.loads(out)
    assert envelope["status"] == "FAILED"
    assert "table not found" in envelope["error"]
    assert envelope["backend"] == "sqlwarehouse"


# ---------------------------------------------------------------------------
# Alias and short-flag tests
# ---------------------------------------------------------------------------


def test_q_alias_works(capsys, query_env):
    """The 'q' hidden alias delegates to 'query'."""
    mock_cls, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"x": [1]})

    _run_main(["q", "SELECT 1", "--format", "csv"])

    out = capsys.readouterr().out
    assert "x" in out
    fetcher.sql.assert_called_once()


def test_short_backend_flag(capsys, query_env):
    """The -b short flag works for --backend."""
    mock_cls, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"x": [1]})

    _run_main(["query", "SELECT 1", "-b", "sqlwarehouse", "--format", "csv"])

    mock_cls.assert_called_once()
    assert mock_cls.call_args.kwargs.get("backend") == "sqlwarehouse"


def test_short_database_flag(capsys, query_env):
    """The -d short flag works for --database."""
    mock_cls, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"x": [1]})

    _run_main(["query", "SELECT 1", "-d", "my_db", "--format", "csv"])

    mock_cls.assert_called_once()
    assert mock_cls.call_args.kwargs.get("database") == "my_db"


# ---------------------------------------------------------------------------
# --time flag
# ---------------------------------------------------------------------------


def test_query_time_flag(capsys, query_env):
    """--time prints elapsed time to stderr."""
    _, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    _run_main(["query", "SELECT 1", "--format", "csv", "--time"])

    err = capsys.readouterr().err
    assert "ms" in err


def test_query_time_not_shown_without_flag(capsys, query_env):
    """Without --time, stderr does not contain the timing line."""
    _, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    _run_main(["query", "SELECT 1", "--format", "csv"])

    err = capsys.readouterr().err
    assert "ms" not in err


def test_query_time_not_shown_for_json(capsys, query_env):
    """--time with --format json does not print to stderr (JSON envelope has it)."""
    _, fetcher, mock_to_pandas = query_env
    fetcher.last_backend_name = "sqlwarehouse"
    fetcher.last_cache_hit = False
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    _run_main(["query", "SELECT 1", "--format", "json", "--time"])

    err = capsys.readouterr().err
    assert "ms" not in err


# ---------------------------------------------------------------------------
# --explain flag
# ---------------------------------------------------------------------------


def test_query_explain_prepends_explain(query_env):
    """--explain prepends EXPLAIN to the SQL sent to the backend."""
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"plan": ["Scan"]})

    _run_main(["query", "SELECT 1", "--explain", "--format", "csv"])

    fetcher.sql.assert_called_once()
    sent_sql = fetcher.sql.call_args[0][0]
    assert sent_sql.startswith("EXPLAIN ")


def test_query_explain_with_parquet_errors(capsys):
    """--explain with --format parquet exits with error."""
    with pytest.raises(SystemExit) as exc:
        _run_main(["query", "SELECT 1", "--explain", "--format", "parquet"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "--explain" in err
    assert "parquet" in err


def test_query_explain_rejects_ddl(capsys):
    """--explain with DDL (DROP TABLE) exits with error before reaching the backend."""
    with pytest.raises(SystemExit) as exc:
        _run_main(["query", "DROP TABLE foo", "--explain", "--format", "csv"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "DDL/DML" in err


def test_query_explain_disables_limit(query_env):
    """--explain forces limit=None so the plan is for the full query."""
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"plan": ["Scan"]})

    _run_main(["query", "SELECT 1", "--explain", "--format", "csv"])

    fetcher.sql.assert_called_once_with("EXPLAIN SELECT 1", limit=None)


# ---------------------------------------------------------------------------
# --timeout flag (sparkremote only)
# ---------------------------------------------------------------------------


def test_query_timeout_forwarded_for_sparkremote(query_env):
    """--timeout with --backend sparkremote forwards timeout_seconds to fetcher.sql."""
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    _run_main(["query", "SELECT 1", "--backend", "sparkremote", "--timeout", "1200"])

    fetcher.sql.assert_called_once_with("SELECT 1", limit=100, timeout_seconds=1200)


def test_query_timeout_rejected_for_non_sparkremote(capsys, query_env):
    """--timeout with a non-sparkremote backend exits with an error before querying."""
    _, fetcher, _ = query_env

    with pytest.raises(SystemExit) as exc:
        _run_main(["query", "SELECT 1", "--backend", "sqlwarehouse", "--timeout", "1200"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "sparkremote" in err
    fetcher.sql.assert_not_called()


def test_query_no_timeout_omits_kwarg(query_env):
    """Without --timeout, fetcher.sql is called without timeout_seconds."""
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    _run_main(["query", "SELECT 1", "--backend", "sparkremote"])

    fetcher.sql.assert_called_once_with("SELECT 1", limit=100)


def test_q_alias_forwards_timeout(query_env):
    """The 'q' alias forwards --timeout through to query()."""
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    _run_main(["q", "SELECT 1", "--backend", "sparkremote", "--timeout", "900"])

    fetcher.sql.assert_called_once_with("SELECT 1", limit=100, timeout_seconds=900)


# ---------------------------------------------------------------------------
# Stdin support (query -)
# ---------------------------------------------------------------------------


def test_query_stdin_dash(query_env):
    """query - reads SQL from stdin."""
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"x": [1]})

    with patch("sys.stdin") as mock_stdin:
        mock_stdin.read.return_value = "SELECT 42"
        _run_main(["query", "-", "--format", "csv"])

    fetcher.sql.assert_called_once_with("SELECT 42", limit=100)


def test_query_stdin_empty_errors(capsys):
    """query - with empty stdin exits with error."""
    with patch("sys.stdin") as mock_stdin:
        mock_stdin.read.return_value = "   "
        with pytest.raises(SystemExit) as exc:
            _run_main(["query", "-"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "no SQL received" in err


# ---------------------------------------------------------------------------
# describe command
# ---------------------------------------------------------------------------


def test_describe_runs_describe_sql(capsys, query_env):
    """describe passes DESCRIBE <table> to fetcher.sql with no limit."""
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame(
        {"col_name": ["id", "name"], "data_type": ["bigint", "string"]}
    )

    _run_main(["describe", "my_schema.my_table", "--format", "csv"])

    fetcher.sql.assert_called_once_with("DESCRIBE my_schema.my_table", limit=None)
    out = capsys.readouterr().out
    assert "col_name" in out


def test_describe_parquet_output(tmp_path, query_env):
    """describe --format parquet -o writes a parquet file."""
    _, fetcher, _ = query_env
    import pyarrow as pa

    arrow_table = pa.table({"col_name": ["id"], "data_type": ["bigint"]})
    result_mock = MagicMock()
    result_mock.to_arrow.return_value = arrow_table
    del result_mock.collect
    fetcher.sql.return_value = result_mock

    out_path = tmp_path / "schema.parquet"
    _run_main(["describe", "my_schema.my_table", "--format", "parquet", "-o", str(out_path)])

    import pyarrow.parquet as pq

    table = pq.read_table(out_path)
    assert table.num_rows == 1
    assert "col_name" in table.column_names


def test_describe_parquet_missing_output_errors(capsys, query_env):
    """describe --format parquet without -o exits with error."""
    with pytest.raises(SystemExit) as exc:
        _run_main(["describe", "my_schema.my_table", "--format", "parquet"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "--output" in err or "-o" in err or "required" in err.lower()


def test_describe_invalid_table_name_errors(capsys):
    """describe rejects table names that aren't schema.table format."""
    with pytest.raises(SystemExit) as exc:
        _run_main(["describe", "not-a-valid-table!"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "invalid table name" in err


def test_query_help_mentions_bigquery():
    """Verify bigquery appears in query --help output."""
    from typer.testing import CliRunner

    from pydatalake.cli import app

    result = CliRunner().invoke(app, ["query", "--help"])
    assert "bigquery" in result.output


def test_refused_query_prints_the_message_as_written(capsys, query_env):
    _, fetcher, _ = query_env
    fetcher.sql.side_effect = QueryRefusedError("Refused: reads db.t [ssn]\n  see [/owners]")

    with pytest.raises(SystemExit):
        _run_main(["query", "SELECT 1", "--format", "csv"])

    err = capsys.readouterr().err
    assert "Refused: reads db.t [ssn]" in err
    assert "see [/owners]" in err


def test_refused_query_json_includes_findings(capsys, query_env):
    _, fetcher, _ = query_env
    fetcher.last_backend_name = "athena"
    fetcher.sql.side_effect = QueryRefusedError(
        "Refused: reads db.t\n  ask the data owner", findings={"db.t": {"ssn"}}
    )

    with pytest.raises(SystemExit):
        _run_main(["query", "SELECT 1", "--format", "json"])

    envelope = json.loads(capsys.readouterr().out)
    assert envelope["error"] == "Refused: reads db.t\n  ask the data owner"
    # A set is not JSON; it is written as text instead of failing the error path.
    assert envelope["findings"] == {"db.t": "{'ssn'}"}


def test_query_prints_only_surfaced_warnings(capsys, query_env, monkeypatch):
    _, fetcher, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"x": [1]})

    class Shown(UserWarning):
        pass

    def sql(*args, **kwargs):
        warnings.warn(Shown("check this"), stacklevel=1)
        warnings.warn(UserWarning("library noise"), stacklevel=1)
        return MagicMock()

    fetcher.sql.side_effect = sql
    monkeypatch.setattr(_site, "surfaced_warnings", [Shown])

    _run_main(["query", "SELECT 1", "--format", "csv"])

    err = capsys.readouterr().err
    assert "Warning: check this" in err
    assert "library noise" not in err
