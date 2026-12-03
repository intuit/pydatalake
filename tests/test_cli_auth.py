"""Tests for pydatalake auth CLI command."""

import re
import subprocess
import warnings
from unittest.mock import MagicMock, patch

import pytest
import typer

from pydatalake.cli._internal.connection_status import (
    ATHENA,
    BIGQUERY,
    DATABRICKS,
    ConnectionStatus,
)
from pydatalake.cli.auth.auth import (
    _auth_athena,
    _auth_bigquery,
    _auth_databricks,
    auth,
)
from pydatalake.cli.auth.login import _print_oauth_failure
from pydatalake.exceptions import AuthenticationError


@pytest.fixture(autouse=True)
def _no_silent_refresh():
    """Default the Databricks silent refresh to unavailable.

    ``_auth_databricks`` now tries ``refresh_databricks_silently`` first; the
    fallback-path tests (CLI / in-context OAuth) only run when that probe fails.
    Tests that specifically exercise the silent-refresh success path override
    this with their own ``return_value=True`` patch.
    """
    with patch("pydatalake.cli.auth.auth.refresh_databricks_silently", return_value=False):
        yield


# ---------------------------------------------------------------------------
# auth: no config
# ---------------------------------------------------------------------------


def test_auth_no_config_exits(capsys):
    with patch("pydatalake.cli.auth.auth.load_config", return_value={}):
        with pytest.raises(typer.Exit) as exc:
            auth(connection=None)
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "No config found" in captured.err


# ---------------------------------------------------------------------------
# auth: invalid connection
# ---------------------------------------------------------------------------


def test_auth_invalid_connection_exits(capsys):
    with patch("pydatalake.cli.auth.auth.load_config", return_value={"databricks": {"host": "x"}}):
        with pytest.raises(typer.Exit) as exc:
            auth(connection="sparkremote")
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "Unknown connection" in captured.err


# ---------------------------------------------------------------------------
# auth --connection databricks
# ---------------------------------------------------------------------------


