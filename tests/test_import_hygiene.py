"""Guard the library/CLI import boundary.

Importing core library entry points must not transitively load the ``cli``
layer or ``rich`` -- doing so adds ~80ms of CLI/presentation import cost to
every ``DataFetcher``/backend/``RemoteSession`` consumer. These tests run each
import in a fresh subprocess (a shared interpreter may already have ``cli``
loaded from another test) and assert the boundary holds.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

_CHECK = (
    "import {module}, sys; "
    "bad = [m for m in ('pydatalake.cli', 'rich') if m in sys.modules]; "
    "assert not bad, 'library import pulled in: ' + ', '.join(bad)"
)


def _assert_clean_import(module: str) -> None:
    # Popen, not run: the autouse ``_no_live_auth`` fixture in conftest.py replaces
    # ``subprocess.run`` for the whole session, so ``run`` would return a mock here.
    with subprocess.Popen(
        [sys.executable, "-c", _CHECK.format(module=module)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as proc:
        _, stderr = proc.communicate(timeout=60)
    assert proc.returncode == 0, stderr


def test_remote_session_import_does_not_pull_cli_or_rich():
    _assert_clean_import("pydatalake.remote_session")


def test_core_import_does_not_pull_cli_or_rich():
    _assert_clean_import("pydatalake.core")


def test_the_check_fails_when_the_import_pulls_cli_and_rich():
    """``pydatalake.cli`` imports both, so the helper must reject it (it runs a real subprocess)."""
    with pytest.raises(AssertionError, match="library import pulled in"):
        _assert_clean_import("pydatalake.cli")
