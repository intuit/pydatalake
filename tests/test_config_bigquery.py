"""Tests for BigQuery config support in _config.py."""

import pydatalake.dbx._config as cfg


def test_get_bigquery_config_empty(tmp_path, monkeypatch):
    monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", tmp_path / ".pydatalake.toml")
    assert cfg.get_bigquery_config() == {}


def test_update_bigquery_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", tmp_path / ".pydatalake.toml")
    cfg.update_bigquery({"project": "my-gcp-project"})
    assert cfg.get_bigquery_config()["project"] == "my-gcp-project"
