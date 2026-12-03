"""Tests for Databricks host-URL normalization (``pydatalake.dbx._host``)."""

import pytest

from pydatalake.dbx._host import _token_cache_host_key


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("myorg.databricks.com", "https://myorg.databricks.com"),
        ("https://myorg.databricks.com", "https://myorg.databricks.com"),
        ("https://myorg.databricks.com/", "https://myorg.databricks.com"),
        ("  https://myorg.databricks.com  ", "https://myorg.databricks.com"),
        # Regression: an http:// host must not become https://http://…
        ("http://myorg.databricks.com", "https://myorg.databricks.com"),
        ("http://myorg.databricks.com/", "https://myorg.databricks.com"),
    ],
)
def test_normalizes_to_https_key(raw, expected):
    assert _token_cache_host_key(raw) == expected


def test_reexport_from_oauth_is_same_object():
    # token_expiry and _oauth both re-export this; keep the path stable.
    from pydatalake.dbx._oauth import _token_cache_host_key as via_oauth

    assert via_oauth is _token_cache_host_key
