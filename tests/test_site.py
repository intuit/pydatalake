"""Tests for ``pydatalake._site``."""

import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from pydatalake import _site
from pydatalake.backends.base import Backend
from pydatalake.core._fetcher import DataFetcher
from pydatalake.core._modifier import DataModifier
from pydatalake.exceptions import MutationNotAllowedError


@pytest.fixture
def site_pkg(tmp_path, monkeypatch):
    """Factory for a throwaway ``pydatalake_site`` package on ``sys.path``."""

    def make(init: str = "", cli: str | None = None):
        pkg = tmp_path / _site.SITE_MODULE
        pkg.mkdir()
        (pkg / "__init__.py").write_text(init)
        if cli is not None:
            (pkg / "cli.py").write_text(cli)
        return pkg

    monkeypatch.syspath_prepend(tmp_path)
    yield make
    for name in [m for m in sys.modules if m.split(".")[0] == _site.SITE_MODULE]:
        del sys.modules[name]


def test_load_is_a_noop_when_no_site_module_is_installed():
    assert _site.load() is False
    assert _site.load("cli") is False


def test_load_imports_an_installed_site_module(site_pkg):
    site_pkg(init="LOADED = True")
    assert _site.load() is True
    assert sys.modules[_site.SITE_MODULE].LOADED is True


def test_load_imports_a_site_submodule(site_pkg):
    site_pkg(cli="COMMANDS = ['teams']")
    assert _site.load("cli") is True
    assert sys.modules[f"{_site.SITE_MODULE}.cli"].COMMANDS == ["teams"]


def test_site_module_without_the_submodule_is_a_noop(site_pkg):
    site_pkg()
    assert _site.load("cli") is False


def test_error_inside_a_site_module_propagates(site_pkg):
    site_pkg(init="raise RuntimeError('site misconfigured')")
    with pytest.raises(RuntimeError, match="site misconfigured"):
        _site.load()


def test_missing_dependency_of_a_site_module_propagates(site_pkg):
    site_pkg(init="import a_dependency_that_is_not_installed")
    with pytest.raises(ModuleNotFoundError, match="a_dependency_that_is_not_installed"):
        _site.load()


def test_package_and_cli_import_run_the_site_module(site_pkg, tmp_path):
    site_pkg(init="print('SITE-INIT')", cli="print('SITE-CLI')")
    # Popen, not run(): conftest stubs subprocess.run.
    proc = subprocess.Popen(
        [sys.executable, "-c", "import pydatalake; print('---'); import pydatalake.cli"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={"PYTHONPATH": str(tmp_path), "PATH": ""},
    )
    stdout, stderr = proc.communicate(timeout=30)
    assert proc.returncode == 0, stderr
    package_import, _, cli_import = stdout.partition("---")
    assert "SITE-INIT" in package_import and "SITE-CLI" not in package_import
    assert "SITE-CLI" in cli_import


@pytest.fixture
def check(monkeypatch):
    """A mock registered as the only query validator."""
    check = MagicMock()
    monkeypatch.setattr(_site, "query_validators", [check])
    return check


def _bare(cls):
    """Build *cls* without running ``__init__``, with what ``_prepare_query`` reads."""
    obj = object.__new__(cls)
    obj._backend = MagicMock(target_dialect="trino")
    obj._is_databricks = False
    obj.sql_dialect = None
    return obj


@pytest.mark.parametrize(
    ("cls", "query"),
    [(DataFetcher, "SELECT 1"), (DataModifier, "DROP TABLE t")],
)
def test_query_validator_receives_query_dialect_and_fetcher(check, cls, query):
    fetcher = _bare(cls)
    fetcher._prepare_query(query, None)
    check.assert_called_once_with(query, "trino", fetcher)


def test_query_validator_gets_the_dialect_the_query_is_written_in(check):
    fetcher = _bare(DataFetcher)
    fetcher.sql_dialect = "spark"
    fetcher._prepare_query("SELECT 1", None)
    check.assert_called_once_with("SELECT 1", "spark", fetcher)


def test_query_validator_can_refuse_a_query(check):
    check.side_effect = PermissionError("classified")
    with pytest.raises(PermissionError, match="classified"):
        _bare(DataFetcher)._prepare_query("SELECT 1", None)


def test_query_validators_run_after_the_builtin_checks(check):
    with pytest.raises(MutationNotAllowedError):
        _bare(DataFetcher)._prepare_query("DROP TABLE t", None)
    check.assert_not_called()


def test_query_validators_are_skipped_when_validation_is_off(check):
    _bare(DataFetcher)._prepare_query("SELECT 1", None, validate=False)
    check.assert_not_called()


def test_fetcher_accepts_registered_site_options(monkeypatch):
    monkeypatch.setattr(_site, "fetcher_options", {"check_access": True, "level": "strict"})
    fetcher = DataFetcher(backend=MagicMock(spec=Backend), check_access=False)
    assert fetcher.site_options == {"check_access": False, "level": "strict"}


def test_fetcher_rejects_an_unregistered_option():
    with pytest.raises(TypeError, match="unexpected keyword argument 'check_access'"):
        DataFetcher(backend=MagicMock(spec=Backend), check_access=False)


def test_site_options_default_to_empty_without_init():
    assert dict(_bare(DataFetcher).site_options) == {}


def test_a_command_group_replaces_a_command_of_the_same_name():
    import typer
    from typer.testing import CliRunner

    app = typer.Typer()

    @app.command()
    def teams() -> None:
        typer.echo("built-in")

    @app.command()
    def other() -> None:
        typer.echo("other")

    group = typer.Typer()

    @group.callback(invoke_without_command=True)
    def site_teams() -> None:
        typer.echo("site")

    app.add_typer(group, name="teams")

    assert CliRunner().invoke(app, ["teams"]).output.strip() == "site"


def test_messages_and_install_hints_follow_the_site_settings(monkeypatch):
    from pydatalake import _constants
    from pydatalake._lazy import install_extras_hint
    from pydatalake.exceptions import DirectS3AccessDeniedError, GoogleAuthError

    assert str(GoogleAuthError("Token expired.")) == "Token expired."
    assert 'pip install "pydatalake[duckdb]"' in install_extras_hint("duckdb")

    monkeypatch.setattr(_constants, "GOOGLE_AUTH_HELP", "Run `acme login`.")
    monkeypatch.setattr(_constants, "DIRECT_S3_DENIED_MESSAGE", "Use athena.")
    monkeypatch.setattr(_constants, "PACKAGE_NAME", "acme-pydatalake")

    assert str(GoogleAuthError("Token expired.")) == "Token expired. Run `acme login`."
    assert str(DirectS3AccessDeniedError()) == "Use athena."
    assert 'pip install "acme-pydatalake[duckdb]"' in install_extras_hint("duckdb")
