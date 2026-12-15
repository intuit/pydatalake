"""Tests for auth module."""

import sys
from unittest.mock import Mock, patch

import pytest
from botocore.client import BaseClient
from botocore.exceptions import ClientError, EndpointConnectionError, NoCredentialsError

import pydatalake.auth as auth_mod
from pydatalake.auth import (
    aws_credential_state,
    is_authenticated,
    session_profile,
    validate_credentials,
)
from pydatalake.exceptions import AuthenticationError


class TestIsAuthenticated:
    """Test the is_authenticated function."""

    @patch("boto3.Session")
    def test_is_authenticated_valid_credentials(self, mock_session):
        """Test when credentials are valid."""
        # Setup mock
        mock_sts = Mock()
        mock_sts.get_caller_identity.return_value = {"UserId": "test-user"}
        mock_session.return_value.client.return_value = mock_sts

        # Test
        result = is_authenticated("test-profile")

        # Assertions
        assert result is True
        mock_session.assert_called_once_with(profile_name="test-profile")
        mock_sts.get_caller_identity.assert_called_once()

    @patch("boto3.Session")
    def test_is_authenticated_no_credentials(self, mock_session):
        """Test when no credentials are available."""
        # Setup mock to raise NoCredentialsError
        mock_session.return_value.client.side_effect = NoCredentialsError()

        # Test
        result = is_authenticated()

        # Assertions
        assert result is False

    @patch("boto3.Session")
    def test_is_authenticated_client_error(self, mock_session):
        """Test when AWS client returns an error."""
        # Setup mock to raise ClientError
        mock_sts = Mock()
        mock_sts.get_caller_identity.side_effect = ClientError(
            error_response={"Error": {"Code": "AccessDenied"}}, operation_name="GetCallerIdentity"
        )
        mock_session.return_value.client.return_value = mock_sts

        # Test
        result = is_authenticated()

        # Assertions
        assert result is False

    @patch("boto3.Session")
    def test_is_authenticated_transient_error_presumed_valid(self, mock_session):
        """A transient/network error presumes the credentials are still valid."""
        from botocore.exceptions import EndpointConnectionError

        mock_sts = Mock()
        mock_sts.get_caller_identity.side_effect = EndpointConnectionError(
            endpoint_url="https://sts.amazonaws.com"
        )
        mock_session.return_value.client.return_value = mock_sts

        # A brief network blip must NOT report the credentials as invalid.
        assert is_authenticated() is True

    @patch("boto3.Session")
    def test_is_authenticated_expired_token_reports_invalid(self, mock_session):
        """A genuine ExpiredToken error reports the credentials as invalid."""
        mock_sts = Mock()
        mock_sts.get_caller_identity.side_effect = ClientError(
            error_response={"Error": {"Code": "ExpiredToken"}}, operation_name="GetCallerIdentity"
        )
        mock_session.return_value.client.return_value = mock_sts

        assert is_authenticated() is False

    @patch("boto3.Session")
    def test_is_authenticated_unexpected_error_presumed_valid(self, mock_session):
        """A non-credential exception presumes valid rather than forcing re-auth."""
        mock_session.side_effect = Exception("Unexpected error")

        # Unknown/unexpected errors are treated as transient — presume valid.
        assert is_authenticated() is True

    @patch("boto3.Session")
    def test_is_authenticated_credential_provider_error_reports_invalid(self, mock_session):
        """A credential-provider error (not ClientError/NoCredentials) reports invalid."""
        from botocore.exceptions import ProfileNotFound

        mock_session.side_effect = ProfileNotFound(profile="default")

        # A real config/credential failure must NOT be presumed valid.
        assert is_authenticated() is False


class TestAwsCredentialState:
    """``aws_credential_state`` keeps "unreachable" distinct from "valid"."""

    @patch("boto3.Session")
    def test_valid(self, mock_session):
        mock_session.return_value.client.return_value.get_caller_identity.return_value = {}
        assert aws_credential_state("p") == "valid"

    @patch("boto3.Session")
    def test_invalid(self, mock_session):
        mock_session.return_value.client.return_value.get_caller_identity.side_effect = ClientError(
            error_response={"Error": {"Code": "ExpiredToken"}},
            operation_name="GetCallerIdentity",
        )
        assert aws_credential_state() == "invalid"

    @patch("boto3.Session")
    def test_unreachable(self, mock_session):
        mock_session.return_value.client.return_value.get_caller_identity.side_effect = (
            EndpointConnectionError(endpoint_url="https://sts.amazonaws.com")
        )
        assert aws_credential_state() == "unreachable"

    def test_unavailable_without_boto3(self):
        with patch.dict(sys.modules, {"boto3": None}):
            assert aws_credential_state() == "unavailable"
            assert is_authenticated() is False


