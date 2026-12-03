"""Tests for the query provenance tag module."""

import logging
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

from pydatalake._internal import query_tag
from pydatalake._internal.query_tag import (
    Caller,
    build_query_tag,
    detect_caller,
    is_interactive,
    tag_query,
)


class TestDetectCaller:
    """Detection gates a safety check, so these tests assert against the REAL
    environment variable names, with a cleared environment.

    An earlier version looked for a bare ``CLAUDE_CODE`` that Claude Code never
    sets (it sets ``CLAUDECODE=1`` plus ``CLAUDE_CODE_*``). The tests set that
    same non-existent name, so code and tests agreed with each other and both
    were wrong about the world, and the guard never fired in a real session.
    Always use ``clear=True`` — with ``clear=False`` the ambient session's own
    variables leak in and mask the result.

    ``is_interactive`` is patched wherever a test needs a definite TTY answer,
    because the suite's own stdout is not a TTY under pytest.
    """

    @pytest.mark.parametrize(
        "var",
        ["CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID"],
    )
    def test_claude_code_env(self, var):
        with patch.dict(os.environ, {var: "1"}, clear=True):
            assert detect_caller() is Caller.CLAUDE

    @pytest.mark.parametrize(
        "var",
        ["CURSOR_AGENT", "CURSOR_AGENT_SOCKET", "CURSOR_SANDBOX"],
    )
    def test_cursor_env(self, var):
        with patch.dict(os.environ, {var: "1"}, clear=True):
            assert detect_caller() is Caller.CURSOR

    def test_interactive_tty_is_human(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(query_tag, "is_interactive", return_value=True):
                assert detect_caller() is Caller.HUMAN

    def test_non_interactive_is_unknown(self):
        """A notebook kernel, cron job, or pipe cannot be shown to be a human.

        UNKNOWN is the fail-closed answer: consumers gating on trust refuse it.
        """
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(query_tag, "is_interactive", return_value=False):
                assert detect_caller() is Caller.UNKNOWN

    def test_agent_wins_over_tty(self):
        """An agent running inside a real terminal is still an agent."""
        with patch.dict(os.environ, {"CLAUDECODE": "1"}, clear=True):
            with patch.object(query_tag, "is_interactive", return_value=True):
                assert detect_caller() is Caller.CLAUDE

    def test_claude_takes_priority_over_cursor(self):
        with patch.dict(
            os.environ,
            {"CLAUDECODE": "1", "CURSOR_AGENT": "1"},
            clear=True,
        ):
            assert detect_caller() is Caller.CLAUDE


class TestCallerFormatting:
    def test_tag_uses_the_enum_value_not_its_repr(self):
        """Caller subclasses (str, Enum), whose f-string form is 'Caller.CLAUDE'."""
        with patch.dict(os.environ, {"CLAUDECODE": "1"}, clear=True):
            assert "caller: claude-code" in build_query_tag()


class TestDetectCallerLogging:
    def test_logs_the_detected_caller_at_debug(self, caplog):
        """The detection gates the PII guard, so it must be traceable."""
        with patch.dict(os.environ, {"CLAUDECODE": "1"}, clear=True):
            with caplog.at_level(logging.DEBUG, logger="pydatalake._internal.query_tag"):
                detect_caller()

        assert "Detected caller: claude-code" in caplog.text


class TestIsInteractive:
    def test_true_when_both_streams_are_ttys(self):
        with patch.object(sys, "stdin", MagicMock(isatty=lambda: True)):
            with patch.object(sys, "stdout", MagicMock(isatty=lambda: True)):
                assert is_interactive() is True

    @pytest.mark.parametrize(
        ("stdin_tty", "stdout_tty"),
        [(True, False), (False, True), (False, False)],
    )
    def test_false_unless_both_are_ttys(self, stdin_tty, stdout_tty):
        with patch.object(sys, "stdin", MagicMock(isatty=lambda: stdin_tty)):
            with patch.object(sys, "stdout", MagicMock(isatty=lambda: stdout_tty)):
                assert is_interactive() is False

    def test_false_when_stream_is_detached(self):
        """A replaced or closed stream must not crash the caller."""
        with patch.object(sys, "stdin", None):
            assert is_interactive() is False


class TestBuildQueryTag:
    def test_basic_tag(self):
        tag = build_query_tag(backend="sqlwarehouse", version="0.6.1")
        assert tag.startswith("-- pydatalake v0.6.1")
        assert "caller:" in tag
        assert "backend: sqlwarehouse" in tag
        assert "user:" not in tag

    def test_no_version(self):
        tag = build_query_tag()
        assert tag.startswith("-- pydatalake |")
        assert "backend:" not in tag

    def test_tag_is_single_line(self):
        tag = build_query_tag(backend="athena", version="1.0.0")
        assert "\n" not in tag


class TestTagQuery:
    def test_prepends_comment(self):
        result = tag_query("SELECT 1", backend="sqlwarehouse", version="0.6.1")
        lines = result.split("\n")
        assert lines[0].startswith("-- pydatalake")
        assert lines[1] == "SELECT 1"

    def test_opt_out(self):
        with patch.dict(os.environ, {"PYDATALAKE_NO_QUERY_TAG": "1"}, clear=False):
            result = tag_query("SELECT 1", backend="sqlwarehouse")
            assert result == "SELECT 1"

    def test_opt_out_only_when_1(self):
        with patch.dict(os.environ, {"PYDATALAKE_NO_QUERY_TAG": "0"}, clear=False):
            result = tag_query("SELECT 1", backend="sqlwarehouse")
            assert result.startswith("-- pydatalake")

    def test_multiline_query_preserved(self):
        query = "SELECT\n  col1,\n  col2\nFROM table1"
        result = tag_query(query, backend="sqlwarehouse")
        assert result.endswith(query)


class TestFetcherIntegration:
    """Verify that the tag is applied when queries flow through DataFetcher."""

    @patch("pydatalake.core._fetcher._get_athena_config", return_value={})
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_tag_reaches_backend(self, mock_is_db, mock_athena_cfg):
        from unittest.mock import MagicMock

        import narwhals as nw
        import pandas as pd

        from pydatalake import DataFetcher
        from pydatalake.backends.base import Backend

        backend = MagicMock(spec=Backend)
        backend.name = "mock"
        backend.target_dialect = "trino"
        mock_df = pd.DataFrame({"x": [1]})
        backend.execute.return_value = nw.from_native(mock_df)

        fetcher = DataFetcher(backend=backend, fallback_backend=None, query_cache_seconds=None)
        fetcher.sql("SELECT 1", limit=None)

        executed_sql = backend.execute.call_args[0][0]
        assert executed_sql.startswith("-- pydatalake")
        assert "SELECT 1" in executed_sql

    @patch("pydatalake.core._fetcher._get_athena_config", return_value={})
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_tag_opt_out_respected(self, mock_is_db, mock_athena_cfg):
        from unittest.mock import MagicMock

        import narwhals as nw
        import pandas as pd

        from pydatalake import DataFetcher
        from pydatalake.backends.base import Backend

        backend = MagicMock(spec=Backend)
        backend.name = "mock"
        backend.target_dialect = "trino"
        mock_df = pd.DataFrame({"x": [1]})
        backend.execute.return_value = nw.from_native(mock_df)

        fetcher = DataFetcher(backend=backend, fallback_backend=None, query_cache_seconds=None)
        with patch.dict(os.environ, {"PYDATALAKE_NO_QUERY_TAG": "1"}, clear=False):
            fetcher.sql("SELECT 1", limit=None)

        executed_sql = backend.execute.call_args[0][0]
        assert not executed_sql.startswith("-- pydatalake")
        assert executed_sql.strip() == "SELECT 1"
