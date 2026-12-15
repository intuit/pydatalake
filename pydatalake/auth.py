"""AWS credential checks for the Athena and DuckDB backends.

pydatalake does not implement its own AWS login. Credentials come from the
standard boto3 chain -- an AWS profile, SSO, environment variables, or an
instance/container role -- so anything the AWS CLI can authenticate, pydatalake
can use.

:func:`validate_credentials` is the hook backends call before issuing a
request. Here it only *verifies* credentials and raises an actionable error if
they are missing or expired; it never launches a login flow. Deployments that
wrap a corporate SSO helper can set :data:`credential_refresher` to a callable
that refreshes credentials in place, or :data:`credential_validator` to replace
the check.
"""

import logging
from collections.abc import Callable
from typing import Literal

from pydatalake import _constants
from pydatalake._constants import DEFAULT_AWS_PROFILE
from pydatalake.exceptions import AuthenticationError

_logger = logging.getLogger(__name__)

# Bound the STS liveness probe so a cold/slow first call (DNS/TLS/proxy warmup)
# fails fast instead of hanging.
_STS_TIMEOUT_SECONDS = 5

# Optional hook for environments with a bespoke credential helper (corporate
# SSO, a broker CLI, ...). When set, :func:`validate_credentials` calls it after
# finding credentials absent or expired, then re-probes once. It is called with
# the keyword arguments ``aws_profile``, ``aws_account_id``, ``aws_role`` and
# ``force``; see the site customization guide.
credential_refresher: Callable[..., None] | None = None

# Optional replacement for the whole check, for a site whose credential helper is
# the source of truth. When set, :func:`validate_credentials` only calls it, with
# the same keyword arguments as ``credential_refresher``: no probe, no refresher.
credential_validator: Callable[..., None] | None = None

# AWS error codes that mean the credentials themselves are genuinely bad -- a real
# re-auth is required. Anything else an STS probe can raise (connection/read
# timeouts, endpoint-unreachable, throttling) is transient: the credentials are
# presumed still valid, so it must NOT flip the connection status to ``failed``.
_AWS_CREDENTIAL_ERROR_CODES = frozenset(
    {
        "ExpiredToken",
        "ExpiredTokenException",
        "InvalidClientTokenId",
        "SignatureDoesNotMatch",
        "AccessDenied",
        "AccessDeniedException",
        "UnrecognizedClientException",
    }
)


def is_expired_aws_credentials_error(exc: BaseException) -> bool:
    """Return ``True`` only for genuine AWS credential/auth failures.

    Distinguishes "the credentials are expired/invalid/absent" (a real re-auth is
    needed) from a transient or operational error — connection or read timeout,
    unreachable endpoint, throttling — where the credentials are still fine and
    AWS was merely briefly unreachable or slow. Callers use this so a transient
    probe failure does not flip the stored connection status to ``failed``.

    Parameters
    ----------
    exc : BaseException
        The exception raised by an STS/AWS call.

    Returns
    -------
    bool
        ``True`` if *exc* indicates the credentials themselves are unusable.
    """
    try:
        import botocore.exceptions as be
    except ImportError:
        # botocore absent: fall back to a conservative string match.
        return "expiredtoken" in str(exc).lower()

    # Missing / malformed / unretrievable credentials or SSO token — all mean a
    # real re-auth is required, and none present as a ``ClientError``.
    credential_provider_errors = tuple(
        cls
        for name in (
            "NoCredentialsError",
            "PartialCredentialsError",
            "CredentialRetrievalError",
            "TokenRetrievalError",
            "ProfileNotFound",
            "UnauthorizedSSOTokenError",
            "SSOTokenLoadError",
        )
        if (cls := getattr(be, name, None)) is not None
    )
    if isinstance(exc, credential_provider_errors):
        return True
    if isinstance(exc, be.ClientError):
        return exc.response.get("Error", {}).get("Code", "") in _AWS_CREDENTIAL_ERROR_CODES
    return False


AwsCredentialState = Literal["valid", "invalid", "unreachable", "unavailable"]


def session_profile(aws_profile: str) -> str | None:
    """Return the ``profile_name`` to give ``boto3.Session`` for *aws_profile*.

    The default profile maps to ``None`` so boto3 uses its standard credential
    chain (environment variables, ``AWS_PROFILE``, ``~/.aws``, instance role)
    instead of requiring a ``default`` profile to exist. A site can switch this
    off with ``_constants.DEFAULT_PROFILE_USES_CREDENTIAL_CHAIN``.
    """
    uses_chain = _constants.DEFAULT_PROFILE_USES_CREDENTIAL_CHAIN
    return None if uses_chain and aws_profile == DEFAULT_AWS_PROFILE else aws_profile


