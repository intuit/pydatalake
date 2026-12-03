"""Tests for CLI helper utilities."""

from unittest.mock import patch

import pytest
import typer

from pydatalake.cli._internal.helpers import (
    build_fetcher_kwargs,
    validate_backend_config,
)


class TestBuildFetcherKwargs:
    def test_sql_dialect_none_not_in_kwargs(self):
        """When sql_dialect is None, DataFetcher's default 'spark' should take effect."""
        kwargs = build_fetcher_kwargs("athena", "db", None, None)
        assert "sql_dialect" not in kwargs

    def test_sql_dialect_explicit_value_included(self):
        """Explicit sql_dialect is passed through."""
        kwargs = build_fetcher_kwargs("athena", "db", "trino", None)
        assert kwargs["sql_dialect"] == "trino"

    def test_sql_dialect_none_for_databricks_backend(self):
        """Databricks backends also omit sql_dialect when None."""
        kwargs = build_fetcher_kwargs("sqlwarehouse", "db", None, None)
        assert "sql_dialect" not in kwargs

    def test_optional_params_omitted_when_none(self):
        """workgroup, aws_profile, region, data_source are omitted when None."""
        kwargs = build_fetcher_kwargs("athena", "db", None, None)
        for key in ("workgroup", "aws_profile", "region", "data_source"):
            assert key not in kwargs

    def test_optional_params_included_when_provided(self):
        """Non-None optional params are included."""
        kwargs = build_fetcher_kwargs(
            "athena",
            "db",
            None,
            None,
            workgroup="my_wg",
            aws_profile="my_profile",
            region="us-west-2",
            data_source="AwsDataCatalog",
        )
        assert kwargs["workgroup"] == "my_wg"
        assert kwargs["aws_profile"] == "my_profile"
        assert kwargs["region"] == "us-west-2"
        assert kwargs["data_source"] == "AwsDataCatalog"


class TestValidateBackendConfig:
    def test_athena_exits_when_not_configured(self):
        """Athena validation exits when aws_account_id or aws_role is missing."""
        with patch("pydatalake.cli._internal.helpers.load_config", return_value={}):
            with pytest.raises(typer.Exit):
                validate_backend_config("athena")

    def test_athena_exits_when_partial_config(self):
        """Athena validation exits when only account_id is present."""
        config = {"athena": {"aws_account_id": "123456789"}}
        with patch("pydatalake.cli._internal.helpers.load_config", return_value=config):
            with pytest.raises(typer.Exit):
                validate_backend_config("athena")

    def test_athena_passes_when_configured(self):
        """Athena validation passes when both required fields are present."""
        config = {"athena": {"aws_account_id": "123456789", "aws_role": "my-role"}}
        with patch("pydatalake.cli._internal.helpers.load_config", return_value=config):
            validate_backend_config("athena")  # should not raise

    def test_sqlwarehouse_exits_when_not_configured(self):
        """SQL warehouse validation exits when config is missing."""
        with patch("pydatalake.cli._internal.helpers.load_config", return_value={}):
            with pytest.raises(typer.Exit):
                validate_backend_config("sqlwarehouse")
