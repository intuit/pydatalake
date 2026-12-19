"""The names a site module may set or import, as listed in docs/user-guide/site-customization.md.

Site packages are released separately and rely on these. Removing or renaming one, or one
of the keyword arguments below, is a breaking change: mark the pull request with ``!``.
"""

import importlib
import inspect

import pytest

SITE_API = {
    "pydatalake.cli": ["app", "console", "main"],
    "pydatalake.cli.auth.login": [
        "login",
        "resolve_login_connection",
        "check_databricks_cli",
        "login_databricks",
        "login_athena",
        "print_config",
    ],
    "pydatalake.cli.maintenance.upgrade": [
        "post_upgrade_steps",
        "InstallMethod",
        "detect_install_method",
        "run_post_upgrade_step",
    ],
    "pydatalake.cli.integrations.skills": ["uninstall_skills"],
    "pydatalake.cli._internal.helpers": ["handle_error", "format_error", "maybe_print_exception"],
    "pydatalake.cli._internal.connection_status": [
        "ConnectionStatus",
        "ATHENA",
        "save_status",
        "mark_authenticated",
    ],
    "pydatalake.cli._internal.update_check": ["fetch_latest_version"],
    "pydatalake.cli._internal.token_expiry": ["humanize"],
    "pydatalake.dbx._config": [
        "update",
        "replace_sections",
        "get_athena_config",
        "get_team",
        "set_team",
        "dump_toml",
    ],
    "pydatalake._constants": [
        "PACKAGE_NAME",
        "PACKAGE_INDEX_URL",
        "DOCS_URL",
        "SUPPORT_URL",
        "GOOGLE_AUTH_HELP",
        "DIRECT_S3_DENIED_MESSAGE",
        "PRESET_NAME",
        "TeamPreset",
        "TEAM_PRESETS",
        "reload_team_presets",
        "DEFAULT_PROFILE_USES_CREDENTIAL_CHAIN",
        "DEFAULT_AWS_ACCOUNT_ID",
        "DEFAULT_AWS_PROFILE",
        "DEFAULT_AWS_ROLE",
        "DEFAULT_BIGQUERY_DATASET",
        "DEFAULT_BIGQUERY_PROJECT",
        "DEFAULT_DATABASE",
        "DEFAULT_DATA_SOURCE",
        "DEFAULT_DBX_HOST",
        "DEFAULT_DBX_HTTP_PATH",
        "DEFAULT_DBX_PROFILE",
        "DEFAULT_DBX_SERVER_HOSTNAME",
        "DEFAULT_REGION",
        "DEFAULT_WORKGROUP",
    ],
    "pydatalake._site": [
        "query_validators",
        "fetcher_options",
        "surfaced_warnings",
        "direct_read_hooks",
        "cluster_rank",
        "cluster_columns",
        "cluster_query_builders",
        "cluster_query_preparers",
    ],
    "pydatalake.auth": ["credential_refresher", "credential_validator"],
    "pydatalake._skill_sync": ["skills", "cursor_rule", "ScopeStr"],
    "pydatalake._lazy": ["lazy_import"],
    "pydatalake.sql._env": ["is_databricks"],
}

# Arguments that site commands pass by keyword.
KEYWORDS = {
    ("pydatalake.cli.auth.login", "login"): [
        "host",
        "profile",
        "team",
        "connection",
        "auto",
        "reset_profile",
    ],
    ("pydatalake.cli.auth.login", "login_databricks"): ["host", "profile", "reset_profile"],
    ("pydatalake.cli.auth.login", "login_athena"): ["allow_skip"],
    ("pydatalake.cli.integrations.skills", "uninstall_skills"): ["claude", "cursor", "scope"],
}


@pytest.mark.parametrize(
    ("module", "name"), [(module, name) for module, names in SITE_API.items() for name in names]
)
def test_name_can_be_imported(module, name):
    assert hasattr(importlib.import_module(module), name)


@pytest.mark.parametrize(("module", "name"), KEYWORDS)
def test_function_keeps_its_keyword_arguments(module, name):
    function = getattr(importlib.import_module(module), name)
    assert set(KEYWORDS[module, name]) <= set(inspect.signature(function).parameters)


def test_connection_status_keeps_the_states_a_site_saves():
    from pydatalake.cli._internal.connection_status import ConnectionStatus

    assert {"connected", "failed", "not_configured"} <= set(ConnectionStatus.__members__)


def test_install_method_keeps_its_members():
    from pydatalake.cli.maintenance.upgrade import InstallMethod

    assert {"pip", "pipx", "editable"} <= set(InstallMethod.__members__)
