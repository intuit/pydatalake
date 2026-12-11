"""AWS credential checks for the Athena and DuckDB backends.

pydatalake does not implement its own AWS login. Credentials come from the
standard boto3 chain -- an AWS profile, SSO, environment variables, or an
instance/container role -- so anything the AWS CLI can authenticate, pydatalake
can use.

:func:`validate_credentials` is the hook backends call before issuing a
request. Here it only *verifies* credentials and raises an actionable error if
they are missing or expired; it never launches a login flow. Deployments that
wrap a corporate SSO helper can set :data:`credential_refresher` to a callable
that refreshes credentials in place.
"""

import logging
from collections.abc import Callable

from pydatalake._constants import DEFAULT_AWS_PROFILE
from pydatalake.exceptions import AuthenticationError

_logger = logging.getLogger(__name__)

# Bound the STS liveness probe so a cold/slow first call (DNS/TLS/proxy warmup)
# fails fast instead of hanging.
_STS_TIMEOUT_SECONDS = 5

# Optional hook for environments with a bespoke credential helper (corporate
# SSO, a broker CLI, ...). When set, :func:`validate_credentials` calls it after
# finding credentials absent or expired, then re-probes once. It is called with
# the keyword arguments ``aws_profile``, ``aws_account_id`` and ``aws_role``; the
# last two may be ``None``.
credential_refresher: Callable[..., None] | None = None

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


def is_authenticated(aws_profile: str = "default") -> bool:
    """
    Check whether AWS credentials are usable, without triggering a login.

    A liveness probe (``sts:GetCallerIdentity``) bounded by
    :data:`_STS_TIMEOUT_SECONDS` so a cold/slow call fails fast. Credentials are
    presumed **valid** unless the probe fails with a *genuine* credential error
    (see :func:`is_expired_aws_credentials_error`): a transient/network error —
    timeout, unreachable endpoint, throttling — returns ``True`` rather than
    ``False``, so a brief blip never forces a needless re-auth or flips the
    stored status to ``failed``.

    Parameters
    ----------
    aws_profile : str, default="default"
        AWS profile name to check for valid credentials.

    Returns
    -------
    bool
        ``True`` if the credentials are valid (or presumed valid after a
        transient error); ``False`` only if boto3 is unavailable or the probe
        reports the credentials themselves are expired/invalid/absent.
    """
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        return False
    try:
        session = boto3.Session(profile_name=aws_profile)
        sts_client = session.client(
            "sts",
            config=Config(
                connect_timeout=_STS_TIMEOUT_SECONDS,
                read_timeout=_STS_TIMEOUT_SECONDS,
                retries={"max_attempts": 1},
            ),
        )
        sts_client.get_caller_identity()
        return True
    except Exception as exc:
        if is_expired_aws_credentials_error(exc):
            return False
        # Transient/network error — the credentials are presumed still valid.
        # Log only the exception type; the full object can carry SDK payloads.
        _logger.debug(
            "Transient AWS auth probe error (credentials presumed valid): %s", type(exc).__name__
        )
        return True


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
    refresh helper, which is invoked once before the final check.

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
        still look valid. Ignored when no refresher is configured.

    Raises
    ------
    AuthenticationError
        If no valid credentials are available for *aws_profile*.
    """
    if force_auth and credential_refresher is not None:
        credential_refresher(
            aws_profile=aws_profile, aws_account_id=aws_account_id, aws_role=aws_role
        )
    elif is_authenticated(aws_profile):
        return
    elif credential_refresher is not None:
        credential_refresher(
            aws_profile=aws_profile, aws_account_id=aws_account_id, aws_role=aws_role
        )

    if is_authenticated(aws_profile):
        return

    # str() guards against a caller passing a non-string (e.g. a config object):
    # a bad error message must never mask the underlying auth failure.
    parts = [str(p) for p in (aws_account_id, aws_role) if p]
    expected = f" (expected account/role: {'/'.join(parts)})" if parts else ""
    raise AuthenticationError(
        f"No valid AWS credentials for profile {aws_profile!r}{expected}. "
        f"Run `aws sso login --profile {aws_profile}`, or set AWS_ACCESS_KEY_ID / "
        "AWS_SECRET_ACCESS_KEY, then try again."
    )
