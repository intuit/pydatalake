"""Tests for the CLI update check."""

from __future__ import annotations

import urllib.request
from datetime import UTC, datetime, timedelta
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console

from pydatalake import _constants
from pydatalake.cli._internal import update_check
from pydatalake.cli._internal.update_check import (
    check_for_updates,
    fetch_latest_version,
)

_INDEX_HTML = """
<a href="x">acme_pydatalake-0.7.0-py3-none-any.whl</a>
<a href="x">acme_pydatalake-0.7.0.tar.gz</a>
<a href="x">Acme_PyDataLake-0.8.1-py3-none-any.whl</a>
<a href="x">acme_pydatalake-0.9.0a1-py3-none-any.whl</a>
<a href="x">acme_pydatalake-not.a.version-py3-none-any.whl</a>
<a href="x">acme_pydatalake-0.8.2-1-cp311-cp311-macosx_11_0_arm64.whl</a>
<a href="x">acme-pydatalake-0.8.0.zip</a>
<a href="x">other_acme_pydatalake-9.9.9-py3-none-any.whl</a>
"""


def _response(body: str) -> MagicMock:
    resp = MagicMock()
    resp.__enter__.return_value.read.return_value = body.encode()
    return resp


def test_fetch_latest_version_reads_pypi_by_default():
    with patch.object(urllib.request, "urlopen") as urlopen:
        urlopen.return_value = _response('{"info": {"version": "1.2.3"}}')
        assert fetch_latest_version() == "1.2.3"
    assert urlopen.call_args.args[0] == "https://pypi.org/pypi/pydatalake/json"


def test_fetch_latest_version_reads_a_configured_index(monkeypatch):
    monkeypatch.setattr(_constants, "PACKAGE_NAME", "acme.pydatalake")
    monkeypatch.setattr(_constants, "PACKAGE_INDEX_URL", "https://pkgs.example.com/simple/")
    with patch.object(urllib.request, "urlopen") as urlopen:
        urlopen.return_value = _response(_INDEX_HTML)
        # The highest stable version of this package; pre-releases, junk and other
        # packages are ignored.
        assert fetch_latest_version() == "0.8.2"
    assert urlopen.call_args.args[0] == "https://pkgs.example.com/simple/acme-pydatalake/"


def test_fetch_latest_version_is_none_on_failure():
    with patch.object(urllib.request, "urlopen", side_effect=OSError("offline")):
        assert fetch_latest_version() is None


def test_a_site_package_is_never_looked_up_on_pypi(monkeypatch):
    monkeypatch.setattr(_constants, "PACKAGE_NAME", "acme.pydatalake")
    with patch.object(urllib.request, "urlopen") as urlopen:
        assert fetch_latest_version() is None
    urlopen.assert_not_called()


@pytest.fixture
def enabled(monkeypatch):
    """Undo the conftest opt-out and the other reasons the check is skipped."""
    monkeypatch.delenv(update_check.NO_UPDATE_CHECK_ENV, raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(update_check, "is_editable_install", lambda: False)


@pytest.fixture
def check(enabled):
    """Run ``check_for_updates`` on a fake config; return ``(output, saved keys, fetch mock)``."""

    def run(cli_section: dict, *, current: str = "1.0.0", latest: str | None = "1.1.0"):
        out = StringIO()
        with (
            patch.object(update_check, "load_config", return_value={"cli": cli_section}),
            patch.object(update_check, "update") as update,
            patch.object(update_check._meta, "version", return_value=current),
            patch.object(update_check, "fetch_latest_version", return_value=latest) as fetch,
        ):
            check_for_updates(Console(file=out, width=80))
        saved = {k: v for call in update.call_args_list for k, v in call.args[0]["cli"].items()}
        return out.getvalue(), saved, fetch

    return run


def _ago(**delta) -> str:
    return (datetime.now(UTC) - timedelta(**delta)).isoformat()


def test_first_run_checks_and_announces_a_newer_version(check):
    out, saved, _ = check({})
    assert "Update available" in out and "1.1.0" in out
    assert saved["is_update_available"] is True and saved["latest_version"] == "1.1.0"
    assert "last_update_check" in saved


def test_no_network_call_within_the_interval(check):
    out, saved, fetch = check({"last_update_check": _ago(hours=1)})
    assert out == "" and saved == {}
    fetch.assert_not_called()


def test_cached_notice_is_shown_without_a_network_call(check):
    cached = {
        "last_update_check": _ago(hours=1),
        "is_update_available": True,
        "latest_version": "1.1.0",
    }
    out, _, fetch = check(cached)
    assert "Update available" in out
    fetch.assert_not_called()


def test_cached_notice_is_cleared_after_an_upgrade(check):
    cached = {
        "last_update_check": _ago(hours=1),
        "is_update_available": True,
        "latest_version": "1.1.0",
    }
    out, saved, _ = check(cached, current="1.1.0")
    assert out == ""
    assert saved == {"is_update_available": False, "latest_version": ""}


def test_up_to_date_and_unknown_are_silent_but_stamped(check):
    for latest in ("1.0.0", None):
        out, saved, _ = check({"last_update_check": _ago(hours=25)}, latest=latest)
        assert out == ""
        assert saved["is_update_available"] is False and "last_update_check" in saved


def test_a_failure_never_breaks_the_cli(enabled):
    with patch.object(update_check, "load_config", side_effect=RuntimeError("bad config")):
        check_for_updates(Console(file=StringIO()))


@pytest.mark.parametrize("variable", [update_check.NO_UPDATE_CHECK_ENV, "CI", "_PDL_COMPLETE"])
def test_the_check_is_skipped(enabled, monkeypatch, variable):
    monkeypatch.setenv(variable, "1")
    with patch.object(update_check, "load_config") as load_config:
        check_for_updates(Console(file=StringIO()))
    load_config.assert_not_called()


def test_the_check_is_skipped_for_an_editable_install(enabled, monkeypatch):
    monkeypatch.setattr(update_check, "is_editable_install", lambda: True)
    with patch.object(update_check, "load_config") as load_config:
        check_for_updates(Console(file=StringIO()))
    load_config.assert_not_called()
