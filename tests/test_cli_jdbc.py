"""Tests for the ``pdl jdbc-setup`` CLI command."""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

import pydatalake.cli.integrations.jdbc as _jdbc_mod
from pydatalake.cli import app

_ATHENA_CFG = {
    "aws_account_id": "123456789012",
    "aws_role": "my_analyst_role",
    "aws_profile": "default",
    "workgroup": "primary",
}


def _invoke(
    runner: CliRunner,
    *args: str,
    backend: str = "athena",
    athena_cfg: dict | None = _ATHENA_CFG,
):
    """Invoke ``pdl jdbc-setup`` with a mocked athena config and auth."""
    cfg = _ATHENA_CFG if athena_cfg is _ATHENA_CFG else (athena_cfg or {})
    with (
        patch.object(_jdbc_mod, "get_athena_config", return_value=cfg),
        patch.object(_jdbc_mod, "_auth_athena", return_value=True) as mock_auth,
    ):
        result = runner.invoke(app, ["jdbc-setup", backend, *args])
    return result, mock_auth


def _invoke_sqlwarehouse(
    runner: CliRunner,
    *args: str,
    dbx_cfg: dict | None = None,
    sql_cfg: dict | None = None,
    token_payload: str | None = None,
    auth_return: bool = True,
):
    """Invoke ``pdl jdbc-setup sqlwarehouse`` with mocked Databricks config/token."""
    dbx = (
        dbx_cfg
        if dbx_cfg is not None
        else {
            "host": "https://dbc.example.cloud.databricks.com",
            "profile": "pydatalake",
        }
    )
    sql = (
        sql_cfg
        if sql_cfg is not None
        else {
            "server_hostname": "dbc.example.cloud.databricks.com",
            "http_path": "/sql/1.0/warehouses/abc123",
        }
    )
    payload = token_payload or '{"access_token":"token-123","expiry":"2026-01-01T00:00:00Z"}'

    def _get_section(name: str) -> dict:
        sections = {"databricks": dbx, "databricks_sql": sql}
        return sections.get(name, {})

    with (
        patch.object(_jdbc_mod, "get_section", side_effect=_get_section),
        patch.object(_jdbc_mod, "require_databricks_cli", return_value="/usr/local/bin/databricks"),
        patch.object(_jdbc_mod, "_auth_databricks", return_value=auth_return) as mock_auth,
        patch.object(
            _jdbc_mod.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(
                args=["databricks", "auth", "token"],
                returncode=0,
                stdout=payload,
            ),
        ) as mock_run,
    ):
        result = runner.invoke(app, ["jdbc-setup", "sqlwarehouse", *args])
    return result, mock_run, mock_auth


