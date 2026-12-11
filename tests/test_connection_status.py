"""Tests for connection status tracking and display."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from rich.console import Console as RichConsole

from pydatalake._internal import connection_status as cs
from pydatalake.cli._internal.connection_status import (
    ATHENA,
    BIGQUERY,
    DATABRICKS,
    ConnectionStatus,
    _is_help_invocation,
    all_connected,
    load_statuses,
    overall_status,
    print_info_footer,
    print_status_panel,
    save_status,
    status_payload,
)


class TestConnectionStatusEnum:
    def test_values(self):
        assert ConnectionStatus.connected == "connected"
        assert ConnectionStatus.failed == "failed"
        assert ConnectionStatus.not_configured == "not_configured"

    def test_str_serialization(self):
        # StrEnum: str() is the bare value, so it round-trips through config files.
        assert str(ConnectionStatus.connected) == "connected"
        assert ConnectionStatus.connected.value == "connected"


_BOTH_CONFIGURED = {
    "databricks": {"host": "https://example.databricks.com"},
    "athena": {"aws_account_id": "123456789012", "aws_role": "my_role"},
}


class TestSaveAndLoadStatuses:
    def test_save_and_load_round_trip(self):
        stored = dict(_BOTH_CONFIGURED)

        def mock_update(updates):
            for k, v in updates.items():
                stored.setdefault(k, {}).update(v)
            return stored

        def mock_load():
            return stored

        with (
            patch("pydatalake._internal.connection_status.update", side_effect=mock_update),
            patch("pydatalake._internal.connection_status.load_config", side_effect=mock_load),
        ):
            save_status(DATABRICKS, ConnectionStatus.connected)
            save_status(ATHENA, ConnectionStatus.failed)
            result = load_statuses()

        assert result[DATABRICKS] == ConnectionStatus.connected
        assert result[ATHENA] == ConnectionStatus.failed

    def test_load_defaults_to_not_configured(self):
        with patch("pydatalake._internal.connection_status.load_config", return_value={}):
            result = load_statuses()

        assert result[DATABRICKS] == ConnectionStatus.not_configured
        assert result[ATHENA] == ConnectionStatus.not_configured

    def test_load_partial_config(self):
        config = {
            "connections": {"databricks": "connected"},
            "databricks": {"host": "https://example.databricks.com"},
        }
        with patch("pydatalake._internal.connection_status.load_config", return_value=config):
            result = load_statuses()

        assert result[DATABRICKS] == ConnectionStatus.connected
        assert result[ATHENA] == ConnectionStatus.not_configured

    def test_save_calls_update_with_connections_section(self):
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value={}),
            patch("pydatalake._internal.connection_status.update") as mock_update,
        ):
            save_status(DATABRICKS, ConnectionStatus.connected)

        mock_update.assert_called_once_with({"connections": {"databricks": "connected"}})

    def test_save_status_default_does_not_stamp_authed(self):
        # Without stamp_authed (the query-path default), no authed_at is written --
        # a passive connection check must not look like a real login.
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value={}),
            patch("pydatalake._internal.connection_status.update") as mock_update,
        ):
            save_status(ATHENA, ConnectionStatus.connected)

        section = mock_update.call_args.args[0]["connections"]
        assert section == {"athena": "connected"}
        assert "athena_authed_at" not in section

    def test_save_status_stamp_authed_writes_flat_timestamp(self):
        # A real auth event (stamp_authed=True) records <backend>_authed_at.
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value={}),
            patch("pydatalake._internal.connection_status.save_config") as mock_save_config,
        ):
            save_status(ATHENA, ConnectionStatus.connected, stamp_authed=True)

        section = mock_save_config.call_args.args[0]["connections"]
        assert section["athena"] == "connected"
        datetime.fromisoformat(section["athena_authed_at"])  # flat key, parses cleanly

    def test_stamp_authed_writes_even_when_status_unchanged(self):
        # An auth refresh re-affirms an already-connected backend; the stamp must
        # still be written (this is the common case for `pdl auth`).
        config = {"connections": {"athena": "connected"}, **_BOTH_CONFIGURED}
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value=config),
            patch("pydatalake._internal.connection_status.save_config") as mock_save_config,
        ):
            save_status(ATHENA, ConnectionStatus.connected, stamp_authed=True)

        section = mock_save_config.call_args.args[0]["connections"]
        assert "athena_authed_at" in section

    def test_stamp_authed_preserves_peer_timestamps(self):
        # Stamping one backend must not wipe another backend's flat timestamp key.
        prior = "2026-07-01T20:00:00+00:00"
        config = {"connections": {"databricks_authed_at": prior}, **_BOTH_CONFIGURED}
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value=config),
            patch("pydatalake._internal.connection_status.save_config") as mock_save_config,
        ):
            save_status(ATHENA, ConnectionStatus.connected, stamp_authed=True)

        section = mock_save_config.call_args.args[0]["connections"]
        assert section["databricks_authed_at"] == prior  # peer preserved
        assert "athena_authed_at" in section

    def test_stamp_authed_prunes_obsolete_keys(self):
        # Self-heal installs written by the broken nested scheme + the stale
        # pre-#188 athena_refreshed_at.
        config = {
            "connections": {
                "athena": "connected",
                "authed_at": "{'bigquery': '2026-07-02T16:27:13+00:00'}",
                "athena_refreshed_at": "2026-07-01T21:22:34+00:00",
            },
            **_BOTH_CONFIGURED,
        }
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value=config),
            patch("pydatalake._internal.connection_status.save_config") as mock_save_config,
        ):
            save_status(ATHENA, ConnectionStatus.connected, stamp_authed=True)

        section = mock_save_config.call_args.args[0]["connections"]
        assert "authed_at" not in section
        assert "athena_refreshed_at" not in section
        assert "athena_authed_at" in section

    def test_stamp_authed_ignored_for_non_connected_status(self):
        # A non-connected status takes the plain update() path (no stamp, no prune).
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value={}),
            patch("pydatalake._internal.connection_status.update") as mock_update,
        ):
            save_status(ATHENA, ConnectionStatus.failed, stamp_authed=True)

        section = mock_update.call_args.args[0]["connections"]
        assert section == {"athena": "failed"}

    def test_save_status_swallows_oserror_from_write(self):
        # Recording connection health is best-effort and runs on the query hot
        # path -- a failed config write must not propagate and fail the query.
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value={}),
            patch(
                "pydatalake._internal.connection_status.update",
                side_effect=OSError("read-only file system"),
            ),
        ):
            save_status(ATHENA, ConnectionStatus.connected)  # must not raise

    def test_save_status_swallows_oserror_from_read(self):
        # The *read* is guarded too: a load_config OSError (lock / transient FS
        # error) on the hot path must be swallowed, not fail the calling query.
        with patch(
            "pydatalake._internal.connection_status.load_config",
            side_effect=OSError("lock contention"),
        ):
            save_status(ATHENA, ConnectionStatus.connected)  # must not raise
            save_status(ATHENA, ConnectionStatus.connected, stamp_authed=True)  # must not raise


class TestAllConnected:
    def test_true_when_both_connected(self):
        config = {
            "connections": {"databricks": "connected", "athena": "connected"},
            **_BOTH_CONFIGURED,
        }
        with patch("pydatalake._internal.connection_status.load_config", return_value=config):
            assert all_connected() is True

    def test_false_when_one_failed(self):
        config = {
            "connections": {"databricks": "connected", "athena": "failed"},
            **_BOTH_CONFIGURED,
        }
        with patch("pydatalake._internal.connection_status.load_config", return_value=config):
            assert all_connected() is False

    def test_true_when_not_configured(self):
        """not_configured is acceptable (e.g. Databricks-only teams)."""
        with patch("pydatalake._internal.connection_status.load_config", return_value={}):
            assert all_connected() is True

    def test_true_when_dbx_connected_athena_not_configured(self):
        config = {
            "connections": {"databricks": "connected"},
            "databricks": {"host": "https://example.databricks.com"},
        }
        with patch("pydatalake._internal.connection_status.load_config", return_value=config):
            assert all_connected() is True


class TestLoadStatusesDefensive:
    def test_corrupt_value_falls_back_to_not_configured(self):
        config = {
            "connections": {"databricks": "INVALID_VALUE", "athena": "connected"},
            **_BOTH_CONFIGURED,
        }
        with patch("pydatalake._internal.connection_status.load_config", return_value=config):
            result = load_statuses()

        assert result[DATABRICKS] == ConnectionStatus.not_configured
        assert result[ATHENA] == ConnectionStatus.connected


def _capture_console() -> tuple[RichConsole, StringIO]:
    buf = StringIO()
    c = RichConsole(file=buf, force_terminal=False, width=120)
    return c, buf


class TestPrintStatusPanel:
    def test_all_connected_force_false_no_output(self):
        config = {
            "connections": {"databricks": "connected", "athena": "connected"},
            **_BOTH_CONFIGURED,
        }
        c, buf = _capture_console()
        with patch("pydatalake._internal.connection_status.load_config", return_value=config):
            print_status_panel(c, force=False)
        assert buf.getvalue() == ""

    def test_all_connected_force_true_shows_panel(self):
        config = {
            "connections": {"databricks": "connected", "athena": "connected"},
            **_BOTH_CONFIGURED,
        }
        c, buf = _capture_console()
        with patch("pydatalake._internal.connection_status.load_config", return_value=config):
            print_status_panel(c, force=True)
        output = buf.getvalue()
        assert "Connections" in output
        assert "connected" in output
        assert "Databricks" in output
        assert "AWS" in output

    def test_one_failed_force_false_shows_panel(self):
        config = {
            "connections": {"databricks": "connected", "athena": "failed"},
            **_BOTH_CONFIGURED,
        }
        c, buf = _capture_console()
        with patch("pydatalake._internal.connection_status.load_config", return_value=config):
            print_status_panel(c, force=False)
        output = buf.getvalue()
        assert "Connections" in output
        assert "failed" in output
        assert "pydatalake auth --connection aws" in output
        assert "AWS" in output

    def test_both_not_configured_no_panel(self):
        """not_configured alone does not trigger the panel (DBX-only teams)."""
        c, buf = _capture_console()
        with patch("pydatalake._internal.connection_status.load_config", return_value={}):
            print_status_panel(c, force=False)
        assert buf.getvalue() == ""

    def test_both_not_configured_force_shows_panel(self):
        c, buf = _capture_console()
        with patch("pydatalake._internal.connection_status.load_config", return_value={}):
            print_status_panel(c, force=True)
        output = buf.getvalue()
        assert "not configured" in output
        assert "pydatalake login" in output

    def test_mixed_not_configured_and_failed_shows_auth_hint(self):
        config = {
            "connections": {"databricks": "failed"},
            "databricks": {"host": "https://example.databricks.com"},
        }
        c, buf = _capture_console()
        with patch("pydatalake._internal.connection_status.load_config", return_value=config):
            print_status_panel(c, force=False)
        output = buf.getvalue()
        # Failed backend takes priority: a failed Databricks always yields the auth hint,
        # even when other backends (AWS, BigQuery) are merely not_configured.
        assert "pydatalake auth --connection databricks" in output


class TestPrintStatusPanelAuthedAgo:
    def test_connected_backends_show_authed_ago(self):
        # The panel shows a uniform "(authed Xh ago)" suffix for every connected
        # backend -- no expiry/refresh countdown.
        config = {
            "connections": {
                "databricks": "connected",
                "athena": "connected",
                "databricks_authed_at": (datetime.now(tz=UTC) - timedelta(hours=3)).isoformat(),
                "athena_authed_at": (datetime.now(tz=UTC) - timedelta(minutes=42)).isoformat(),
            },
            **_BOTH_CONFIGURED,
        }
        c, buf = _capture_console()
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value=config),
            patch("pydatalake.dbx._config.load_config", return_value=config),
            patch("pydatalake.cli._internal.token_expiry.load_config", return_value=config),
        ):
            print_status_panel(c, force=True)
        output = buf.getvalue()
        assert "authed 3h ago" in output
        assert "authed 42m ago" in output
        # The old expiry/refresh phrasing is gone from the panel.
        assert "refreshes in" not in output
        assert "expires in" not in output
        assert "expired" not in output

    def test_connected_without_stamp_shows_no_suffix(self):
        # A connected backend with no recorded authed_at shows no suffix.
        config = {
            "connections": {"databricks": "connected", "athena": "connected"},
            **_BOTH_CONFIGURED,
        }
        c, buf = _capture_console()
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value=config),
            patch("pydatalake.dbx._config.load_config", return_value=config),
            patch("pydatalake.cli._internal.token_expiry.load_config", return_value=config),
        ):
            print_status_panel(c, force=True)
        output = buf.getvalue()
        assert "authed" not in output
        assert "expired" not in output

    def test_failed_backend_shows_no_authed_suffix(self):
        # Only connected backends query/display authed_ago.
        config = {
            "connections": {"databricks": "failed", "athena": "connected"},
            **_BOTH_CONFIGURED,
        }
        c, _ = _capture_console()
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value=config),
            patch("pydatalake.dbx._config.load_config", return_value=config),
            patch(
                "pydatalake.cli._internal.connection_status.format_authed_ago",
                return_value="1h ago",
            ) as mock_fmt,
        ):
            print_status_panel(c, force=True)
        # Only the connected (athena) backend should have queried authed_ago.
        assert mock_fmt.call_count == 1


class TestIsHelpInvocation:
    def test_bare_pydatalake(self):
        with patch("sys.argv", ["pydatalake"]):
            assert _is_help_invocation() is True

    def test_pydatalake_help(self):
        with patch("sys.argv", ["pydatalake", "--help"]):
            assert _is_help_invocation() is True

    def test_pydatalake_subcommand(self):
        with patch("sys.argv", ["pydatalake", "query", "SELECT 1"]):
            assert _is_help_invocation() is False

    def test_pydatalake_login(self):
        with patch("sys.argv", ["pydatalake", "login"]):
            assert _is_help_invocation() is False

    def test_pydatalake_h(self):
        with patch("sys.argv", ["pydatalake", "-h"]):
            assert _is_help_invocation() is True


class TestPrintInfoFooter:
    def test_prints_how_it_works(self):
        c, buf = _capture_console()
        print_info_footer(c)
        output = buf.getvalue()
        assert "How it works" in output

    def test_prints_docs_link(self):
        c, buf = _capture_console()
        print_info_footer(c)
        output = buf.getvalue()
        assert "github.com" in output

    def test_prints_support_link(self):
        c, buf = _capture_console()
        print_info_footer(c)
        output = buf.getvalue()
        assert "/issues" in output

    def test_links_can_be_overridden(self, monkeypatch):
        from pydatalake import _constants

        monkeypatch.setattr(_constants, "DOCS_URL", "https://docs.example.com")
        monkeypatch.setattr(_constants, "SUPPORT_URL", "#help-channel")
        c, buf = _capture_console()
        print_info_footer(c)
        output = buf.getvalue()
        assert "https://docs.example.com" in output
        assert "#help-channel" in output
        assert "github.com" not in output


class TestStatusCommand:
    def test_status_all_connected_exits_0(self):
        config = {
            "connections": {"databricks": "connected", "athena": "connected"},
            **_BOTH_CONFIGURED,
        }
        with patch("pydatalake._internal.connection_status.load_config", return_value=config):
            from pydatalake.cli.maintenance.status import status

            status()  # should not raise

    def test_status_one_failed_exits_1(self):
        import typer

        config = {
            "connections": {"databricks": "connected", "athena": "failed"},
            **_BOTH_CONFIGURED,
        }
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value=config),
            pytest.raises(typer.Exit) as exc,
        ):
            from pydatalake.cli.maintenance.status import status

            status()
        assert exc.value.exit_code == 1

    def test_status_not_configured_exits_0(self):
        """not_configured is acceptable — only failed triggers exit 1."""
        with patch("pydatalake._internal.connection_status.load_config", return_value={}):
            from pydatalake.cli.maintenance.status import status

            status()  # should not raise


_C = ConnectionStatus


class TestOverallStatus:
    def test_nothing_configured(self):
        statuses = {DATABRICKS: _C.not_configured, ATHENA: _C.not_configured}
        assert overall_status(statuses) == "not_configured"

    def test_all_configured_healthy(self):
        statuses = {DATABRICKS: _C.connected, ATHENA: _C.connected}
        assert overall_status(statuses) == "ok"

    def test_connected_plus_unconfigured_is_ok(self):
        """not_configured backends are ignored in the rollup."""
        statuses = {DATABRICKS: _C.connected, ATHENA: _C.not_configured}
        assert overall_status(statuses) == "ok"

    def test_one_failed_one_connected_is_partial(self):
        statuses = {DATABRICKS: _C.connected, ATHENA: _C.failed}
        assert overall_status(statuses) == "partial"

    def test_all_configured_failed(self):
        statuses = {DATABRICKS: _C.failed, ATHENA: _C.failed}
        assert overall_status(statuses) == "failed"

    def test_single_failed_rest_unconfigured_is_failed(self):
        statuses = {DATABRICKS: _C.failed, ATHENA: _C.not_configured}
        assert overall_status(statuses) == "failed"


class TestStatusPayload:
    def test_shape_and_states(self):
        statuses = {DATABRICKS: _C.failed, ATHENA: _C.not_configured, BIGQUERY: _C.not_configured}
        payload = status_payload(statuses)
        assert payload == {
            "status": "failed",
            "connections": {
                "databricks": {"state": "failed"},
                "athena": {"state": "not_configured"},
                "bigquery": {"state": "not_configured"},
            },
        }

    def test_expires_in_added_for_connected(self):
        statuses = {
            DATABRICKS: _C.connected,
            ATHENA: _C.not_configured,
            BIGQUERY: _C.not_configured,
        }
        with (
            patch(
                "pydatalake.cli._internal.connection_status.format_expires_in", return_value="23h"
            ),
            patch(
                "pydatalake.cli._internal.connection_status.format_authed_ago", return_value=None
            ),
        ):
            payload = status_payload(statuses)
        assert payload["connections"]["databricks"] == {"state": "connected", "expires_in": "23h"}

    def test_expires_in_omitted_when_unknown(self):
        statuses = {
            DATABRICKS: _C.connected,
            ATHENA: _C.not_configured,
            BIGQUERY: _C.not_configured,
        }
        with (
            patch(
                "pydatalake.cli._internal.connection_status.format_expires_in", return_value=None
            ),
            patch(
                "pydatalake.cli._internal.connection_status.format_authed_ago", return_value=None
            ),
        ):
            payload = status_payload(statuses)
        assert payload["connections"]["databricks"] == {"state": "connected"}

    def test_authed_ago_added_for_connected(self):
        statuses = {
            DATABRICKS: _C.not_configured,
            ATHENA: _C.connected,
            BIGQUERY: _C.not_configured,
        }
        with patch(
            "pydatalake.cli._internal.connection_status.format_authed_ago", return_value="3h ago"
        ):
            payload = status_payload(statuses)
        assert payload["connections"]["athena"] == {"state": "connected", "authed_ago": "3h ago"}

    def test_authed_ago_omitted_for_non_connected(self):
        statuses = {
            DATABRICKS: _C.failed,
            ATHENA: _C.not_configured,
            BIGQUERY: _C.not_configured,
        }
        with patch(
            "pydatalake.cli._internal.connection_status.format_authed_ago", return_value="3h ago"
        ) as mock_authed:
            payload = status_payload(statuses)
        assert payload["connections"]["databricks"] == {"state": "failed"}
        mock_authed.assert_not_called()  # never queried for a non-connected backend


class TestStatusJsonCommand:
    def test_json_not_configured_exits_0(self, capsys):
        with patch("pydatalake._internal.connection_status.load_config", return_value={}):
            from pydatalake.cli.maintenance.status import status

            status(output_format="json")  # should not raise

        import json

        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "not_configured"
        assert payload["connections"]["databricks"]["state"] == "not_configured"

    def test_json_failed_exits_1(self, capsys):
        import typer

        config = {
            "connections": {"databricks": "connected", "athena": "failed"},
            **_BOTH_CONFIGURED,
        }
        with (
            patch("pydatalake._internal.connection_status.load_config", return_value=config),
            patch(
                "pydatalake.cli._internal.connection_status.format_expires_in", return_value=None
            ),
            pytest.raises(typer.Exit) as exc,
        ):
            from pydatalake.cli.maintenance.status import status

            status(output_format="json")

        assert exc.value.exit_code == 1

        import json

        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "partial"
        assert payload["connections"]["athena"]["state"] == "failed"


def test_bigquery_constant_and_membership():
    assert cs.BIGQUERY == "bigquery"
    assert cs.BIGQUERY in cs.ALL_CONNECTIONS


def test_bigquery_is_configured():
    config = {"bigquery": {"project": "my-gcp-project"}}
    assert cs._is_configured(config, cs.BIGQUERY) is True


def test_bigquery_not_configured_when_no_project():
    assert cs._is_configured({"bigquery": {}}, cs.BIGQUERY) is False


class TestAuthedAtRealRoundTrip:
    """End-to-end through the REAL TOML serializer (no save_config mock).

    This is the regression guard for the #189 bug: the nested-sub-table scheme
    serialized to a stringified dict that read back as ``None``. These tests
    write via the real ``save_config`` and read via the real ``load_config`` so a
    serialization break can never pass again.
    """

    def _seed(self, tmp_path, initial=""):
        import pydatalake.dbx._config as dbx_config

        cfg = tmp_path / ".pydatalake.toml"
        if initial:
            cfg.write_text(initial)
        return patch.object(dbx_config, "CONFIG_PATH", cfg), cfg

    def test_three_backends_round_trip_no_clobber(self, tmp_path):
        from pydatalake.cli._internal import token_expiry as te

        # All three backends must be configured so their statuses/stamps persist.
        base = (
            "[databricks]\nhost = "
            '"https://x.databricks.com"\n'
            "[athena]\naws_account_id = "
            '"1"\naws_role = "r"\n'
            "[bigquery]\nproject = "
            '"p"\n'
        )
        patcher, _ = self._seed(tmp_path, base)
        with patcher:
            cs.mark_authenticated(cs.DATABRICKS)
            cs.mark_authenticated(cs.ATHENA)
            cs.mark_authenticated(cs.BIGQUERY)
            # Every backend must read back a real timestamp — proves no clobber
            # and real serialization.
            for backend in (cs.DATABRICKS, cs.ATHENA, cs.BIGQUERY):
                assert te.authed_at(backend) is not None
                assert te.format_authed_ago(backend) == "<1m ago"

    def test_stamp_self_heals_corrupt_and_stale_keys(self, tmp_path):
        from pydatalake.cli._internal import token_expiry as te

        # The exact corruption the user found on disk, plus the stale pre-#188 key.
        corrupt = (
            "[athena]\naws_account_id = "
            '"1"\naws_role = "r"\n'
            "[connections]\n"
            'athena = "connected"\n'
            "athena_refreshed_at = "
            '"2026-07-01T21:22:34+00:00"\n'
            "authed_at = "
            "\"{'bigquery': '2026-07-02T16:27:13+00:00'}\"\n"
        )
        patcher, cfg = self._seed(tmp_path, corrupt)
        with patcher:
            cs.mark_authenticated(cs.ATHENA)
            on_disk = cfg.read_text()
            assert "{'bigquery'" not in on_disk  # corrupt nested-dict string pruned
            assert "\nauthed_at =" not in on_disk  # the bare corrupt key is gone
            assert "athena_refreshed_at" not in on_disk  # stale key pruned
            assert "athena_authed_at =" in on_disk  # real flat key written
            assert te.authed_at(cs.ATHENA) is not None  # and it reads back
