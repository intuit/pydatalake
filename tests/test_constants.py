"""Tests for _constants module."""

import logging
import os
import subprocess
import sys

import pytest

from pydatalake._constants import (
    DEFAULT_AWS_PROFILE,
    DEFAULT_DATA_SOURCE,
    DEFAULT_DATABASE,
    DEFAULT_DBX_PROFILE,
    DEFAULT_REGION,
    DEFAULT_WORKGROUP,
    TEAMS_FILE_ENV_VAR,
    TeamPreset,
    _load_team_presets,
    _teams_file,
)


def test_defaults_that_always_have_a_value_are_nonempty_strings():
    """Constants with a sensible universal default must be usable as-is."""
    for const in (
        DEFAULT_AWS_PROFILE,
        DEFAULT_DATA_SOURCE,
        DEFAULT_DATABASE,
        DEFAULT_DBX_PROFILE,
        DEFAULT_REGION,
        DEFAULT_WORKGROUP,
    ):
        assert isinstance(const, str), f"{const!r} is not a string"
        assert const, f"Constant is empty: {const!r}"


def test_no_default_points_at_a_real_deployment():
    """Guard against an internal hostname/account leaking back into defaults."""
    import pydatalake._constants as c

    values = [v for k, v in vars(c).items() if k.startswith("DEFAULT_") and isinstance(v, str)]
    joined = " ".join(values).lower()
    for marker in ("amazonaws.com/", "cloud.databricks.com"):
        assert marker not in joined, f"{marker!r} leaked into a default constant"
    # Account-shaped defaults must be opt-in, never guessed.
    assert c.DEFAULT_AWS_ACCOUNT_ID is None
    assert c.DEFAULT_AWS_ROLE is None
    assert c.DEFAULT_DBX_HOST is None
    assert c.DEFAULT_BIGQUERY_PROJECT is None


class TestTeamPresetHasAws:
    def test_has_aws_true_with_fields(self):
        preset = TeamPreset(aws_account_id="123", aws_role="role")
        assert preset.has_aws is True

    def test_has_aws_false_without_fields(self):
        preset = TeamPreset()
        assert preset.has_aws is False

    def test_has_aws_false_partial(self):
        preset = TeamPreset(aws_account_id="123")
        assert preset.has_aws is False

    def test_has_databricks_true(self):
        preset = TeamPreset(host="https://example.com", profile="p")
        assert preset.has_databricks is True

    def test_dbx_only_preset(self):
        preset = TeamPreset(host="https://example.com", profile="p")
        assert preset.has_databricks is True
        assert preset.has_aws is False


class TestTeamPresetToConfig:
    def test_to_config_with_aws(self):
        preset = TeamPreset(
            host="https://h.com",
            profile="p",
            aws_account_id="123",
            aws_role="r",
            aws_profile="prof",
            workgroup="wg",
        )
        cfg = preset.to_config()
        assert "athena" in cfg
        assert cfg["athena"]["aws_account_id"] == "123"
        assert "databricks" in cfg

    def test_to_config_without_aws(self):
        preset = TeamPreset(host="https://h.com", profile="p")
        cfg = preset.to_config()
        assert "athena" not in cfg
        assert "databricks" in cfg

    def test_to_config_aws_profile_defaults(self):
        preset = TeamPreset(aws_account_id="123", aws_role="r")
        cfg = preset.to_config()
        assert cfg["athena"]["aws_profile"] == DEFAULT_AWS_PROFILE
        assert cfg["athena"]["workgroup"] == DEFAULT_WORKGROUP

    def test_to_config_writes_data_source_when_set(self):
        preset = TeamPreset(aws_account_id="123", aws_role="r", data_source="alt_catalog")
        cfg = preset.to_config()
        assert cfg["athena"]["data_source"] == "alt_catalog"

    def test_to_config_omits_data_source_when_unset(self):
        preset = TeamPreset(aws_account_id="123", aws_role="r")
        cfg = preset.to_config()
        assert "data_source" not in cfg["athena"]

    def test_to_config_writes_cluster_id_when_set(self):
        preset = TeamPreset(host="https://h.com", profile="p", cluster_id="0218-x")
        cfg = preset.to_config()
        assert cfg["databricks"]["cluster_id"] == "0218-x"

    def test_to_config_omits_cluster_id_when_unset(self):
        preset = TeamPreset(host="https://h.com", profile="p")
        cfg = preset.to_config()
        assert "cluster_id" not in cfg["databricks"]


