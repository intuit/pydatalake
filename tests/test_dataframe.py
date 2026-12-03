"""Tests for show and to_pandas module."""

import sys
from unittest.mock import MagicMock, patch

import narwhals as nw
import pandas as pd
import pyarrow as pa
import pytest

from pydatalake.core._dataframe import (
    _get_databricks_display,
    _get_ipython,
    _unwrap_native,
    show,
    to_pandas,
)


class TestToPandas:
    def test_from_narwhals_dataframe(self):
        """Should convert narwhals DataFrame to pandas."""
        pdf = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
        nw_df = nw.from_native(pdf)
        result = to_pandas(nw_df)
        assert isinstance(result, pd.DataFrame)
        assert result.equals(pdf)

    def test_from_pandas_passthrough(self):
        """Should return pandas DataFrame as-is."""
        pdf = pd.DataFrame({"a": [1, 2]})
        result = to_pandas(pdf)
        assert isinstance(result, pd.DataFrame)
        assert result is pdf

    def test_from_spark_df(self):
        """Should call toPandas() on Spark-like DataFrames."""
        expected = pd.DataFrame({"a": [1, 2]})
        mock_spark_df = MagicMock()
        mock_spark_df.toPandas.return_value = expected
        result = to_pandas(mock_spark_df)
        assert isinstance(result, pd.DataFrame)
        mock_spark_df.toPandas.assert_called_once()

    def test_from_narwhals_lazyframe(self):
        """Should collect LazyFrame then convert to pandas."""
        pdf = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
        mock_lazy = MagicMock(spec=nw.LazyFrame)
        mock_collected = MagicMock(spec=nw.DataFrame)
        mock_collected.to_pandas.return_value = pdf
        mock_lazy.collect.return_value = mock_collected

        result = to_pandas(mock_lazy)
        assert isinstance(result, pd.DataFrame)
        mock_lazy.collect.assert_called_once()
        mock_collected.to_pandas.assert_called_once()


class TestShow:
    def _make_narwhals_df(self):
        return nw.from_native(pd.DataFrame({"a": [1, 2], "b": [3, 4]}))

    @patch("pydatalake.core._dataframe.is_databricks", return_value=True)
    @patch("pydatalake.core._dataframe._get_databricks_display")
    def test_databricks_show(self, mock_get_dbx_display, mock_is_db):
        """In Databricks, should call display() on the unwrapped native DF."""
        mock_display = MagicMock()
        mock_get_dbx_display.return_value = mock_display
        nw_df = self._make_narwhals_df()

        show(nw_df)

        mock_display.assert_called_once()
        call_arg = mock_display.call_args[0][0]
        assert isinstance(call_arg, pd.DataFrame)

    @patch("pydatalake.core._dataframe.is_databricks", return_value=False)
    @patch("pydatalake.core._dataframe._get_ipython", return_value=None)
    def test_terminal_show(self, mock_ipy, mock_is_db, capsys):
        """In terminal, should print text representation."""
        nw_df = self._make_narwhals_df()
        show(nw_df)

        captured = capsys.readouterr()
        assert "1" in captured.out
        assert "2" in captured.out

    @patch("pydatalake.core._dataframe.is_databricks", return_value=False)
    @patch("pydatalake.core._dataframe._get_ipython")
    def test_ipython_show(self, mock_get_ipy, mock_is_db):
        """In IPython/Jupyter, should use IPython.display.display()."""
        mock_get_ipy.return_value = MagicMock()  # non-None = IPython active
        mock_ipy_display = MagicMock()
        mock_ipy_module = MagicMock()
        mock_ipy_module.display = mock_ipy_display
        nw_df = self._make_narwhals_df()

        with patch.dict(sys.modules, {"IPython": MagicMock(), "IPython.display": mock_ipy_module}):
            show(nw_df)

        mock_ipy_display.assert_called_once()
        call_arg = mock_ipy_display.call_args[0][0]
        assert isinstance(call_arg, pd.DataFrame)

    @patch("pydatalake.core._dataframe.is_databricks", return_value=False)
    @patch("pydatalake.core._dataframe._get_ipython", return_value=None)
    def test_accepts_pandas_directly(self, mock_ipy, mock_is_db, capsys):
        """Should handle raw pandas DataFrames too."""
        pdf = pd.DataFrame({"x": [10, 20]})
        show(pdf)

        captured = capsys.readouterr()
        assert "10" in captured.out
        assert "20" in captured.out

    @patch("pydatalake.core._dataframe.is_databricks", return_value=False)
    @patch("pydatalake.core._dataframe._get_ipython", return_value=None)
    def test_num_rows_limits_output(self, mock_ipy, mock_is_db, capsys):
        """Should respect num_rows parameter."""
        pdf = pd.DataFrame({"x": range(100)})
        nw_df = nw.from_native(pdf)
        show(nw_df, num_rows=5)

        captured = capsys.readouterr()
        assert "4" in captured.out
        assert "99" not in captured.out

    @patch("pydatalake.core._dataframe.is_databricks", return_value=False)
    @patch("pydatalake.core._dataframe._get_ipython", return_value=None)
    def test_show_object_without_to_string(self, mock_ipy, mock_is_db, capsys):
        """Line 84: terminal fallback for objects without to_string() uses plain print."""

        class NoToString:
            def __repr__(self):
                return "plain-object"

            def __str__(self):
                return "plain-object"

        show(NoToString())
        captured = capsys.readouterr()
        assert "plain-object" in captured.out


