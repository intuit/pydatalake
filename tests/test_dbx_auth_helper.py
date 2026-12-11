"""Tests for the Databricks auth error detection helper."""

from unittest.mock import MagicMock, patch

import pytest

from pydatalake.cli._internal.connection_status import DATABRICKS, ConnectionStatus
from pydatalake.dbx import _auth as _auth_mod
from pydatalake.dbx._auth import (
    _USER_MESSAGE,
    raise_if_auth_error,
    refresh_databricks_silently,
)
from pydatalake.exceptions import AuthenticationError


def _reset_lazy(proxy) -> None:
    """Clear a lazy_import proxy's cached module so sys.modules is re-read."""
    object.__setattr__(proxy, "_module", None)


class TestRaiseIfAuthError:
    def test_matches_cannot_configure(self):
        exc = Exception(
            "default auth: cannot configure default credentials, please check "
            "https://docs.databricks.com/en/dev-tools/auth.html"
        )
        with pytest.raises(AuthenticationError, match="expired or are not configured"):
            raise_if_auth_error(exc)

    def test_matches_default_auth(self):
        exc = Exception("default auth: some other error")
        with pytest.raises(AuthenticationError):
            raise_if_auth_error(exc)

    def test_matches_token_expired(self):
        exc = Exception("token expired")
        with pytest.raises(AuthenticationError):
            raise_if_auth_error(exc)

    def test_matches_invalid_access_token(self):
        exc = Exception("invalid access token")
        with pytest.raises(AuthenticationError):
            raise_if_auth_error(exc)

    def test_case_insensitive(self):
        exc = Exception("DEFAULT AUTH: Cannot Configure Default Credentials")
        with pytest.raises(AuthenticationError):
            raise_if_auth_error(exc)

    def test_preserves_cause(self):
        original = Exception("default auth: cannot configure default credentials")
        with pytest.raises(AuthenticationError) as exc_info:
            raise_if_auth_error(original)
        assert exc_info.value.__cause__ is original

    def test_non_auth_error_passes_through(self):
        exc = RuntimeError("table not found")
        raise_if_auth_error(exc)  # should not raise

    def test_user_message_mentions_pydatalake_auth(self):
        assert "pydatalake auth --connection databricks" in _USER_MESSAGE

    def test_user_message_includes_troubleshooting_steps(self):
        assert "pydatalake login" in _USER_MESSAGE
        assert "token-cache.json" in _USER_MESSAGE


class TestRaiseIfAuthErrorSavesStatus:
    def test_saves_failed_on_hard_error(self):
        # "cannot configure default credentials" means the refresh token is gone.
        exc = Exception("default auth: cannot configure default credentials")
        with (
            patch("pydatalake.dbx._auth.save_status") as mock_save,
            pytest.raises(AuthenticationError),
        ):
            raise_if_auth_error(exc)

        mock_save.assert_called_once_with(DATABRICKS, ConnectionStatus.failed)

    def test_soft_error_raises_but_does_not_persist_failed(self):
        # A lapsed access token heals on the next request via the refresh token,
        # so it must raise (this query has no token) but never stick "failed".
        for message in ("token expired", "invalid access token"):
            exc = Exception(message)
            with (
                patch("pydatalake.dbx._auth.save_status") as mock_save,
                pytest.raises(AuthenticationError),
            ):
                raise_if_auth_error(exc)

            mock_save.assert_not_called()

    def test_does_not_save_on_non_auth_error(self):
        exc = RuntimeError("table not found")
        with patch("pydatalake.dbx._auth.save_status") as mock_save:
            raise_if_auth_error(exc)

        mock_save.assert_not_called()


class TestAmbiguousProfileError:
    """The duplicate-host ``.databrickscfg`` failure gets its own actionable message."""

    # The real SDK/CLI error (an old databricks-sdk that omits ``--profile``).
    _AMBIGUOUS_EXC = Exception(
        "default auth: databricks-cli: cannot get access token: Error: pydatalake and "
        "MYPROFILE match https://host in ~/.databrickscfg. "
        "Use --profile to specify which profile to use"
    )

    def test_message_is_actionable_not_generic_reauth(self):
        # Patch the name where _auth looks it up (bound at import), and use a
        # sentinel distinct from DEFAULT_DBX_PROFILE so the assertion can't pass
        # by coincidence against the real config or the default.
        with (
            patch("pydatalake.dbx._auth._config_get", return_value="my-configured-profile"),
            pytest.raises(AuthenticationError) as exc_info,
        ):
            raise_if_auth_error(self._AMBIGUOUS_EXC)

        message = str(exc_info.value)
        # Names the colliding profile and the duplicate-.databrickscfg cause.
        assert "my-configured-profile" in message
        assert "~/.databrickscfg" in message
        assert "databricks-sdk>=0.100.0" in message
        # Must NOT fall through to the generic "re-authenticate" text.
        assert "pydatalake auth --connection databricks" not in message

    def test_falls_back_to_default_profile_when_unset(self):
        from pydatalake._constants import DEFAULT_DBX_PROFILE

        with (
            patch("pydatalake.dbx._auth._config_get", return_value=None),
            pytest.raises(AuthenticationError) as exc_info,
        ):
            raise_if_auth_error(self._AMBIGUOUS_EXC)

        assert DEFAULT_DBX_PROFILE in str(exc_info.value)

    def test_preserves_cause(self):
        with pytest.raises(AuthenticationError) as exc_info:
            raise_if_auth_error(self._AMBIGUOUS_EXC)
        assert exc_info.value.__cause__ is self._AMBIGUOUS_EXC

    def test_persists_failed_status(self):
        with (
            patch("pydatalake.dbx._auth.save_status") as mock_save,
            pytest.raises(AuthenticationError),
        ):
            raise_if_auth_error(self._AMBIGUOUS_EXC)

        mock_save.assert_called_once_with(DATABRICKS, ConnectionStatus.failed)


