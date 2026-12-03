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

_CHECK = (
    "import {module}, sys; "
    "bad = [m for m in ('pydatalake.cli', 'rich') if m in sys.modules]; "
    "assert not bad, 'library import pulled in: ' + ', '.join(bad)"
)


def _assert_clean_import(module: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _CHECK.format(module=module)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_remote_session_import_does_not_pull_cli_or_rich():
    _assert_clean_import("pydatalake.remote_session")


def test_core_import_does_not_pull_cli_or_rich():
    _assert_clean_import("pydatalake.core")
