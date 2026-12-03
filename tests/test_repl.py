"""Tests for the terminal remote REPL (pydatalake.repl)."""

from __future__ import annotations

import base64
from unittest.mock import MagicMock

import pytest

from pydatalake._internal.display_protocol import DISP_SENTINEL
from pydatalake.exceptions import RemoteExecutionError
from pydatalake.repl import RemoteRepl, _ReplExit


def _disp_line(text: str) -> str:
    payload = base64.b64encode(text.encode("utf-8")).decode()
    return f"{DISP_SENTINEL} text {payload}"


@pytest.fixture
def session():
    return MagicMock()


@pytest.fixture
def repl(session):
    return RemoteRepl(session)


def test_submit_echoes_trailing_expression_repr(repl, session, capsys):
    session.run.return_value = _disp_line("42")
    repl.submit("40 + 2")
    out = capsys.readouterr().out
    assert "42" in out
    sent = session.run.call_args.args[0]
    assert "_pdl_last" in sent
    assert DISP_SENTINEL in sent


def test_submit_no_echo_for_statement(repl, session, capsys):
    session.run.return_value = ""
    repl.submit("x = 1")
    out = capsys.readouterr().out
    assert out.strip() == ""
    sent = session.run.call_args.args[0]
    assert DISP_SENTINEL not in sent


def test_submit_prints_remote_stdout(repl, session, capsys):
    session.run.return_value = "hello from cluster"
    repl.submit("print('hello from cluster')")
    assert "hello from cluster" in capsys.readouterr().out


def test_submit_no_echo_when_value_is_none(repl, session, capsys):
    session.run.return_value = ""
    repl.submit("print('side effect')")
    out = capsys.readouterr().out
    assert "None" not in out


def test_submit_catches_remote_error_and_continues(repl, session, capsys):
    session.run.side_effect = RemoteExecutionError("boom on cluster")
    repl.submit("1 / 0")  # must NOT raise
    assert "boom on cluster" in capsys.readouterr().out


def test_handle_meta_exit_raises(repl):
    with pytest.raises(_ReplExit):
        repl._handle_meta(":exit")
    with pytest.raises(_ReplExit):
        repl._handle_meta(":quit")


def test_handle_meta_local_runs_locally(repl, session, capsys):
    handled = repl._handle_meta(":local print('on my laptop')")
    assert handled is True
    assert "on my laptop" in capsys.readouterr().out
    session.run.assert_not_called()


def test_handle_meta_help_lists_commands(repl, capsys):
    assert repl._handle_meta(":help") is True
    out = capsys.readouterr().out
    assert ":local" in out and ":exit" in out


def test_handle_meta_returns_false_for_python(repl):
    assert repl._handle_meta("x = 1") is False


def test_interact_runs_lines_then_eof(repl, session):
    session.run.return_value = ""
    lines = iter(["x = 1", "x + 1"])

    def fake_read(_prompt):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    repl.interact(read_line=fake_read)
    assert session.run.call_count == 2


def test_interact_accumulates_incomplete_block(repl, session):
    session.run.return_value = ""
    lines = iter(["def f():", "    return 1", ""])

    def fake_read(_prompt):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    repl.interact(read_line=fake_read)
    assert session.run.call_count == 1
    assert "def f()" in session.run.call_args.args[0]


def test_interact_does_not_ship_syntax_error(repl, session):
    lines = iter(["def (:"])

    def fake_read(_prompt):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    repl.interact(read_line=fake_read)
    session.run.assert_not_called()


def test_interact_closes_session(repl, session):
    def fake_read(_prompt):
        raise EOFError

    repl.interact(read_line=fake_read)
    session.close.assert_called_once()


def test_interact_closes_session_on_exit_meta(repl, session):
    lines = iter([":exit"])

    def fake_read(_prompt):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    repl.interact(read_line=fake_read)
    session.close.assert_called_once()