class TestIsExpiredAwsCredentialsError:
    """Classification of AWS errors into genuine-credential vs transient."""

    def test_client_error_credential_codes(self):
        from botocore.exceptions import ClientError

        from pydatalake.auth import is_expired_aws_credentials_error

        for code in ("ExpiredToken", "InvalidClientTokenId", "AccessDenied"):
            exc = ClientError({"Error": {"Code": code}}, "GetCallerIdentity")
            assert is_expired_aws_credentials_error(exc) is True

    def test_credential_provider_errors(self):
        from botocore.exceptions import NoCredentialsError, ProfileNotFound

        from pydatalake.auth import is_expired_aws_credentials_error

        assert is_expired_aws_credentials_error(NoCredentialsError()) is True
        assert is_expired_aws_credentials_error(ProfileNotFound(profile="default")) is True

    def test_transient_errors_not_credential(self):
        from botocore.exceptions import EndpointConnectionError, ReadTimeoutError

        from pydatalake.auth import is_expired_aws_credentials_error

        assert (
            is_expired_aws_credentials_error(ReadTimeoutError(endpoint_url="https://sts")) is False
        )
        assert (
            is_expired_aws_credentials_error(EndpointConnectionError(endpoint_url="https://sts"))
            is False
        )

    def test_throttling_client_error_not_credential(self):
        from botocore.exceptions import ClientError

        from pydatalake.auth import is_expired_aws_credentials_error

        exc = ClientError({"Error": {"Code": "Throttling"}}, "GetCallerIdentity")
        assert is_expired_aws_credentials_error(exc) is False


class TestValidateCredentials:
    """Tests for validate_credentials()."""

    def test_returns_silently_when_credentials_valid(self):
        with patch.object(auth_mod, "is_authenticated", return_value=True):
            validate_credentials()  # must not raise

    def test_raises_when_no_credentials(self):
        with patch.object(auth_mod, "is_authenticated", return_value=False):
            with pytest.raises(AuthenticationError, match="No valid AWS credentials"):
                validate_credentials()

    def test_error_names_the_profile(self):
        with patch.object(auth_mod, "is_authenticated", return_value=False):
            with pytest.raises(AuthenticationError, match="'my-profile'"):
                validate_credentials(aws_profile="my-profile")

    def test_error_includes_expected_account_and_role(self):
        with patch.object(auth_mod, "is_authenticated", return_value=False):
            with pytest.raises(AuthenticationError, match="000000000000/my_role"):
                validate_credentials("000000000000", "my_role")

    def test_refresher_invoked_when_credentials_missing(self):
        refresher = Mock()
        # Invalid first, valid after the refresher runs.
        with (
            patch.object(auth_mod, "is_authenticated", side_effect=[False, True]),
            patch.object(auth_mod, "credential_refresher", refresher),
        ):
            validate_credentials("000000000000", "my_role", "p")
        refresher.assert_called_once_with(
            aws_profile="p", aws_account_id="000000000000", aws_role="my_role", force=False
        )

    def test_refresher_not_invoked_when_credentials_valid(self):
        refresher = Mock()
        with (
            patch.object(auth_mod, "is_authenticated", return_value=True),
            patch.object(auth_mod, "credential_refresher", refresher),
        ):
            validate_credentials()
        refresher.assert_not_called()

    def test_force_auth_invokes_refresher_even_when_valid(self):
        refresher = Mock()
        with (
            patch.object(auth_mod, "is_authenticated", return_value=True),
            patch.object(auth_mod, "credential_refresher", refresher),
        ):
            validate_credentials(aws_profile="p", force_auth=True)
        refresher.assert_called_once_with(
            aws_profile="p", aws_account_id=None, aws_role=None, force=True
        )

    def test_raises_when_refresher_does_not_help(self):
        refresher = Mock()
        with (
            patch.object(auth_mod, "is_authenticated", return_value=False),
            patch.object(auth_mod, "credential_refresher", refresher),
        ):
            with pytest.raises(AuthenticationError):
                validate_credentials()
        refresher.assert_called_once()


class TestDefaultProfile:
    """The default profile means boto3's standard credential chain."""

    @pytest.mark.parametrize(("aws_profile", "expected"), [("default", None), ("corp", "corp")])
    def test_session_profile(self, aws_profile, expected):
        assert session_profile(aws_profile) == expected

    def test_environment_credentials_without_a_default_profile(self, monkeypatch, tmp_path):
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-key")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.delenv("AWS_PROFILE", raising=False)
        monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
        monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
        with patch.object(BaseClient, "_make_api_call", return_value={}):
            assert aws_credential_state() == "valid"

    def test_error_names_no_profile_for_the_default(self):
        with patch.object(auth_mod, "is_authenticated", return_value=False):
            with pytest.raises(AuthenticationError) as excinfo:
                validate_credentials()
        assert "profile" not in str(excinfo.value)
        assert "`aws sso login`" in str(excinfo.value)


class TestCredentialValidator:
    """A site can replace the whole check."""

    @pytest.mark.parametrize("force_auth", [True, False])
    def test_validator_replaces_the_probe_and_the_refresher(self, monkeypatch, force_auth):
        validator, refresher = Mock(), Mock()
        monkeypatch.setattr(auth_mod, "credential_validator", validator)
        monkeypatch.setattr(auth_mod, "credential_refresher", refresher)
        with patch.object(auth_mod, "is_authenticated") as probe:
            validate_credentials("000000000000", "my_role", "p", force_auth=force_auth)
        validator.assert_called_once_with(
            aws_profile="p", aws_account_id="000000000000", aws_role="my_role", force=force_auth
        )
        probe.assert_not_called()
        refresher.assert_not_called()

    def test_validator_errors_reach_the_caller(self, monkeypatch):
        monkeypatch.setattr(
            auth_mod, "credential_validator", Mock(side_effect=OSError("no helper"))
        )
        with pytest.raises(OSError, match="no helper"):
            validate_credentials()


def test_default_profile_can_be_passed_by_name(monkeypatch):
    import pydatalake._constants as constants

    assert session_profile("default") is None
    monkeypatch.setattr(constants, "DEFAULT_PROFILE_USES_CREDENTIAL_CHAIN", False)
    assert session_profile("default") == "default"
    assert session_profile("corp") == "corp"
