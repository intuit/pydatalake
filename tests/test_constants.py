"""Tests for _constants module."""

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

    def test_malformed_file_yields_no_presets(self, tmp_path, monkeypatch):
        bad = tmp_path / "teams.toml"
        bad.write_text("this is not = valid = toml")
        monkeypatch.setenv(TEAMS_FILE_ENV_VAR, str(bad))
        assert _load_team_presets() == {}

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