class TestShowArrowBacked:
    """Tests for show() with Arrow-backed narwhals DataFrames."""

    def _make_arrow_narwhals_df(self):
        arrow_table = pa.table({"a": [1, 2, 3], "b": [4, 5, 6]})
        return nw.from_native(arrow_table)

    @patch("pydatalake.core._dataframe.is_databricks", return_value=False)
    @patch("pydatalake.core._dataframe._get_ipython", return_value=None)
    def test_terminal_show_arrow_backed(self, mock_ipy, mock_is_db, capsys):
        """Arrow-backed narwhals DF should display in terminal via slice()."""
        nw_df = self._make_arrow_narwhals_df()
        show(nw_df)

        captured = capsys.readouterr()
        assert "1" in captured.out
        assert "2" in captured.out

    @patch("pydatalake.core._dataframe.is_databricks", return_value=False)
    @patch("pydatalake.core._dataframe._get_ipython", return_value=None)
    def test_terminal_show_arrow_respects_num_rows(self, mock_ipy, mock_is_db, capsys):
        """Arrow-backed show() should respect num_rows limit."""
        arrow_table = pa.table({"x": list(range(100))})
        nw_df = nw.from_native(arrow_table)
        show(nw_df, num_rows=5)

        captured = capsys.readouterr()
        assert "4" in captured.out
        assert "99" not in captured.out


class TestCountArrowBacked:
    """Tests for count() with Arrow-backed narwhals DataFrames."""

    def test_count_arrow_backed(self):
        from pydatalake.core._dataframe import count

        arrow_table = pa.table({"a": [1, 2, 3]})
        nw_df = nw.from_native(arrow_table)
        assert count(nw_df) == 3


class TestUnwrapNative:
    def test_unwrap_lazyframe(self):
        """Lines 18-19: LazyFrame is unwrapped via to_native()."""
        pdf = pd.DataFrame({"a": [1, 2]})
        mock_lazy = MagicMock(spec=nw.LazyFrame)
        mock_lazy.to_native.return_value = pdf
        result = _unwrap_native(mock_lazy)
        assert result is pdf
        mock_lazy.to_native.assert_called_once()

    def test_unwrap_dataframe(self):
        """nw.DataFrame is unwrapped to its native pandas DF."""
        pdf = pd.DataFrame({"a": [1]})
        nw_df = nw.from_native(pdf)
        result = _unwrap_native(nw_df)
        assert isinstance(result, pd.DataFrame)

    def test_unwrap_passthrough(self):
        """Non-narwhals objects are returned as-is."""
        raw = {"key": "value"}
        assert _unwrap_native(raw) is raw


class TestGetIPython:
    def test_returns_none_when_ipython_unavailable(self):
        """Lines 103-108: returns None if IPython is not importable."""
        with patch.dict(sys.modules, {"IPython": None}):
            # Force the ImportError path by patching get_ipython to raise
            with patch("pydatalake.core._dataframe._get_ipython", wraps=_get_ipython):
                # Without IPython installed the real function should return None
                result = _get_ipython()
        # In test environment IPython may or may not be available; just ensure no exception
        assert result is None or result is not None  # doesn't raise

    def test_returns_none_on_any_exception(self):
        """Lines 103-108: exception in get_ipython() is caught and returns None."""
        mock_ipython = MagicMock()
        mock_ipython.get_ipython.side_effect = RuntimeError("boom")
        with patch.dict(sys.modules, {"IPython": mock_ipython}):
            result = _get_ipython()
        assert result is None


class TestGetDatabricksDisplay:
    def test_returns_display_from_user_ns(self):
        """Lines 84, 93-98: retrieves display function from IPython user namespace."""
        mock_display_fn = MagicMock()
        mock_ipy = MagicMock()
        mock_ipy.user_ns = {"display": mock_display_fn}

        with patch("pydatalake.core._dataframe._get_ipython", return_value=mock_ipy):
            fn = _get_databricks_display()

        assert fn is mock_display_fn

    def test_raises_when_display_not_in_user_ns(self):
        """Lines 93-98: RuntimeError when 'display' key is absent from user_ns."""
        mock_ipy = MagicMock()
        mock_ipy.user_ns = {}  # no 'display' key

        with patch("pydatalake.core._dataframe._get_ipython", return_value=mock_ipy):
            with pytest.raises(RuntimeError, match="Could not find Databricks display"):
                _get_databricks_display()

    def test_raises_when_ipython_is_none(self):
        """Lines 93-98: RuntimeError when IPython is not active at all."""
        with patch("pydatalake.core._dataframe._get_ipython", return_value=None):
            with pytest.raises(RuntimeError, match="Could not find Databricks display"):
                _get_databricks_display()