def test_dry_run_prints_xml_without_writing(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, mock_auth = _invoke(runner, "--dry-run", "-o", str(target), "--no-refresh")

    assert result.exit_code == 0, result.output
    assert "<data-source" in result.output
    assert "com.amazon.athena.jdbc.AthenaDriver" in result.output
    assert not target.exists()
    mock_auth.assert_not_called()


def test_missing_athena_config_errors(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, _ = _invoke(runner, "-o", str(target), "--no-refresh", athena_cfg={})

    assert result.exit_code == 1
    assert not target.exists()


def test_sqlwarehouse_writes_expected_xml(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, mock_run, _ = _invoke_sqlwarehouse(runner, "-o", str(target))

    assert result.exit_code == 0, result.output
    assert target.is_file()
    root = ET.parse(target).getroot()
    ds = root.find(".//data-source")
    assert ds is not None
    assert ds.get("name") == "Databricks SQL (pydatalake)"
    assert ds.findtext("driver-ref") == "databricks"
    assert ds.findtext("configured-by-url") == "true"
    assert ds.findtext("user-name") == "token"
    jdbc_url = ds.findtext("jdbc-url")
    assert jdbc_url is not None
    assert "httpPath=/sql/1.0/warehouses/abc123" in jdbc_url
    assert "PWD=token-123" in jdbc_url
    assert ds.find("driver-properties") is None
    mock_run.assert_called_once()


def test_sqlwarehouse_dry_run_uses_placeholder_token(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, mock_run, _ = _invoke_sqlwarehouse(runner, "-o", str(target), "--dry-run")

    assert result.exit_code == 0, result.output
    assert "<data-source" in result.output
    assert "TOKEN_FROM_pydatalake_jdbc_setup" in result.output
    assert not target.exists()
    mock_run.assert_not_called()


def test_sqlwarehouse_missing_databricks_sql_config_errors(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, *_ = _invoke_sqlwarehouse(runner, "-o", str(target), sql_cfg={})

    assert result.exit_code == 1
    assert "no databricks_sql section" in result.output.lower()
    assert not target.exists()


def test_sqlwarehouse_missing_required_sql_fields_errors(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, *_ = _invoke_sqlwarehouse(
        runner,
        "-o",
        str(target),
        sql_cfg={"server_hostname": "dbc.example.cloud.databricks.com"},
    )

    assert result.exit_code == 1
    assert "missing databricks_sql.server_hostname/http_path" in result.output.lower()
    assert not target.exists()


def test_sqlwarehouse_token_command_failure_errors(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    def _get_section(name: str) -> dict:
        sections = {
            "databricks": {
                "host": "https://dbc.example.cloud.databricks.com",
                "profile": "pydatalake",
            },
            "databricks_sql": {
                "server_hostname": "dbc.example.cloud.databricks.com",
                "http_path": "/sql/1.0/warehouses/abc123",
            },
        }
        return sections.get(name, {})

    with (
        patch.object(_jdbc_mod, "get_section", side_effect=_get_section),
        patch.object(_jdbc_mod, "require_databricks_cli", return_value="/usr/local/bin/databricks"),
        patch.object(_jdbc_mod, "_auth_databricks", return_value=True),
        patch.object(
            _jdbc_mod.subprocess,
            "run",
            side_effect=subprocess.CalledProcessError(
                returncode=1, cmd=["databricks", "auth", "token"], stderr="boom"
            ),
        ),
    ):
        result = runner.invoke(app, ["jdbc-setup", "sqlwarehouse", "-o", str(target)])

    assert result.exit_code == 1
    assert "could not mint databricks access token" in result.output.lower()
    assert not target.exists()


def test_sqlwarehouse_rerun_overrides_token_without_duplicates(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    first, *_ = _invoke_sqlwarehouse(
        runner,
        "-o",
        str(target),
        token_payload='{"access_token":"token-1","expiry":"2026-01-01T00:00:00Z"}',
    )
    assert first.exit_code == 0, first.output

    second, *_ = _invoke_sqlwarehouse(
        runner,
        "-o",
        str(target),
        token_payload='{"access_token":"token-2","expiry":"2026-01-01T00:01:00Z"}',
    )
    assert second.exit_code == 0, second.output

    sources = ET.parse(target).getroot().findall(".//data-source")
    assert len(sources) == 1
    jdbc_url = sources[0].findtext("jdbc-url")
    assert jdbc_url is not None
    assert "PWD=token-2" in jdbc_url
    assert "PWD=token-1" not in jdbc_url


def test_sqlwarehouse_refreshes_oauth_by_default(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, _, mock_auth = _invoke_sqlwarehouse(runner, "-o", str(target))

    assert result.exit_code == 0, result.output
    mock_auth.assert_called_once()


def test_sqlwarehouse_no_refresh_skips_auth(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, _, mock_auth = _invoke_sqlwarehouse(runner, "-o", str(target), "--no-refresh")

    assert result.exit_code == 0, result.output
    mock_auth.assert_not_called()


def test_sqlwarehouse_continues_when_auth_refresh_fails(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, mock_run, mock_auth = _invoke_sqlwarehouse(runner, "-o", str(target), auth_return=False)

    assert result.exit_code == 0, result.output
    assert target.is_file()
    mock_auth.assert_called_once()
    mock_run.assert_called_once()  # token mint still attempted
    assert "OAuth refresh failed" in result.output


def test_sqlwarehouse_output_mentions_single_command_refresh(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, *_ = _invoke_sqlwarehouse(runner, "-o", str(target))

    assert result.exit_code == 0, result.output
    assert "When token expires, just re-run:" in result.output
    assert "pydatalake jdbc-setup sqlwarehouse" in result.output
    assert "auth -c databricks" not in result.output  # old two-step wording is gone


def test_sqlwarehouse_output_includes_delete_old_entry_tip(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, *_ = _invoke_sqlwarehouse(runner, "-o", str(target), "--name", "My Warehouse")

    assert result.exit_code == 0, result.output
    assert "delete the old 'My Warehouse' entry" in result.output


def test_athena_output_mentions_single_command_refresh(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, _ = _invoke(runner, "-o", str(target), "--no-refresh")

    assert result.exit_code == 0, result.output
    assert "When credentials expire, just re-run:" in result.output
    assert "pydatalake jdbc-setup athena" in result.output
    assert "pdl auth -c aws" not in result.output  # old wording is gone


def test_athena_output_includes_delete_old_entry_tip(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, _ = _invoke(runner, "-o", str(target), "--no-refresh", "--name", "My Athena")

    assert result.exit_code == 0, result.output
    assert "delete the old 'My Athena' entry" in result.output


def test_sparkremote_is_jdbc_incompatible(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, _ = _invoke(runner, "-o", str(target), "--no-refresh", backend="sparkremote")

    assert result.exit_code == 1
    assert "not jdbc-compatible" in result.output.lower()


def test_duckdb_is_jdbc_incompatible(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, _ = _invoke(runner, "-o", str(target), "--no-refresh", backend="duckdb")

    assert result.exit_code == 1
    assert "not jdbc-compatible" in result.output.lower()


def test_unknown_backend_errors(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, _ = _invoke(runner, "-o", str(target), "--no-refresh", backend="mysql")

    assert result.exit_code == 1
    assert "unknown backend" in result.output.lower()


def test_unsupported_ide_errors(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, _ = _invoke(runner, "--ide", "vscode", "-o", str(target), "--no-refresh")

    assert result.exit_code == 1
    assert "unsupported ide" in result.output.lower()


def test_no_refresh_skips_auth(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, mock_auth = _invoke(runner, "-o", str(target), "--no-refresh")

    assert result.exit_code == 0, result.output
    assert target.is_file()
    mock_auth.assert_not_called()


def test_default_refreshes_credentials(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, mock_auth = _invoke(runner, "-o", str(target))

    assert result.exit_code == 0, result.output
    mock_auth.assert_called_once()


def test_partial_config_skips_refresh_without_erroring(tmp_path: Path) -> None:
    """Users with only region/profile/workgroup should not see a red error."""
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"
    cfg = {"aws_profile": "default", "workgroup": "primary"}

    result, mock_auth = _invoke(runner, "-o", str(target), athena_cfg=cfg)

    assert result.exit_code == 0, result.output
    assert target.is_file()
    mock_auth.assert_not_called()
    assert "Skipping credential refresh" in result.output
    assert "Error:" not in result.output


def test_writes_expected_xml(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, _ = _invoke(runner, "-o", str(target), "--no-refresh")

    assert result.exit_code == 0, result.output
    assert target.is_file()

    root = ET.parse(target).getroot()
    sources = root.findall(".//data-source")
    assert len(sources) == 1
    ds = sources[0]
    assert ds.get("name") == "Athena (pydatalake)"
    assert ds.findtext("jdbc-driver") == "com.amazon.athena.jdbc.AthenaDriver"
    assert ds.findtext("auth-provider") == "no-auth"

    driver_props = ds.find("driver-properties")
    assert driver_props is not None
    wg = {p.get("name"): p.get("value") for p in driver_props.findall("property")}
    assert wg == {
        "WorkGroup": "primary",
        "CredentialsProvider": "DefaultChain",
        "Catalog": "AwsDataCatalog",
    }


def test_catalog_override_from_config(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"
    cfg = {**_ATHENA_CFG, "data_source": "my_catalog"}

    result, _ = _invoke(runner, "-o", str(target), "--no-refresh", athena_cfg=cfg)

    assert result.exit_code == 0, result.output
    driver_props = ET.parse(target).getroot().find(".//driver-properties")
    assert driver_props is not None
    props = {p.get("name"): p.get("value") for p in driver_props.findall("property")}
    assert props["Catalog"] == "my_catalog"


def test_is_idempotent(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result1, _ = _invoke(runner, "-o", str(target), "--no-refresh")
    assert result1.exit_code == 0, result1.output
    first = target.read_bytes()

    result2, _ = _invoke(runner, "-o", str(target), "--no-refresh")
    assert result2.exit_code == 0, result2.output
    second = target.read_bytes()

    assert first == second
    sources = ET.parse(target).getroot().findall(".//data-source")
    assert len(sources) == 1


def test_custom_name_flag(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"

    result, _ = _invoke(runner, "-o", str(target), "--no-refresh", "--name", "My Athena")

    assert result.exit_code == 0, result.output
    root = ET.parse(target).getroot()
    assert root.find(".//data-source").get("name") == "My Athena"


def test_existing_unrelated_datasource_preserved(tmp_path: Path) -> None:
    runner = CliRunner()
    target = tmp_path / ".idea" / "dataSources.xml"
    target.parent.mkdir(parents=True)
    target.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<project version="4">
  <component name="DataSourceManagerImpl" format="xml" multifile-model="true">
    <data-source source="LOCAL" name="Legacy" uuid="aaaaaaaa-1111-2222-3333-444444444444">
      <driver-ref>postgresql</driver-ref>
    </data-source>
  </component>
</project>
""")

    result, _ = _invoke(runner, "-o", str(target), "--no-refresh")

    assert result.exit_code == 0, result.output
    names = {ds.get("name") for ds in ET.parse(target).getroot().findall(".//data-source")}
    assert names == {"Legacy", "Athena (pydatalake)"}


def test_help_lists_command() -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["jdbc-setup", "--help"])
    assert result.exit_code == 0
    assert "jdbc-setup" in result.output.lower() or "backend" in result.output.lower()


def test_no_args_shows_help() -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["jdbc-setup"])
    assert result.exit_code == 2
    assert "Usage:" in result.output
