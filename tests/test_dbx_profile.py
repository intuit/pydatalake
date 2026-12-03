"""Tests for ``~/.databrickscfg`` profile reading and repointing."""

import stat

import pytest

import pydatalake.dbx._profile as profile_mod
from pydatalake.dbx._profile import (
    config_path,
    hosts_match,
    profile_host,
    rewrite_profile_host,
)

_OLD_HOST = "https://old.cloud.databricks.com"
_NEW_HOST = "https://new.cloud.databricks.com"

_CFG = f"""\
[DEFAULT]

[pydatalake]
host         = https://example.cloud.databricks.com
account_id   = fbab293c-16c3-43d6-80ed-5eedb374fab0
workspace_id = 2986300204636899
auth_type    = databricks-cli

[pydatalake-e2e]
host         = {_OLD_HOST}
account_id   = fbab293c-16c3-43d6-80ed-5eedb374fab0
workspace_id = 1096233124692918
auth_type    = databricks-cli
"""


@pytest.fixture
def cfg(tmp_path):
    """Write a representative ``.databrickscfg`` and return its path."""
    path = tmp_path / ".databrickscfg"
    path.write_text(_CFG)
    path.chmod(0o600)
    return path


class TestProfileHost:
    def test_returns_host_for_existing_profile(self, cfg):
        assert profile_host("pydatalake-e2e", cfg) == _OLD_HOST

    def test_returns_none_for_missing_profile(self, cfg):
        assert profile_host("nope", cfg) is None

    def test_returns_none_for_missing_file(self, tmp_path):
        assert profile_host("pydatalake", tmp_path / "absent") is None

    def test_returns_none_for_malformed_ini(self, tmp_path):
        path = tmp_path / "bad"
        path.write_text("this is not = valid\n[[[ini")
        assert profile_host("pydatalake", path) is None

    def test_returns_none_when_host_key_absent(self, tmp_path):
        path = tmp_path / "cfg"
        path.write_text("[pydatalake]\nauth_type = databricks-cli\n")
        assert profile_host("pydatalake", path) is None

    def test_returns_none_for_blank_host(self, tmp_path):
        path = tmp_path / "cfg"
        path.write_text("[pydatalake]\nhost =\n")
        assert profile_host("pydatalake", path) is None


class TestHostsMatch:
    @pytest.mark.parametrize(
        "left,right",
        [
            (_OLD_HOST, _OLD_HOST),
            (_OLD_HOST, _OLD_HOST + "/"),
            (_OLD_HOST, _OLD_HOST.removeprefix("https://")),
            ("http://h.example.com", "https://h.example.com"),
        ],
    )
    def test_equivalent_hosts_match(self, left, right):
        assert hosts_match(left, right)

    def test_different_hosts_do_not_match(self):
        assert not hosts_match(_OLD_HOST, _NEW_HOST)


class TestRewriteProfileHost:
    def test_rewrites_only_target_profile(self, cfg):
        rewrite_profile_host("pydatalake-e2e", _NEW_HOST, cfg)
        assert profile_host("pydatalake-e2e", cfg) == _NEW_HOST
        # The prod profile must be untouched.
        assert profile_host("pydatalake", cfg) == ("https://example.cloud.databricks.com")

    def test_preserves_other_keys(self, cfg):
        rewrite_profile_host("pydatalake-e2e", _NEW_HOST, cfg)
        text = cfg.read_text()
        assert "workspace_id = 1096233124692918" in text
        assert "account_id = fbab293c-16c3-43d6-80ed-5eedb374fab0" in text
        assert "auth_type = databricks-cli" in text

    def test_writes_backup_with_original_content(self, cfg):
        backup = rewrite_profile_host("pydatalake-e2e", _NEW_HOST, cfg)
        assert backup.exists()
        assert _OLD_HOST in backup.read_text()

    def test_preserves_file_mode(self, cfg):
        rewrite_profile_host("pydatalake-e2e", _NEW_HOST, cfg)
        assert stat.S_IMODE(cfg.stat().st_mode) == 0o600

    def test_normalizes_written_host(self, cfg):
        rewrite_profile_host("pydatalake-e2e", _NEW_HOST + "/", cfg)
        assert profile_host("pydatalake-e2e", cfg) == _NEW_HOST

    def test_creates_absent_profile(self, cfg):
        rewrite_profile_host("brand-new", _NEW_HOST, cfg)
        assert profile_host("brand-new", cfg) == _NEW_HOST

    def test_raises_on_missing_file(self, tmp_path):
        with pytest.raises(OSError):
            rewrite_profile_host("pydatalake", _NEW_HOST, tmp_path / "absent")


class TestConfigPathOverride:
    """``DATABRICKS_CONFIG_FILE`` must win, matching the Databricks CLI."""

    def test_defaults_to_home(self, monkeypatch):
        monkeypatch.delenv("DATABRICKS_CONFIG_FILE", raising=False)
        assert config_path() == profile_mod.DATABRICKS_CFG_PATH

    def test_env_override_wins(self, monkeypatch, tmp_path):
        target = tmp_path / "custom.cfg"
        monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(target))
        assert config_path() == target

    def test_blank_env_falls_back(self, monkeypatch):
        monkeypatch.setenv("DATABRICKS_CONFIG_FILE", "   ")
        assert config_path() == profile_mod.DATABRICKS_CFG_PATH

    def test_profile_host_reads_override(self, monkeypatch, tmp_path):
        target = tmp_path / "custom.cfg"
        target.write_text(f"[pydatalake-e2e]\nhost = {_NEW_HOST}\n")
        monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(target))
        assert profile_host("pydatalake-e2e") == _NEW_HOST

    def test_rewrite_uses_override(self, monkeypatch, tmp_path):
        target = tmp_path / "custom.cfg"
        target.write_text(f"[pydatalake-e2e]\nhost = {_OLD_HOST}\n")
        monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(target))
        rewrite_profile_host("pydatalake-e2e", _NEW_HOST)
        assert profile_host("pydatalake-e2e") == _NEW_HOST


class TestDefaultProfile:
    """``DEFAULT`` is a real Databricks profile but configparser won't add it."""

    def test_rewrite_default_does_not_raise(self, tmp_path):
        path = tmp_path / "cfg"
        path.write_text(f"[DEFAULT]\nhost = {_OLD_HOST}\nauth_type = databricks-cli\n")
        rewrite_profile_host("DEFAULT", _NEW_HOST, path)
        assert profile_host("DEFAULT", path) == _NEW_HOST

    def test_rewrite_default_leaves_siblings_alone(self, tmp_path):
        path = tmp_path / "cfg"
        path.write_text(
            f"[DEFAULT]\nhost = {_OLD_HOST}\n\n[pydatalake]\nhost = https://prod.example.com\n"
        )
        rewrite_profile_host("DEFAULT", _NEW_HOST, path)
        assert profile_host("DEFAULT", path) == _NEW_HOST
        assert profile_host("pydatalake", path) == "https://prod.example.com"
