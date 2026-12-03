"""Tests for DataModifier class."""

from unittest.mock import MagicMock, patch

import narwhals as nw
import pandas as pd
import pytest

from pydatalake.backends.base import Backend


def _make_mock_backend(target_dialect="trino", name="mock"):
    """Create a mock backend that returns narwhals DataFrames."""
    backend = MagicMock(spec=Backend)
    backend.name = name
    backend.target_dialect = target_dialect
    mock_df = pd.DataFrame({"col1": [1, 2], "col2": ["a", "b"]})
    backend.execute.return_value = nw.from_native(mock_df)
    return backend


class TestDataModifier:
    """Test that DataModifier allows mutation queries."""

    def _make_modifier(self):
        """Create a DataModifier with a mock backend, bypassing real init."""
        from pydatalake.core._modifier import DataModifier

        modifier = object.__new__(DataModifier)
        backend = _make_mock_backend()
        modifier._backend = backend
        modifier._fallback_backend_spec = None
        modifier._fallback_backend = None
        modifier._is_databricks = False
        modifier.sql_dialect = None
        modifier._query_cache_seconds = 0
        modifier._query_cache_dir = None
        modifier._last_backend_name = None
        modifier._last_cache_hit = False
        return modifier

    def test_select_allowed(self):
        modifier = self._make_modifier()
        modifier.sql("SELECT * FROM my_table")

    def test_create_allowed(self):
        modifier = self._make_modifier()
        modifier.sql("CREATE TABLE t (id INT)")

    def test_drop_allowed(self):
        modifier = self._make_modifier()
        modifier.sql("DROP TABLE t")

    def test_insert_allowed(self):
        modifier = self._make_modifier()
        modifier.sql("INSERT INTO t VALUES (1)")

    def test_delete_allowed(self):
        modifier = self._make_modifier()
        modifier.sql("DELETE FROM t WHERE id = 1")

    def test_alter_allowed(self):
        modifier = self._make_modifier()
        modifier.sql("ALTER TABLE t ADD COLUMN new_col INT")

    def test_is_subclass_of_data_fetcher(self):
        from pydatalake import DataFetcher
        from pydatalake.core._modifier import DataModifier

        assert issubclass(DataModifier, DataFetcher)

    def test_importable_from_package(self):
        from pydatalake import DataModifier

        assert DataModifier is not None


class TestDataModifierPiiGuard:
    """DataModifier drops the read-only check but must keep the PII guard.

    A statement such as ``CREATE TABLE t AS SELECT decrypt_ssn(ssn) ...``
    would persist decrypted values to a table outliving the session, so the
    guard matters more here than on a read, not less.
    """

    def _make_modifier(self):
        from pydatalake.core._modifier import DataModifier

        modifier = object.__new__(DataModifier)
        modifier._backend = _make_mock_backend()
        modifier._fallback_backend_spec = None
        modifier._fallback_backend = None
        modifier._is_databricks = False
        modifier.sql_dialect = "trino"
        modifier._query_cache_seconds = 0
        modifier._last_cache_hit = False
        modifier._last_backend_name = None
        return modifier

    def test_pii_ddl_refused_for_untrusted_caller(self):
        from pydatalake._internal.query_tag import Caller
        from pydatalake.exceptions import SensitiveDataAccessError
        from pydatalake.sql import _pii

        modifier = self._make_modifier()
        with patch.object(_pii, "detect_caller", return_value=Caller.CLAUDE):
            with patch.dict("os.environ", {"PYDATALAKE_SENSITIVE_UDFS": "decrypt_ssn"}, clear=True):
                with pytest.raises(SensitiveDataAccessError):
                    modifier.sql("CREATE TABLE leak AS SELECT decrypt_ssn(ssn) FROM t")

        modifier._backend.execute.assert_not_called()

    def test_clean_ddl_still_allowed_for_untrusted_caller(self):
        from pydatalake._internal.query_tag import Caller
        from pydatalake.sql import _pii

        modifier = self._make_modifier()
        with patch.object(_pii, "detect_caller", return_value=Caller.CLAUDE):
            with patch.dict("os.environ", {"PYDATALAKE_SENSITIVE_UDFS": "decrypt_ssn"}, clear=True):
                modifier.sql("CREATE TABLE ok (id INT)")

        modifier._backend.execute.assert_called_once()