class TestRefreshDatabricksSilently:
    """The non-raising silent-refresh probe (no browser, no side effects)."""

    def _mock_sdk(self, *, token=None, authenticate=None):
        """Build a fake ``databricks.sdk`` whose WorkspaceClient(...).config is stubbed."""
        cfg = MagicMock()
        cfg.token = token
        if authenticate is not None:
            cfg.authenticate = authenticate
        mock_wc = MagicMock()
        mock_wc.config = cfg
        mock_sdk = MagicMock()
        mock_sdk.WorkspaceClient.return_value = mock_wc
        return mock_sdk

    def test_success_via_existing_token(self):
        mock_sdk = self._mock_sdk(token="tok-abc")
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _reset_lazy(_auth_mod.dbx_sdk)
            assert refresh_databricks_silently("https://myorg.databricks.com", "DEFAULT") is True
        mock_sdk.WorkspaceClient.assert_called_once_with(
            host="https://myorg.databricks.com", profile="DEFAULT"
        )

    def test_success_via_authenticate(self):
        mock_sdk = self._mock_sdk(
            token=None, authenticate=MagicMock(return_value={"Authorization": "Bearer x"})
        )
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _reset_lazy(_auth_mod.dbx_sdk)
            assert refresh_databricks_silently("https://myorg.databricks.com") is True

    def test_normalizes_bare_hostname(self):
        mock_sdk = self._mock_sdk(token="tok-abc")
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _reset_lazy(_auth_mod.dbx_sdk)
            refresh_databricks_silently("myorg.databricks.com")
        mock_sdk.WorkspaceClient.assert_called_once_with(
            host="https://myorg.databricks.com", profile=None
        )

    def test_http_host_normalized_not_doubled(self):
        # Regression: an http:// host must resolve to a valid https:// URL,
        # never https://http://… (which would silently fail the refresh).
        mock_sdk = self._mock_sdk(token="tok-abc")
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _reset_lazy(_auth_mod.dbx_sdk)
            refresh_databricks_silently("http://myorg.databricks.com")
        mock_sdk.WorkspaceClient.assert_called_once_with(
            host="https://myorg.databricks.com", profile=None
        )

    def test_failure_returns_false_and_never_raises_or_saves(self):
        mock_sdk = self._mock_sdk(
            token=None,
            authenticate=MagicMock(side_effect=Exception("cannot configure default credentials")),
        )
        with (
            patch.dict("sys.modules", {"databricks.sdk": mock_sdk}),
            patch("pydatalake.dbx._auth.save_status") as mock_save,
        ):
            _reset_lazy(_auth_mod.dbx_sdk)
            assert refresh_databricks_silently("https://myorg.databricks.com") is False
        mock_save.assert_not_called()

    def test_sdk_missing_returns_false(self):
        with patch.dict("sys.modules", {"databricks.sdk": None}):
            _reset_lazy(_auth_mod.dbx_sdk)
            assert refresh_databricks_silently("https://myorg.databricks.com") is False


class TestPureClassifiers:
    """``hard_auth_error_kind`` / ``is_network_error`` never persist or raise."""

    @pytest.mark.parametrize(
        ("message", "kind"),
        [
            ("default auth: cannot configure default credentials", "expired"),
            ("default auth: ... use --profile to specify which profile", "ambiguous"),
            ("Invalid access token", None),
            ("some unrelated failure", None),
        ],
    )
    def test_hard_auth_error_kind(self, message: str, kind: str | None) -> None:
        with patch.object(_auth_mod, "save_status") as save:
            assert _auth_mod.hard_auth_error_kind(Exception(message)) == kind
        save.assert_not_called()

    @pytest.mark.parametrize(
        ("message", "expected"),
        [
            ("default auth: dial tcp: lookup host: no such host", True),
            ("Read timed out", True),
            ("default auth: read tcp: connection reset by peer", True),
            ("default auth: refresh token is invalid", False),
        ],
    )
    def test_is_network_error(self, message: str, expected: bool) -> None:
        assert _auth_mod.is_network_error(Exception(message)) is expected

    def test_wrapped_network_error_matches_both(self) -> None:
        """Callers must check ``is_network_error`` first."""
        exc = Exception("default auth: dial tcp: lookup host: no such host")
        assert _auth_mod.is_network_error(exc)
        assert _auth_mod.hard_auth_error_kind(exc) == "expired"
