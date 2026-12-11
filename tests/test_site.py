"""Tests for ``pydatalake._site``."""

import subprocess
import sys

import pytest

from pydatalake import _site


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