class TestTeamPresetsLoading:
    """The presets file is user-supplied; absent or broken means "no presets"."""

    def test_no_presets_ship_with_the_package(self, tmp_path, monkeypatch):
        monkeypatch.setenv(TEAMS_FILE_ENV_VAR, str(tmp_path / "absent.toml"))
        assert _load_team_presets() == {}

    def test_absent_file_does_not_warn(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv(TEAMS_FILE_ENV_VAR, str(tmp_path / "absent.toml"))
        with caplog.at_level(logging.WARNING, logger="pydatalake"):
            _load_team_presets()
        assert caplog.records == []

    @pytest.mark.parametrize(
        "content",
        [b"this is not = valid = toml", b'[t.aws]\nrole = "\xff"\n'],
        ids=["bad-toml", "not-utf8"],
    )
    def test_malformed_file_warns_and_yields_no_presets(
        self, tmp_path, monkeypatch, caplog, content
    ):
        bad = tmp_path / "teams.toml"
        bad.write_bytes(content)
        monkeypatch.setenv(TEAMS_FILE_ENV_VAR, str(bad))
        with caplog.at_level(logging.WARNING, logger="pydatalake"):
            assert _load_team_presets() == {}
        assert str(bad) in caplog.text

    @pytest.mark.parametrize("section", ["aws", "databricks"])
    def test_preset_with_a_non_table_section_is_skipped(
        self, tmp_path, monkeypatch, caplog, section
    ):
        f = tmp_path / "teams.toml"
        f.write_text(f'[demo]\n{section} = "reader"\n[real.databricks]\nhost = "https://h"\n')
        monkeypatch.setenv(TEAMS_FILE_ENV_VAR, str(f))
        with caplog.at_level(logging.WARNING, logger="pydatalake"):
            assert set(_load_team_presets()) == {"real"}
        assert f"'demo' in {f}: {section} must be a table" in caplog.text

    def test_override_for_an_unknown_user_warns(self, monkeypatch, caplog):
        monkeypatch.setenv(TEAMS_FILE_ENV_VAR, "~no-such-user-pdl/teams.toml")
        with caplog.at_level(logging.WARNING, logger="pydatalake"):
            assert _load_team_presets() == {}
        assert "~no-such-user-pdl/teams.toml" in caplog.text

    def test_loads_a_user_supplied_preset(self, tmp_path, monkeypatch):
        f = tmp_path / "teams.toml"
        f.write_text(
            "[my-team.databricks]\n"
            'host = "https://example.cloud.databricks.com"\n'
            'profile = "pydatalake"\n'
            'http_path = "/sql/1.0/warehouses/abc123"\n'
            "\n"
            "[my-team.aws]\n"
            'account_id = "000000000000"\n'
            'role = "my_analyst_role"\n'
        )
        monkeypatch.setenv(TEAMS_FILE_ENV_VAR, str(f))

        presets = _load_team_presets()
        assert set(presets) == {"my-team"}
        preset = presets["my-team"]
        assert preset.has_databricks is True
        assert preset.has_aws is True
        assert preset.host == "https://example.cloud.databricks.com"
        assert preset.aws_account_id == "000000000000"
        # Unset AWS keys fall back to the package defaults.
        assert preset.aws_profile == DEFAULT_AWS_PROFILE
        assert preset.workgroup == DEFAULT_WORKGROUP

    def test_databricks_only_preset(self, tmp_path, monkeypatch):
        f = tmp_path / "teams.toml"
        f.write_text('[dbx-only.databricks]\nhost = "https://h"\nprofile = "p"\n')
        monkeypatch.setenv(TEAMS_FILE_ENV_VAR, str(f))

        preset = _load_team_presets()["dbx-only"]
        assert preset.has_databricks is True
        assert preset.has_aws is False

    def test_non_table_entries_are_skipped(self, tmp_path, monkeypatch):
        f = tmp_path / "teams.toml"
        f.write_text('stray = "value"\n[real.databricks]\nhost = "https://h"\nprofile = "p"\n')
        monkeypatch.setenv(TEAMS_FILE_ENV_VAR, str(f))
        assert set(_load_team_presets()) == {"real"}

    def test_env_var_overrides_default_path(self, tmp_path, monkeypatch):
        monkeypatch.setenv(TEAMS_FILE_ENV_VAR, str(tmp_path / "custom.toml"))
        assert _teams_file() == tmp_path / "custom.toml"

    def test_default_path_used_when_env_var_unset(self, monkeypatch):
        monkeypatch.delenv(TEAMS_FILE_ENV_VAR, raising=False)
        assert _teams_file().name == ".pydatalake-teams.toml"


def test_reload_team_presets_updates_the_mapping_in_place(tmp_path, monkeypatch):
    import pydatalake._constants as constants

    presets = constants.TEAM_PRESETS
    before = dict(presets)
    teams = tmp_path / "teams.toml"
    teams.write_text('[my-team.aws]\naccount_id = "000000000000"\n')
    monkeypatch.setenv(TEAMS_FILE_ENV_VAR, str(teams))
    monkeypatch.setattr(constants, "DEFAULT_AWS_ROLE", "site_role")
    try:
        constants.reload_team_presets()
        assert constants.TEAM_PRESETS is presets
        assert presets["my-team"].aws_role == "site_role"
    finally:
        presets.clear()
        presets.update(before)


@pytest.mark.skipif(sys.platform == "win32", reason="patches the pwd module")
def test_library_imports_without_a_home_directory():
    """A container under an arbitrary UID may have neither HOME nor a passwd entry."""
    script = (
        "import pwd\n"
        "def no_entry(uid): raise KeyError(uid)\n"
        "pwd.getpwuid = no_entry\n"
        "import pydatalake.core, pydatalake.dbx._oauth, pydatalake.dbx._profile\n"
        "import pydatalake.gsheet._auth\n"
        "from pydatalake.dbx._config import load_config\n"
        "assert load_config() == {}\n"
    )
    env = {k: v for k, v in os.environ.items() if k not in ("HOME", TEAMS_FILE_ENV_VAR)}
    # Popen, not run: conftest.py's autouse fixture replaces subprocess.run with a mock.
    with subprocess.Popen(
        [sys.executable, "-c", script], stderr=subprocess.PIPE, text=True, env=env
    ) as proc:
        _, stderr = proc.communicate(timeout=60)
    assert proc.returncode == 0, stderr
