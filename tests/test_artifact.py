"""Tests for _artifact module."""

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from pydatalake.core import _artifact as _artifact_mod
from pydatalake.core._artifact import download_artifact, upload_artifact


@pytest.fixture(autouse=True)
def athena_config():
    """Keep the tests off the real ``~/.pydatalake.toml``."""
    config: dict[str, str] = {}
    with patch.object(_artifact_mod, "get_athena_config", return_value=config):
        yield config


@pytest.mark.parametrize(
    ("config", "force_auth", "expected"),
    [
        (
            {"aws_account_id": "000000000000", "aws_role": "my_role", "aws_profile": "corp"},
            True,
            ("000000000000", "my_role", "corp"),
        ),
        ({}, False, (None, None, "default")),
    ],
)
def test_check_credentials_uses_the_athena_config(athena_config, config, force_auth, expected):
    athena_config.update(config)
    with patch.object(_artifact_mod, "validate_credentials") as validate:
        assert _artifact_mod._check_credentials(force_auth) == expected[2]
    validate.assert_called_once_with(*expected, force_auth=force_auth)


@pytest.mark.parametrize(("aws_profile", "session_profile"), [("corp", "corp"), ("default", None)])
def test_get_s3_client_uses_a_non_default_profile(aws_profile, session_profile):
    with patch.object(_artifact_mod, "boto3") as mock_boto3:
        _artifact_mod._get_s3_client(aws_profile)
    mock_boto3.Session.assert_called_once_with(profile_name=session_profile)


class TestUploadArtifact:
    """Test the upload_artifact function."""

    @mock_aws
    @patch("pydatalake.core._artifact.validate_credentials")
    def test_upload_artifact_success(self, mock_validate):
        """Test successful artifact upload."""
        # Setup S3 mock
        s3_client = boto3.client("s3", region_name="us-east-1")
        bucket_name = "test-bucket"
        s3_client.create_bucket(Bucket=bucket_name)

        # Create a temporary file
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as tmp_file:
            tmp_file.write("test content")
            tmp_path = Path(tmp_file.name)

        try:
            # Test
            s3_key = "test/file.txt"
            result = upload_artifact(bucket_name, s3_key, tmp_path)

            # Assertions
            assert result == f"s3://{bucket_name}/{s3_key}"
            mock_validate.assert_called_once()

            # Verify file was uploaded
            response = s3_client.get_object(Bucket=bucket_name, Key=s3_key)
            assert response["Body"].read().decode() == "test content"
        finally:
            # Cleanup
            tmp_path.unlink()

    @patch("pydatalake.core._artifact.validate_credentials")
    def test_upload_artifact_file_not_found(self, mock_validate):
        """Test upload when local file doesn't exist."""
        non_existent_path = Path("/non/existent/file.txt")

        with pytest.raises(FileNotFoundError, match="Local path .* does not exist"):
            upload_artifact("bucket", "key.txt", non_existent_path)

        mock_validate.assert_not_called()

    @patch("pydatalake.core._artifact.validate_credentials")
    def test_upload_artifact_directory_error(self, mock_validate):
        """Test upload when local path is a directory."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            dir_path = Path(tmp_dir)

            with pytest.raises(ValueError, match="Local path .* is a directory"):
                upload_artifact("bucket", "key.txt", dir_path)

        mock_validate.assert_not_called()

    @patch("pydatalake.core._artifact.validate_credentials")
    def test_upload_artifact_suffix_mismatch(self, mock_validate):
        """Test upload when file suffixes don't match."""
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as tmp_file:
            tmp_path = Path(tmp_file.name)

        try:
            with pytest.raises(ValueError, match="Suffix of local path .* does not match"):
                upload_artifact("bucket", "key.json", tmp_path)

            mock_validate.assert_not_called()
        finally:
            tmp_path.unlink()

    @mock_aws
    @patch("pydatalake.core._artifact.validate_credentials")
    def test_upload_artifact_with_path_objects(self, mock_validate):
        """Test upload with Path objects for parameters."""
        # Setup S3 mock
        s3_client = boto3.client("s3", region_name="us-east-1")
        bucket_name = "test-bucket"
        s3_client.create_bucket(Bucket=bucket_name)

        # Create a temporary file
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmp_file:
            tmp_file.write('{"test": "data"}')
            tmp_path = Path(tmp_file.name)

        try:
            # Test with Path object for s3_object_key
            s3_key = Path("data/test.json")
            result = upload_artifact(bucket_name, s3_key, tmp_path)

            # Assertions
            assert result == f"s3://{bucket_name}/{s3_key}"
            mock_validate.assert_called_once()
        finally:
            # Cleanup
            tmp_path.unlink()

    def test_get_s3_client_import_error_has_backend_hints(self):
        with patch.dict("sys.modules", {"boto3": None}):
            object.__setattr__(_artifact_mod.boto3, "_module", None)
            with pytest.raises(ImportError, match="boto3 is required") as exc_info:
                _artifact_mod._get_s3_client()

        msg = str(exc_info.value)
        assert "[athena]" in msg
        assert "[duckdb]" in msg
        assert "[local]" in msg


