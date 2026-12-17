"""Shared test fixtures."""

import io
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def shared_fixture():
    """
    Placeholder for a pytest fixture that would be shared across tests.
    :return: Replace with the value your real fixture returns
    """
    pass


@pytest.fixture(autouse=True)
def _interactive_stdin():
    """Pretend stdin is a TTY so the non-interactive guard is skipped."""
    tty = io.StringIO()
    tty.isatty = lambda: True
    with patch("sys.stdin", tty):
        yield


@pytest.fixture(autouse=True)
def _no_update_check(monkeypatch):
    """Keep the CLI's update check off the network."""
    monkeypatch.setenv("PYDATALAKE_NO_UPDATE_CHECK", "1")


@pytest.fixture(autouse=True)
def query_cache_dir(tmp_path, monkeypatch):
    """Give each test its own query cache directory, and return its path.

    The default cache directory is ``<tmpdir>/pydatalake_cache``, shared by every
    pytest-xdist worker, so parallel tests read and deleted each other's entries.
    ``DataFetcher`` reads ``DEFAULT_CACHE_DIR`` when it is built, so patching the
    module attribute redirects it. The ``cache_get``/``cache_set``/``cache_clear``
    defaults are bound at import time and are not affected: tests that call them
    directly pass this directory.
    """
    import pydatalake.core._cache as _cache_mod

    cache_dir = str(tmp_path / "pydatalake_cache")
    monkeypatch.setattr(_cache_mod, "DEFAULT_CACHE_DIR", cache_dir)
    return cache_dir


@pytest.fixture(autouse=True)
def _isolate_databrickscfg(tmp_path_factory):
    """Point the ``~/.databrickscfg`` reader at an empty temp file.

    The stale-profile guard in the login/auth flows reads this file, so without
    isolation every test would depend on whichever profiles happen to exist on
    the developer's machine (a real profile pinned to a different host makes the
    guard fire mid-test). Redirect it to an empty file so ``profile_host()``
    returns ``None`` and the guard fails open, which is the pre-guard behaviour.
    A test exercising the guard patches ``profile_host`` directly.
    """
    import pydatalake.dbx._profile as _profile_mod

    empty = tmp_path_factory.mktemp("dbxcfg") / ".databrickscfg"
    empty.write_text("")
    with patch.object(_profile_mod, "DATABRICKS_CFG_PATH", empty):
        yield


@pytest.fixture(autouse=True)
def _no_live_auth():
    """Block the auth-time live sinks for the duration of each test.

    Tests must only mock — no test may shell out to a real auth tool or open
    a browser during authentication. This neutralises the auth-path live
    sinks at their source modules using ``patch.object`` (the reliable
    target; string-based ``patch("subprocess.run")`` silently fails to
    intercept here, which is the bug this fixture backstops). It is
    deliberately scoped to the auth path; non-auth ``subprocess.run`` callers
    (``cli.maintenance.upgrade``, ``cli.integrations.jdbc``) are not
    covered here and mock at their own module level:

      and IAM ticket.
    * ``pydatalake.cli.auth.login.subprocess.run`` — Databricks CLI OAuth
      login and the gcloud BigQuery auth commands.
    * ``pydatalake.cli.auth.auth.subprocess.run`` — Databricks re-auth path.
    * ``pydatalake.dbx._oauth.subprocess.run`` — clipboard copy of the OAuth
      URL (``pbcopy``/``xclip``/``xsel``) in ``_copy_to_clipboard``, which
      ``initiate_browser_auth`` always calls before opening the browser.
    * ``pydatalake.dbx._oauth.webbrowser.open`` — Databricks OAuth PKCE
      browser redirect.

    ``subprocess.run`` returns a ``MagicMock(returncode=0)`` so callers that
    check ``returncode`` see success; a test needing specific behaviour
    (e.g. ``CalledProcessError``) shadows this with its own inner patch, which
    restores correctly via context-manager nesting. ``webbrowser.open``
    returns ``False`` — the safe "could not open a browser" sentinel.
    """
    import pydatalake.cli.auth.auth as _cli_auth_mod
    import pydatalake.cli.auth.login as _login_mod
    import pydatalake.dbx._oauth as _oauth_mod

    _subprocess_stub = MagicMock(return_value=MagicMock(returncode=0))

    with (
        patch.object(_login_mod.subprocess, "run", _subprocess_stub),
        patch.object(_cli_auth_mod.subprocess, "run", _subprocess_stub),
        patch.object(_oauth_mod.subprocess, "run", _subprocess_stub),
        patch.object(_oauth_mod.webbrowser, "open", return_value=False),
    ):
        yield
