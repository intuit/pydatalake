"""Tests for DataWriter."""

from unittest.mock import MagicMock

import pandas as pd
import pytest

from pydatalake import DataWriter as DataWriterPublic
from pydatalake.backends.base import Backend
from pydatalake.core._writer import DataWriter


def _make_mock_backend(is_spark: bool = False):
    backend = MagicMock(spec=Backend)
    backend.target_dialect = "spark" if is_spark else "trino"
    return backend


class TestDataWriterDelegation:
    """DataWriter resolves the table name and delegates to backend.write()."""

    def test_delegates_to_backend_write(self):
        backend = _make_mock_backend()
        writer = DataWriter(schema="analytics", backend=backend)
        df = pd.DataFrame({"a": [1]})

        writer.write(df, "my_table")

        backend.write.assert_called_once_with(
            df,
            "analytics.my_table",
            mode="overwrite",
            location=None,
            partition_by=None,
            drop_partition=None,
        )

    def test_schema_prefix_applied(self):
        backend = _make_mock_backend()
        writer = DataWriter(schema="analytics", backend=backend)
        df = pd.DataFrame({"a": [1]})

        writer.write(df, "my_table")

        args, kwargs = backend.write.call_args
        assert args[1] == "analytics.my_table"

    def test_table_name_with_dot_used_as_is(self):
        backend = _make_mock_backend()
        writer = DataWriter(schema="analytics", backend=backend)
        df = pd.DataFrame({"a": [1]})

        writer.write(df, "other_schema.my_table")

        args, kwargs = backend.write.call_args
        assert args[1] == "other_schema.my_table"

    def test_kwargs_passed_through(self):
        backend = _make_mock_backend()
        writer = DataWriter(schema="analytics", backend=backend)
        df = pd.DataFrame({"a": [1]})

        writer.write(
            df,
            "my_table",
            mode="append",
            location="s3://bucket/path",
            partition_by=["partition_date"],
            drop_partition={"partition_date": "2024-01-01"},
        )

        _, kwargs = backend.write.call_args
        assert kwargs["mode"] == "append"
        assert kwargs["location"] == "s3://bucket/path"
        assert kwargs["partition_by"] == ["partition_date"]
        assert kwargs["drop_partition"] == {"partition_date": "2024-01-01"}

    def test_non_spark_passthrough_returns_none(self):
        backend = _make_mock_backend(is_spark=False)
        backend.write.return_value = None
        writer = DataWriter(schema="analytics", backend=backend)

        result = writer.write(pd.DataFrame({"a": [1]}), "my_table")

        assert result is None


class TestDataWriterValidation:
    def test_drop_partition_without_partition_by_raises(self):
        backend = _make_mock_backend()
        writer = DataWriter(schema="analytics", backend=backend)

        with pytest.raises(ValueError, match="partition_by"):
            writer.write(
                pd.DataFrame({"a": [1]}),
                "my_table",
                drop_partition={"partition_date": "2024-01-01"},
            )


class TestDataWriterPublicExport:
    def test_importable_from_package(self):
        assert DataWriterPublic is not None