class TestDownloadArtifact:
    """Test the download_artifact function."""

    @mock_aws
    @patch("pydatalake.core._artifact.validate_credentials")
    def test_download_artifact_success(self, mock_validate):
        """Test successful artifact download."""
        # Setup S3 mock
        s3_client = boto3.client("s3", region_name="us-east-1")
        bucket_name = "test-bucket"
        s3_client.create_bucket(Bucket=bucket_name)

        # Upload test content
        s3_key = "test/file.txt"
        test_content = "downloaded content"
        s3_client.put_object(Bucket=bucket_name, Key=s3_key, Body=test_content)

        # Create temporary download path
        with tempfile.NamedTemporaryFile(delete=False) as tmp_file:
            download_path = Path(tmp_file.name)

        try:
            # Test
            result = download_artifact(bucket_name, s3_key, download_path)

            # Assertions
            assert result == download_path.resolve()
            assert download_path.exists()
            assert download_path.read_text() == test_content
            mock_validate.assert_called_once()
        finally:
            # Cleanup
            if download_path.exists():
                download_path.unlink()

    @mock_aws
    @patch("pydatalake.core._artifact.validate_credentials")
    def test_download_artifact_to_temp_file(self, mock_validate):
        """Test download to temporary file when no local_path provided."""
        # Setup S3 mock
        s3_client = boto3.client("s3", region_name="us-east-1")
        bucket_name = "test-bucket"
        s3_client.create_bucket(Bucket=bucket_name)

        # Upload test content
        s3_key = "test/data.json"
        test_content = '{"key": "value"}'
        s3_client.put_object(Bucket=bucket_name, Key=s3_key, Body=test_content)

        try:
            # Test
            result = download_artifact(bucket_name, s3_key)

            # Assertions
            assert result.exists()
            assert result.suffix == ".json"  # Should preserve suffix from s3_key
            assert result.read_text() == test_content
            mock_validate.assert_called_once()
        finally:
            # Cleanup
            if result.exists():
                result.unlink()

    @mock_aws
    @patch("pydatalake.core._artifact.validate_credentials")
    def test_download_artifact_with_path_objects(self, mock_validate):
        """Test download with Path objects for parameters."""
        # Setup S3 mock
        s3_client = boto3.client("s3", region_name="us-east-1")
        bucket_name = "test-bucket"
        s3_client.create_bucket(Bucket=bucket_name)

        # Upload test content
        s3_key = Path("data/test.txt")
        test_content = "path object test"
        s3_client.put_object(Bucket=bucket_name, Key=str(s3_key), Body=test_content)

        # Create temporary download path
        with tempfile.NamedTemporaryFile(delete=False) as tmp_file:
            download_path = Path(tmp_file.name)

        try:
            # Test with Path objects
            result = download_artifact(bucket_name, s3_key, download_path)

            # Assertions
            assert result == download_path.resolve()
            assert download_path.read_text() == test_content
            mock_validate.assert_called_once()
        finally:
            # Cleanup
            if download_path.exists():
                download_path.unlink()

    @mock_aws
    @patch("pydatalake.core._artifact.validate_credentials")
    def test_download_artifact_no_suffix(self, mock_validate):
        """Test download when S3 key has no suffix."""
        # Setup S3 mock
        s3_client = boto3.client("s3", region_name="us-east-1")
        bucket_name = "test-bucket"
        s3_client.create_bucket(Bucket=bucket_name)

        # Upload test content with no suffix
        s3_key = "test/file_no_suffix"
        test_content = "no suffix content"
        s3_client.put_object(Bucket=bucket_name, Key=s3_key, Body=test_content)

        try:
            # Test
            result = download_artifact(bucket_name, s3_key)

            # Assertions
            assert result.exists()
            assert result.suffix == ""  # Should have no suffix
            assert result.read_text() == test_content
            mock_validate.assert_called_once()
        finally:
            # Cleanup
            if result.exists():
                result.unlink()

    @mock_aws
    @patch("pydatalake.core._artifact.validate_credentials")
    def test_download_artifact_missing_key_removes_temp_file(
        self, mock_validate, tmp_path, monkeypatch
    ):
        """A failed download to a temp file leaves nothing in the temp directory."""
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        s3_client = boto3.client("s3", region_name="us-east-1")
        s3_client.create_bucket(Bucket="test-bucket")

        with pytest.raises(ClientError):
            download_artifact("test-bucket", "missing/model.pkl")

        assert list(tmp_path.iterdir()) == []

    @patch("pydatalake.core._artifact.validate_credentials")
    def test_download_artifact_access_denied_removes_temp_file(
        self, mock_validate, tmp_path, monkeypatch
    ):
        """The temp file is removed and the original error is raised unchanged."""
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        error = ClientError({"Error": {"Code": "403", "Message": "Forbidden"}}, "HeadObject")
        mock_client = MagicMock()
        mock_client.download_file.side_effect = error

        with patch.object(_artifact_mod, "_get_s3_client", return_value=mock_client):
            with pytest.raises(ClientError) as exc_info:
                download_artifact("test-bucket", "secret/model.pkl")

        assert exc_info.value is error
        assert list(tmp_path.iterdir()) == []
        local_path = Path(mock_client.download_file.call_args.args[2])
        assert local_path.parent == tmp_path
        assert local_path.suffix == ".pkl"

    @patch("pydatalake.core._artifact.validate_credentials")
    def test_download_artifact_interrupted_removes_temp_file(
        self, mock_validate, tmp_path, monkeypatch
    ):
        """An interrupted download (e.g. Ctrl-C) also removes the temp file."""
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        mock_client = MagicMock()
        mock_client.download_file.side_effect = KeyboardInterrupt

        with patch.object(_artifact_mod, "_get_s3_client", return_value=mock_client):
            with pytest.raises(KeyboardInterrupt):
                download_artifact("test-bucket", "data/file.csv")

        assert list(tmp_path.iterdir()) == []

    @patch("pydatalake.core._artifact.validate_credentials")
    def test_download_artifact_temp_file_already_gone(self, mock_validate, tmp_path, monkeypatch):
        """Cleanup does not mask the download error if the temp file is already gone."""
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        error = ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")

        def fail(bucket, key, filename):
            Path(filename).unlink()
            raise error

        mock_client = MagicMock()
        mock_client.download_file.side_effect = fail

        with patch.object(_artifact_mod, "_get_s3_client", return_value=mock_client):
            with pytest.raises(ClientError) as exc_info:
                download_artifact("test-bucket", "missing/file.txt")

        assert exc_info.value is error

    @mock_aws
    @patch("pydatalake.core._artifact.validate_credentials")
    def test_download_artifact_failure_keeps_caller_file(self, mock_validate, tmp_path):
        """A file at a caller-given local_path is not deleted when the download fails."""
        s3_client = boto3.client("s3", region_name="us-east-1")
        s3_client.create_bucket(Bucket="test-bucket")
        download_path = tmp_path / "model.pkl"
        download_path.write_text("existing content")

        with pytest.raises(ClientError):
            download_artifact("test-bucket", "missing/model.pkl", download_path)

        assert download_path.read_text() == "existing content"