def aws_credential_state(aws_profile: str = DEFAULT_AWS_PROFILE) -> AwsCredentialState:
    """Probe AWS credentials with a time-bounded STS call, without triggering a login.

    Parameters
    ----------
    aws_profile : str, default="default"
        AWS profile whose credentials are probed. ``"default"`` uses the standard
        boto3 credential chain.

    Returns
    -------
    AwsCredentialState
        ``"valid"`` if STS accepted the credentials, ``"invalid"`` if they are
        expired, invalid or absent, ``"unreachable"`` if the probe failed for
        any other reason (timeout, network, throttling), or ``"unavailable"``
        if boto3 is not installed.
    """
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        return "unavailable"
    try:
        session = boto3.Session(profile_name=session_profile(aws_profile))
        sts_client = session.client(
            "sts",
            config=Config(
                connect_timeout=_STS_TIMEOUT_SECONDS,
                read_timeout=_STS_TIMEOUT_SECONDS,
                retries={"max_attempts": 1},
            ),
        )
        sts_client.get_caller_identity()
        return "valid"
    except Exception as exc:
        if is_expired_aws_credentials_error(exc):
            return "invalid"
        # Log only the exception type; the full object can carry SDK payloads.
        _logger.debug("Transient AWS auth probe error: %s", type(exc).__name__)
        return "unreachable"


def is_authenticated(aws_profile: str = DEFAULT_AWS_PROFILE) -> bool:
    """Return whether the credentials for *aws_profile* are usable.

    ``True`` for ``"valid"`` or ``"unreachable"`` (see :func:`aws_credential_state`),
    so a network blip never forces a re-auth.
    """
    return aws_credential_state(aws_profile) in ("valid", "unreachable")


def validate_credentials(
    aws_account_id: str | None = None,
    aws_role: str | None = None,
    aws_profile: str = DEFAULT_AWS_PROFILE,
    force_auth: bool = False,
) -> None:
    """Verify that usable AWS credentials are available for *aws_profile*.

    Credentials are resolved by the standard boto3 chain. This function does not
    log you in: if no valid credentials are found it raises, telling you how to
    obtain them. Set :data:`credential_refresher` to plug in a site-specific
    refresh helper, which is invoked once before the final check, or
    :data:`credential_validator` to replace the check altogether.

    Parameters
    ----------
    aws_account_id : str, optional
        Account the caller expects to be using. It is passed to
        :data:`credential_refresher` and included in the error message; it is
        not otherwise checked.
    aws_role : str, optional
        Role the caller expects to have assumed. Used as above.
    aws_profile : str, default="default"
        AWS profile whose credentials are checked.
    force_auth : bool, default=False
        Run :data:`credential_refresher` even when the current credentials
        still look valid, or pass ``force=True`` to :data:`credential_validator`.
        Ignored when neither is configured.

    Raises
    ------
    AuthenticationError
        If no valid credentials are available for *aws_profile*.
    """
    if credential_validator is not None:
        credential_validator(
            aws_profile=aws_profile,
            aws_account_id=aws_account_id,
            aws_role=aws_role,
            force=force_auth,
        )
        return

    if force_auth and credential_refresher is not None:
        credential_refresher(
            aws_profile=aws_profile, aws_account_id=aws_account_id, aws_role=aws_role, force=True
        )
    elif is_authenticated(aws_profile):
        return
    elif credential_refresher is not None:
        credential_refresher(
            aws_profile=aws_profile, aws_account_id=aws_account_id, aws_role=aws_role, force=False
        )

    if is_authenticated(aws_profile):
        return

    # str() guards against a caller passing a non-string (e.g. a config object):
    # a bad error message must never mask the underlying auth failure.
    parts = [str(p) for p in (aws_account_id, aws_role) if p]
    expected = f" (expected account/role: {'/'.join(parts)})" if parts else ""
    profile = session_profile(aws_profile)
    target = f" for profile {profile!r}" if profile else ""
    login = f"aws sso login --profile {profile}" if profile else "aws sso login"
    raise AuthenticationError(
        f"No valid AWS credentials{target}{expected}. "
        f"Run `{login}`, or set AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY, then try again."
    )
