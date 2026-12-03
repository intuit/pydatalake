"""Tests for environment detection."""

import os
from unittest.mock import patch

from pydatalake.sql._env import is_databricks


class TestIsDatabricks:
    def test_not_databricks(self):
        with patch.dict(os.environ, {}, clear=True):
            assert is_databricks() is False

    def test_is_databricks(self):
        with patch.dict(os.environ, {"DATABRICKS_RUNTIME_VERSION": "14.3"}):
            assert is_databricks() is True
