"""Tests for pydatalake.compat — cross-environment PySpark compatibility."""

from unittest.mock import MagicMock, patch

import narwhals as nw
import pandas as pd

from pydatalake.compat import (
    Broadcast,
    _PortableUDFWrapper,
    portable_apply,
    portable_udf,
)

# ---------------------------------------------------------------------------
# Broadcast
# ---------------------------------------------------------------------------


class TestBroadcast:
    def test_local_value_returns_object(self):
        obj = {"key": "value"}
        bc = Broadcast(obj)
        assert bc.value is obj

    def test_local_value_with_model(self):
        model = MagicMock()
        model.predict.return_value = [1, 2, 3]
        bc = Broadcast(model)
        assert bc.value is model
        assert bc.value.predict.return_value == [1, 2, 3]

    def test_spark_context_path(self):
        mock_sc = MagicMock()
        mock_bc = MagicMock()
        mock_bc.value = "broadcast_value"
        mock_sc.broadcast.return_value = mock_bc

        bc = Broadcast("original", spark_context=mock_sc)
        mock_sc.broadcast.assert_called_once_with("original")
        assert bc.value == "broadcast_value"


# ---------------------------------------------------------------------------
# portable_udf
# ---------------------------------------------------------------------------


class TestPortableUdf:
    def test_local_returns_callable_wrapper(self):
        @portable_udf("int")
        def add_one(col: pd.Series) -> pd.Series:
            return col + 1

        assert isinstance(add_one, _PortableUDFWrapper)

    def test_local_callable_works(self):
        @portable_udf("int")
        def double(col: pd.Series) -> pd.Series:
            return col * 2

        result = double(pd.Series([1, 2, 3]))
        assert list(result) == [2, 4, 6]

    def test_local_multi_column(self):
        @portable_udf("struct<sum: float>")
        def add_cols(a: pd.Series, b: pd.Series) -> pd.DataFrame:
            return pd.DataFrame({"sum": a + b})

        result = add_cols(pd.Series([1.0, 2.0]), pd.Series([3.0, 4.0]))
        assert list(result["sum"]) == [4.0, 6.0]

    @patch("pydatalake.compat.is_databricks", return_value=True)
    def test_databricks_wraps_with_pandas_udf(self, mock_is_db):
        mock_pandas_udf = MagicMock()
        mock_pandas_udf.return_value = lambda f: f  # passthrough

        with patch.dict("sys.modules", {"pyspark": MagicMock(), "pyspark.sql": MagicMock()}):
            with patch("pydatalake.compat.is_databricks", return_value=True):
                # Re-import to pick up the mock
                from pyspark.sql import functions as F

                F.pandas_udf = mock_pandas_udf

                @portable_udf("int")
                def dummy(col):
                    return col

                mock_pandas_udf.assert_called_once_with("int")


# ---------------------------------------------------------------------------
# portable_apply
# ---------------------------------------------------------------------------


class TestPortableApply:
    def test_local_apply_with_index_cols(self):
        df = pd.DataFrame({"id": [1, 2, 3], "val": [10.0, 20.0, 30.0]})

        @portable_udf("struct<doubled: float>")
        def double_val(val_col: pd.Series) -> pd.DataFrame:
            return pd.DataFrame({"doubled": val_col * 2})

        result = portable_apply(
            df,
            double_val,
            input_cols=["val"],
            output_alias="result",
            index_cols=["id"],
        )

        assert isinstance(result, nw.DataFrame)
        pdf = result.to_pandas()
        assert list(pdf.columns) == ["id", "result"]
        assert len(pdf) == 3

    def test_local_apply_without_index_cols(self):
        df = pd.DataFrame({"a": [1.0, 2.0], "b": [3.0, 4.0]})

        @portable_udf("struct<total: float>")
        def add(a: pd.Series, b: pd.Series) -> pd.DataFrame:
            return pd.DataFrame({"total": a + b})

        result = portable_apply(
            df,
            add,
            input_cols=["a", "b"],
            output_alias="sums",
        )

        assert isinstance(result, nw.DataFrame)
        pdf = result.to_pandas()
        assert list(pdf.columns) == ["sums"]
        assert len(pdf) == 2

    def test_local_apply_with_narwhals_input(self):
        pdf = pd.DataFrame({"x": [1.0, 2.0, 3.0]})
        nw_df = nw.from_native(pdf)

        @portable_udf("struct<squared: float>")
        def square(x: pd.Series) -> pd.DataFrame:
            return pd.DataFrame({"squared": x**2})

        result = portable_apply(
            nw_df,
            square,
            input_cols=["x"],
            output_alias="result",
            index_cols=["x"],
        )

        assert isinstance(result, nw.DataFrame)
        pdf_out = result.to_pandas()
        assert list(pdf_out["x"]) == [1.0, 2.0, 3.0]
