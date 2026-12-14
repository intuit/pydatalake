"""Tests for Athena config support in _config.py."""

import tomllib

import pytest

from pydatalake.dbx._config import (
    dump_toml,
    get_athena_config,
    load_config,
    replace_sections,
    save_config,
    update_athena,
)


class TestSaveConfigWithSections:
    """Test save_config handles nested [section] dicts."""

    def test_round_trip_with_athena_section(self, tmp_path, monkeypatch):
        config_path = tmp_path / ".pydatalake.toml"
        monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

        data = {
            "cluster_id": "abc-123",
            "profile": "DEFAULT",
            "athena": {
                "database": "my_db",
                "region": "us-east-1",
            },
        }
        save_config(data)
        loaded = load_config()

        assert loaded["cluster_id"] == "abc-123"
        assert loaded["profile"] == "DEFAULT"
        assert loaded["athena"]["database"] == "my_db"
        assert loaded["athena"]["region"] == "us-east-1"

    def test_flat_only_config_still_loads(self, tmp_path, monkeypatch):
        config_path = tmp_path / ".pydatalake.toml"
        monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

        data = {"cluster_id": "abc-123", "profile": "DEFAULT"}
        save_config(data)
        loaded = load_config()

        assert loaded["cluster_id"] == "abc-123"
        assert "athena" not in loaded

    def test_nested_subtable_is_rejected_loudly(self, tmp_path, monkeypatch):
        # The 2-level writer can't serialize a nested sub-table; it must raise
        # rather than silently corrupt it into a stringified repr (the #189 bug).
        config_path = tmp_path / ".pydatalake.toml"
        monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

        with pytest.raises(TypeError, match="nested table"):
            save_config({"connections": {"authed_at": {"databricks": "2026-07-02T00:00:00+00:00"}}})


class TestGetAthenaConfig:
    def test_returns_athena_section(self, tmp_path, monkeypatch):
        config_path = tmp_path / ".pydatalake.toml"
        monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

        save_config({"athena": {"database": "test_db", "region": "eu-west-1"}})
        result = get_athena_config()

        assert result == {"database": "test_db", "region": "eu-west-1"}

    def test_returns_empty_dict_when_absent(self, tmp_path, monkeypatch):
        config_path = tmp_path / ".pydatalake.toml"
        monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

        save_config({"cluster_id": "abc"})
        result = get_athena_config()

        assert result == {}

    def test_returns_empty_dict_when_no_file(self, tmp_path, monkeypatch):
        config_path = tmp_path / ".pydatalake.toml"
        monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

        result = get_athena_config()
        assert result == {}


class TestUpdateAthena:
    def test_merges_into_athena_section(self, tmp_path, monkeypatch):
        config_path = tmp_path / ".pydatalake.toml"
        monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

        save_config({"databricks": {"cluster_id": "abc"}, "athena": {"database": "old_db"}})
        result = update_athena({"database": "new_db", "region": "us-west-2"})

        assert result["databricks"]["cluster_id"] == "abc"
        assert result["athena"]["database"] == "new_db"
        assert result["athena"]["region"] == "us-west-2"

    def test_creates_athena_section_if_absent(self, tmp_path, monkeypatch):
        config_path = tmp_path / ".pydatalake.toml"
        monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

        save_config({"databricks": {"cluster_id": "abc"}})
        result = update_athena({"database": "my_db"})

        assert result["athena"]["database"] == "my_db"
        assert result["databricks"]["cluster_id"] == "abc"


class TestReplaceSections:
    """replace_sections overwrites whole sections; untouched sections survive."""

    def test_replaced_section_drops_stale_keys(self, tmp_path, monkeypatch):
        config_path = tmp_path / ".pydatalake.toml"
        monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

        # Prior team left a data_source + cluster_id behind.
        save_config(
            {
                "databricks": {"host": "e2e", "profile": "p-e2e", "cluster_id": "0218-x"},
                "athena": {"aws_account_id": "1", "data_source": "alt_catalog"},
            }
        )
        result = replace_sections(
            {
                "databricks": {"host": "prd", "profile": "p"},
                "athena": {"aws_account_id": "2"},
            }
        )

        # Sections fully replaced — stale sub-keys gone.
        assert "cluster_id" not in result["databricks"]
        assert "data_source" not in result["athena"]
        assert result["databricks"] == {"host": "prd", "profile": "p"}
        assert result["athena"] == {"aws_account_id": "2"}

    def test_untouched_sections_preserved(self, tmp_path, monkeypatch):
        config_path = tmp_path / ".pydatalake.toml"
        monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

        save_config(
            {
                "cli": {"team": "old", "last_update_check": "2026-06-09T18:00:00Z"},
                "connections": {"athena_refreshed_at": "2026-06-09T18:00:00Z"},
                "databricks": {"host": "e2e", "cluster_id": "0218-x"},
            }
        )
        result = replace_sections({"databricks": {"host": "prd"}})

        # Only [databricks] replaced; other sections untouched.
        assert result["databricks"] == {"host": "prd"}
        assert result["cli"]["last_update_check"] == "2026-06-09T18:00:00Z"
        assert result["connections"]["athena_refreshed_at"] == "2026-06-09T18:00:00Z"

    def test_round_trips_through_disk(self, tmp_path, monkeypatch):
        config_path = tmp_path / ".pydatalake.toml"
        monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

        save_config({"athena": {"data_source": "alt_catalog", "workgroup": "wg"}})
        replace_sections({"athena": {"workgroup": "wg"}})

        loaded = load_config()
        assert loaded["athena"] == {"workgroup": "wg"}


def test_dump_toml_escapes_special_characters():
    """Quotes, backslashes and control characters must not corrupt the file."""
    value = 'a "quoted" C:\\path\nline\x7f'
    data = {"top": value, "section": {"key": value}}
    assert tomllib.loads(dump_toml(data)) == data
