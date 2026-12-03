"""Tests for the backend registry (_registry.py)."""

import sys
from unittest.mock import MagicMock


def test_bigquery_in_supported_backends():
    from pydatalake.backends._registry import supported_backends

    assert "bigquery" in supported_backends()


def test_make_bigquery(monkeypatch):
    monkeypatch.setitem(sys.modules, "google", MagicMock())
    monkeypatch.setitem(sys.modules, "google.cloud", MagicMock())
    monkeypatch.setitem(sys.modules, "google.cloud.bigquery", MagicMock())

    from pydatalake.backends._registry import make_backend

    ctx = MagicMock()
    ctx._bigquery_project = "my-gcp-project"
    ctx._bigquery_location = "US"
    backend = make_backend("bigquery", ctx)
    assert backend.name == "bigquery"
    assert backend._project == "my-gcp-project"