def test_auth_databricks_calls_cli():
    with (
        patch(
            "pydatalake.cli.auth.auth.require_databricks_cli",
            return_value="/usr/local/bin/databricks",
        ),
        patch(
            "pydatalake.cli.auth.auth.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ) as mock_call,
    ):
        result = _auth_databricks({"host": "https://myorg.databricks.com", "profile": "MYPROFILE"})

    assert result is True
    mock_call.assert_called_once_with(
        [
            "/usr/local/bin/databricks",
            "auth",
            "login",
            "--host",
            "https://myorg.databricks.com",
            "--profile",
            "MYPROFILE",
        ],
        timeout=60,
    )


def test_auth_databricks_silent_refresh_skips_browser():
    """A successful silent refresh authenticates with no CLI/browser call."""
    with (
        patch("pydatalake.cli.auth.auth.refresh_databricks_silently", return_value=True),
        patch("pydatalake.cli.auth.auth.subprocess.run") as mock_run,
        patch("pydatalake.cli.auth.auth.initiate_browser_auth") as mock_browser,
        patch("pydatalake.cli.auth.auth.mark_authenticated") as mock_mark,
    ):
        result = _auth_databricks({"host": "https://myorg.databricks.com", "profile": "DEFAULT"})

    assert result is True
    mock_run.assert_not_called()
    mock_browser.assert_not_called()
    mock_mark.assert_called_once_with(DATABRICKS)


def test_auth_databricks_no_binary(capsys):
    with patch(
        "pydatalake.cli.auth.auth.require_databricks_cli",
        side_effect=typer.Exit(1),
    ):
        result = _auth_databricks({"host": "https://myorg.databricks.com"})

    assert result is False


def test_auth_databricks_cli_fails():
    with (
        patch(
            "pydatalake.cli.auth.auth.require_databricks_cli",
            return_value="/usr/local/bin/databricks",
        ),
        patch(
            "pydatalake.cli.auth.auth.subprocess.run",
            return_value=subprocess.CompletedProcess([], 1),
        ),
    ):
        result = _auth_databricks({"host": "https://myorg.databricks.com", "profile": "DEFAULT"})

    assert result is False


def test_auth_databricks_uses_default_profile():
    with (
        patch(
            "pydatalake.cli.auth.auth.require_databricks_cli",
            return_value="/usr/local/bin/databricks",
        ),
        patch(
            "pydatalake.cli.auth.auth.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ) as mock_call,
    ):
        result = _auth_databricks({"host": "https://myorg.databricks.com"})

    assert result is True
    cmd_args = mock_call.call_args[0][0]
    assert "--profile" in cmd_args
    assert "pydatalake" in cmd_args


def test_auth_databricks_missing_host(capsys):
    result = _auth_databricks({})

    assert result is False
    captured = capsys.readouterr()
    assert "No Databricks host" in captured.err


# ---------------------------------------------------------------------------
# auth --connection aws (athena)
# ---------------------------------------------------------------------------


def test_auth_athena_calls_validate():
    with patch("pydatalake.auth.validate_credentials") as mock_validate:
        result = _auth_athena(
            {
                "aws_account_id": "000000000000",
                "aws_role": "my_analyst_role",
                "aws_profile": "default",
            }
        )

    assert result is True
    mock_validate.assert_called_once_with(
        "000000000000", "my_analyst_role", "default", force_auth=True
    )


def test_auth_athena_binary_not_found(capsys):
    with patch(
        "pydatalake.auth.validate_credentials",
        side_effect=AuthenticationError("No AWS credentials found"),
    ):
        result = _auth_athena({"aws_account_id": "000000000000", "aws_role": "my_analyst_role"})

    assert result is False
    captured = capsys.readouterr()
    assert "Athena auth failed" in captured.err


def test_auth_athena_incomplete_config(capsys):
    result = _auth_athena({"aws_profile": "default"})

    assert result is False
    captured = capsys.readouterr()
    assert "Athena config incomplete" in captured.err


def test_auth_athena_subprocess_error(capsys):
    with patch(
        "pydatalake.auth.validate_credentials",
        side_effect=subprocess.CalledProcessError(1, "aws"),
    ):
        result = _auth_athena(
            {
                "aws_account_id": "000000000000",
                "aws_role": "my_analyst_role",
                "aws_profile": "default",
            }
        )

    assert result is False
    captured = capsys.readouterr()
    assert "Athena auth failed" in captured.err


# ---------------------------------------------------------------------------
# auth: both connections (no --connection flag)
# ---------------------------------------------------------------------------


def test_auth_all_configured():
    config = {
        "databricks": {"host": "https://myorg.databricks.com", "profile": "DEFAULT"},
        "athena": {"aws_account_id": "000000000000", "aws_role": "my_analyst_role"},
    }
    with (
        patch("pydatalake.cli.auth.auth.load_config", return_value=config),
        patch("pydatalake.cli.auth.auth._auth_databricks", return_value=True) as mock_dbx,
        patch("pydatalake.cli.auth.auth._auth_athena", return_value=True) as mock_athena,
    ):
        auth(connection=None)

    mock_dbx.assert_called_once()
    mock_athena.assert_called_once()


def test_auth_skips_unconfigured():
    config = {
        "databricks": {"host": "https://myorg.databricks.com", "profile": "DEFAULT"},
    }
    with (
        patch("pydatalake.cli.auth.auth.load_config", return_value=config),
        patch("pydatalake.cli.auth.auth._auth_databricks", return_value=True) as mock_dbx,
        patch("pydatalake.cli.auth.auth._auth_athena") as mock_athena,
    ):
        auth(connection=None)

    mock_dbx.assert_called_once()
    mock_athena.assert_not_called()


def test_auth_partial_failure_exits_1():
    config = {
        "databricks": {"host": "https://myorg.databricks.com", "profile": "DEFAULT"},
        "athena": {"aws_account_id": "000000000000", "aws_role": "my_analyst_role"},
    }
    with (
        patch("pydatalake.cli.auth.auth.load_config", return_value=config),
        patch("pydatalake.cli.auth.auth._auth_databricks", return_value=True),
        patch("pydatalake.cli.auth.auth._auth_athena", return_value=False),
    ):
        with pytest.raises(typer.Exit) as exc:
            auth(connection=None)
    assert exc.value.exit_code == 1


# ---------------------------------------------------------------------------
# Non-interactive shell behaviour
# ---------------------------------------------------------------------------


def test_auth_databricks_non_interactive_uses_browser_oauth(capsys):
    """_auth_databricks falls back to in-context OAuth in a non-interactive shell."""
    from pydatalake.exceptions import AuthenticationError

    with (
        patch("pydatalake.cli._internal.helpers.shutil.which", return_value="/usr/bin/databricks"),
        patch("pydatalake.cli.auth.auth._is_interactive", return_value=False),
        patch(
            "pydatalake.cli.auth.auth.initiate_browser_auth",
            side_effect=AuthenticationError("OIDC not available"),
        ),
    ):
        result = _auth_databricks({"host": "https://myorg.databricks.com", "profile": "DEFAULT"})

    assert result is False
    captured = capsys.readouterr()
    assert "In-context OAuth failed" in captured.err


def test_auth_databricks_non_interactive_oauth_success(capsys):
    """_auth_databricks succeeds via in-context OAuth when not interactive."""
    with (
        patch("pydatalake.cli._internal.helpers.shutil.which", return_value="/usr/bin/databricks"),
        patch("pydatalake.cli.auth.auth._is_interactive", return_value=False),
        patch("pydatalake.cli.auth.auth.initiate_browser_auth", return_value="tok-abc"),
    ):
        result = _auth_databricks({"host": "https://myorg.databricks.com", "profile": "DEFAULT"})

    assert result is True


# ---------------------------------------------------------------------------
# Save connection status on auth success/failure
# ---------------------------------------------------------------------------


class TestAuthSavesConnectionStatus:
    def test_auth_databricks_success_saves_connected(self):
        with (
            patch(
                "pydatalake.cli.auth.auth.require_databricks_cli",
                return_value="/usr/local/bin/databricks",
            ),
            patch(
                "pydatalake.cli.auth.auth.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0),
            ),
            patch("pydatalake.cli.auth.auth.mark_authenticated") as mock_mark,
        ):
            result = _auth_databricks(
                {"host": "https://myorg.databricks.com", "profile": "MYPROFILE"}
            )

        assert result is True
        mock_mark.assert_called_once_with(DATABRICKS)

    def test_auth_databricks_failure_saves_failed(self):
        with (
            patch(
                "pydatalake.cli.auth.auth.require_databricks_cli",
                return_value="/usr/local/bin/databricks",
            ),
            patch(
                "pydatalake.cli.auth.auth.subprocess.run",
                return_value=subprocess.CompletedProcess([], 1),
            ),
            patch("pydatalake.cli.auth.auth.save_status") as mock_save,
        ):
            result = _auth_databricks(
                {"host": "https://myorg.databricks.com", "profile": "DEFAULT"}
            )

        assert result is False
        mock_save.assert_called_once_with(DATABRICKS, ConnectionStatus.failed)

    def test_auth_databricks_missing_host_saves_failed(self):
        with patch("pydatalake.cli.auth.auth.save_status") as mock_save:
            result = _auth_databricks({})

        assert result is False
        mock_save.assert_called_once_with(DATABRICKS, ConnectionStatus.failed)

    def test_auth_athena_success_saves_connected(self):
        with (
            patch("pydatalake.auth.validate_credentials"),
            patch("pydatalake.cli.auth.auth.mark_authenticated") as mock_mark,
        ):
            result = _auth_athena(
                {
                    "aws_account_id": "000000000000",
                    "aws_role": "my_analyst_role",
                    "aws_profile": "default",
                }
            )

        assert result is True
        mock_mark.assert_called_once_with(ATHENA)

    def test_auth_athena_failure_saves_failed(self):
        with (
            patch(
                "pydatalake.auth.validate_credentials",
                side_effect=AuthenticationError("No AWS credentials found"),
            ),
            patch("pydatalake.cli.auth.auth.save_status") as mock_save,
        ):
            result = _auth_athena({"aws_account_id": "000000000000", "aws_role": "my_analyst_role"})

        assert result is False
        mock_save.assert_called_once_with(ATHENA, ConnectionStatus.failed)

    def test_auth_athena_incomplete_config_saves_failed(self):
        with patch("pydatalake.cli.auth.auth.save_status") as mock_save:
            result = _auth_athena({"aws_profile": "default"})

        assert result is False
        mock_save.assert_called_once_with(ATHENA, ConnectionStatus.failed)

    def test_auth_athena_success_refreshes_credentials(self):
        # The refresh stamp is written inside validate_credentials (the point
        # where the credential check runs); _auth_athena just drives it. Stamp behavior is
        # covered in test_auth.py::TestValidateCredentials.
        with (
            patch("pydatalake.auth.validate_credentials") as mock_validate,
            patch("pydatalake.cli.auth.auth.save_status"),
        ):
            result = _auth_athena(
                {
                    "aws_account_id": "000000000000",
                    "aws_role": "my_analyst_role",
                    "aws_profile": "default",
                }
            )

        assert result is True
        mock_validate.assert_called_once()


# ---------------------------------------------------------------------------
# OAuth failure message includes troubleshooting steps
# ---------------------------------------------------------------------------


def test_print_oauth_failure_shows_troubleshooting(capsys):
    """_print_oauth_failure includes port kill, cache clear, and re-run command."""
    _print_oauth_failure("pydatalake login --connection databricks")
    captured = capsys.readouterr()
    # Rich may insert ANSI styling and soft-wrap whitespace into the rendered
    # output, so normalise before asserting on the content fragments.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", captured.err)
    plain = re.sub(r"\s+", " ", plain)
    assert "lsof -ti :8020" in plain
    assert "token-cache.json" in plain
    assert "pydatalake login --connection databricks" in plain


# ---------------------------------------------------------------------------
# Deprecated --backend alias
# ---------------------------------------------------------------------------


def test_auth_deprecated_backend_flag_emits_warning(capsys):
    """Passing --backend emits a DeprecationWarning and still works."""
    config = {
        "databricks": {"host": "https://myorg.databricks.com", "profile": "DEFAULT"},
        "athena": {"aws_account_id": "000000000000", "aws_role": "my_analyst_role"},
    }
    with (
        patch("pydatalake.cli.auth.auth.load_config", return_value=config),
        patch("pydatalake.cli.auth.auth._auth_databricks", return_value=True) as mock_dbx,
        warnings.catch_warnings(record=True) as w,
    ):
        warnings.simplefilter("always")
        auth(backend="databricks")

    mock_dbx.assert_called_once()
    deprecation_msgs = [x for x in w if issubclass(x.category, DeprecationWarning)]
    assert any("--backend" in str(x.message) for x in deprecation_msgs)


def test_auth_deprecated_athena_alias_emits_warning(capsys):
    """Passing --connection athena emits a DeprecationWarning and routes to AWS."""
    config = {
        "databricks": {"host": "https://myorg.databricks.com"},
        "athena": {"aws_account_id": "000000000000", "aws_role": "my_analyst_role"},
    }
    with (
        patch("pydatalake.cli.auth.auth.load_config", return_value=config),
        patch("pydatalake.cli.auth.auth._auth_athena", return_value=True) as mock_athena,
        warnings.catch_warnings(record=True) as w,
    ):
        warnings.simplefilter("always")
        auth(connection="athena")

    mock_athena.assert_called_once()
    deprecation_msgs = [x for x in w if issubclass(x.category, DeprecationWarning)]
    assert any("athena" in str(x.message) for x in deprecation_msgs)


def test_auth_connection_and_backend_both_specified_exits(capsys):
    """Passing both --connection and --backend is an error."""
    with pytest.raises(typer.Exit) as exc:
        auth(connection="databricks", backend="databricks")
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "Cannot use both" in captured.err


# ---------------------------------------------------------------------------
# auth --connection bigquery
# ---------------------------------------------------------------------------


def test_auth_bigquery_valid_adc_no_browser():
    """Valid ADC → marked connected without launching the gcloud browser flow."""
    with (
        patch("pydatalake.backends.bigquery.BigQueryBackend") as mock_backend_cls,
        patch("pydatalake.cli.auth.auth.subprocess.run") as mock_run,
        patch("pydatalake.cli.auth.auth.mark_authenticated") as mock_mark,
    ):
        result = _auth_bigquery({"project": "my-gcp-project"})

    assert result is True
    mock_backend_cls.assert_called_once_with(project="my-gcp-project")
    mock_backend_cls.return_value.authenticate.assert_called_once()
    mock_run.assert_not_called()  # no browser when ADC is valid
    mock_mark.assert_called_once_with(BIGQUERY)


def test_auth_bigquery_valid_adc_after_silent_refresh():
    """An expired-but-refreshable token heals in the validate step (no gcloud).

    The google-cloud-bigquery client refreshes an expired token via the stored
    refresh token on its next request, so ``authenticate()`` (the SELECT 1
    probe) succeeds with no browser — even in an agent.
    """
    mock_backend = MagicMock()  # authenticate() succeeds (token refreshed under the hood)
    with (
        patch("pydatalake.backends.bigquery.BigQueryBackend", return_value=mock_backend),
        patch("pydatalake.cli.auth.auth.subprocess.run") as mock_run,
        patch("pydatalake.cli.auth.auth.mark_authenticated") as mock_mark,
    ):
        result = _auth_bigquery({"project": "p"})

    assert result is True
    mock_run.assert_not_called()  # no gcloud needed when the token refreshes silently
    mock_mark.assert_called_once_with(BIGQUERY)


def test_auth_bigquery_missing_adc_reauths():
    """No usable ADC (no refresh token) → re-establish via the gcloud browser flow."""
    mock_backend = MagicMock()
    mock_backend.authenticate.side_effect = AuthenticationError("no ADC")
    with (
        patch("pydatalake.backends.bigquery.BigQueryBackend", return_value=mock_backend),
        patch("pydatalake.cli.auth.auth.shutil.which", return_value="/usr/bin/gcloud"),
        # _gcloud_adc_login lives in login.py, so its subprocess.run resolves there.
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ) as mock_run,
        patch("pydatalake.cli.auth.auth.mark_authenticated") as mock_mark,
    ):
        result = _auth_bigquery({"project": "p"})

    assert result is True
    commands = [call.args[0] for call in mock_run.call_args_list]
    assert ["gcloud", "auth", "application-default", "login"] in commands
    # Quota project is set on the ADC file, not via the stale-prone `config set project`.
    assert ["gcloud", "auth", "application-default", "set-quota-project", "p"] in commands
    mock_mark.assert_called_with(BIGQUERY)


def test_auth_bigquery_quota_project_failure_is_nonfatal():
    """A failing set-quota-project during refresh only warns; refresh still succeeds."""
    mock_backend = MagicMock()
    mock_backend.authenticate.side_effect = AuthenticationError("no ADC")

    def fake_run(cmd, **kwargs):
        if "set-quota-project" in cmd:
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess([], 0)

    with (
        patch("pydatalake.backends.bigquery.BigQueryBackend", return_value=mock_backend),
        patch("pydatalake.cli.auth.auth.shutil.which", return_value="/usr/bin/gcloud"),
        patch("pydatalake.cli.auth.login.subprocess.run", side_effect=fake_run),
        patch("pydatalake.cli.auth.auth.mark_authenticated") as mock_mark,
    ):
        result = _auth_bigquery({"project": "p"})

    assert result is True
    mock_mark.assert_called_with(BIGQUERY)


def test_auth_bigquery_missing_adc_no_gcloud(capsys):
    """No usable ADC + no gcloud → failed, no subprocess launched."""
    mock_backend = MagicMock()
    mock_backend.authenticate.side_effect = AuthenticationError("no ADC")
    with (
        patch("pydatalake.backends.bigquery.BigQueryBackend", return_value=mock_backend),
        patch("pydatalake.cli.auth.auth.shutil.which", return_value=None),
        patch("pydatalake.cli.auth.auth.subprocess.run") as mock_run,
        patch("pydatalake.cli.auth.auth.save_status") as mock_save,
    ):
        result = _auth_bigquery({"project": "p"})

    assert result is False
    mock_run.assert_not_called()
    mock_save.assert_called_once_with(BIGQUERY, ConnectionStatus.failed)
    assert "gcloud" in capsys.readouterr().err


def test_auth_bigquery_incomplete_config(capsys):
    """Missing project → failed with a guiding message, no backend constructed."""
    with (
        patch("pydatalake.backends.bigquery.BigQueryBackend") as mock_backend_cls,
        patch("pydatalake.cli.auth.auth.save_status") as mock_save,
    ):
        result = _auth_bigquery({})

    assert result is False
    mock_backend_cls.assert_not_called()
    mock_save.assert_called_once_with(BIGQUERY, ConnectionStatus.failed)
    assert "pydatalake login -c bigquery" in capsys.readouterr().err


def test_auth_all_configured_includes_bigquery():
    """No --connection: all three configured connections are authenticated."""
    config = {
        "databricks": {"host": "https://myorg.databricks.com", "profile": "DEFAULT"},
        "athena": {"aws_account_id": "000000000000", "aws_role": "my_analyst_role"},
        "bigquery": {"project": "my-gcp-project"},
    }
    with (
        patch("pydatalake.cli.auth.auth.load_config", return_value=config),
        patch("pydatalake.cli.auth.auth._auth_databricks", return_value=True) as mock_dbx,
        patch("pydatalake.cli.auth.auth._auth_athena", return_value=True) as mock_athena,
        patch("pydatalake.cli.auth.auth._auth_bigquery", return_value=True) as mock_bq,
    ):
        auth(connection=None)

    mock_dbx.assert_called_once()
    mock_athena.assert_called_once()
    mock_bq.assert_called_once()


def test_auth_skips_unconfigured_bigquery():
    """A config without [bigquery] does not invoke the bigquery auth path."""
    config = {"databricks": {"host": "https://myorg.databricks.com", "profile": "DEFAULT"}}
    with (
        patch("pydatalake.cli.auth.auth.load_config", return_value=config),
        patch("pydatalake.cli.auth.auth._auth_databricks", return_value=True),
        patch("pydatalake.cli.auth.auth._auth_bigquery") as mock_bq,
    ):
        auth(connection=None)

    mock_bq.assert_not_called()


def test_auth_connection_bigquery_routes():
    """`auth -c bigquery` dispatches to _auth_bigquery with the [bigquery] section."""
    config = {"bigquery": {"project": "my-gcp-project"}}
    with (
        patch("pydatalake.cli.auth.auth.load_config", return_value=config),
        patch("pydatalake.cli.auth.auth._auth_bigquery", return_value=True) as mock_bq,
    ):
        auth(connection="bigquery")

    mock_bq.assert_called_once_with({"project": "my-gcp-project"})
