from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from pydatalake._constants import (
    DEFAULT_AWS_ACCOUNT_ID,
    DEFAULT_AWS_PROFILE,
    DEFAULT_AWS_ROLE,
)
from pydatalake._lazy import install_extras_hint, lazy_import
from pydatalake.auth import session_profile, validate_credentials
from pydatalake.dbx._config import get_athena_config

boto3 = lazy_import("boto3")

_logger = logging.getLogger(__name__)


def _get_s3_client(aws_profile: str = DEFAULT_AWS_PROFILE) -> Any:
    """Return an S3 client for *aws_profile*, resolving ``boto3`` on first use."""
    try:
        boto3._resolve()
    except ImportError as exc:
        raise ImportError(
            "boto3 is required for artifact upload/download but is not installed.\n"
            f"{install_extras_hint('athena', 'duckdb', 'local')}"
        ) from exc
    return boto3.Session(profile_name=session_profile(aws_profile)).client("s3")


def _check_credentials(force_auth: bool = False) -> str:
    """Verify AWS credentials for the ``[athena]`` config and return its profile."""
    config = get_athena_config()
    profile = config.get("aws_profile", DEFAULT_AWS_PROFILE)
    validate_credentials(
        config.get("aws_account_id", DEFAULT_AWS_ACCOUNT_ID),
        config.get("aws_role", DEFAULT_AWS_ROLE),
        profile,
        force_auth=force_auth,
    )
    return profile


def upload_artifact(
    s3_bucket: str, s3_object_key: str | Path, local_path: str | Path, force_auth: bool = False
) -> str:
    """Upload a local file to S3.

    Note: This works only for local files, not databricks notebooks.

    Parameters
    ----------
    s3_bucket : str
        The S3 bucket name
    s3_object_key : str or Path
        The S3 object key
    local_path : str or Path
        The local path to the file to upload
    force_auth: bool

    Returns
    -------
    str
        The S3 URL of the uploaded artifact
    """
    local_path = Path(local_path)
    s3_object_key = Path(s3_object_key)

    if not local_path.exists():
        raise FileNotFoundError(f"Local path {local_path} does not exist")

    if local_path.is_dir():
        raise ValueError(f"Local path {local_path} is a directory")

    # check if suffix of local_path and s3_object_key match
    if local_path.suffix != s3_object_key.suffix:
        raise ValueError(
            f"Suffix of local path {local_path.suffix} does not match "
            f"suffix of s3_object_key {s3_object_key.suffix}"
        )

    s3_client = _get_s3_client(_check_credentials(force_auth))
    s3_client.upload_file(str(local_path), s3_bucket, str(s3_object_key))
    _logger.info("Uploaded artifact to s3://%s/%s", s3_bucket, s3_object_key)

    s3_url = f"s3://{s3_bucket}/{s3_object_key}"
    return s3_url


def download_artifact(
    s3_bucket: str, s3_object_key: str | Path, local_path: str | Path | None = None
) -> Path:
    """
    Download an artifact from S3 to a local path.

    An artifact is any file stored in S3, such as an ML model, a file, etc.

    Note: This works only for local files, not databricks notebooks.

    Parameters
    ----------
    s3_bucket : str
        The S3 bucket name
    s3_object_key : str or Path
        The S3 object key
    local_path : str or Path, optional
        The local path to download the artifact to
        If None, downloads to a temporary file, which is removed again if the
        download fails

    Returns
    -------
    Path
        The local path of the downloaded artifact
    """
    s3_client = _get_s3_client(_check_credentials())

    created_temp_file = local_path is None
    if local_path is None:
        # get suffix from s3_object_key
        suffix = Path(s3_object_key).suffix
        fd, name = tempfile.mkstemp(suffix=suffix)
        os.close(fd)
        local_path = Path(name)
    else:
        local_path = Path(local_path)

    try:
        s3_client.download_file(s3_bucket, str(s3_object_key), str(local_path))
    except BaseException:
        # The caller never gets the path of a temp file we created, so remove it
        # rather than leave an empty file behind. A caller-given path is theirs.
        if created_temp_file:
            local_path.unlink(missing_ok=True)
        raise
    _logger.info("Downloaded artifact to %s", local_path.resolve())
    return local_path.resolve()
