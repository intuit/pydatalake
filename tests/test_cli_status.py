"""Tests for status_from_logs CLI helper."""

import logging
from unittest.mock import MagicMock

from pydatalake.cli._internal.helpers import status_from_logs


class TestStatusFromLogs:
    """Test the status_from_logs context manager."""

    def test_updates_spinner_on_log_message(self):
        mock_console = MagicMock()
        mock_status = MagicMock()
        mock_console.status.return_value.__enter__ = MagicMock(return_value=mock_status)
        mock_console.status.return_value.__exit__ = MagicMock(return_value=False)

        logger = logging.getLogger("pydatalake")

        with status_from_logs(mock_console, "Starting…"):
            logger.info("Executing on athena…")

        mock_status.update.assert_called_with("[bold blue]Executing on athena…[/]")

    def test_multiple_updates(self):
        mock_console = MagicMock()
        mock_status = MagicMock()
        mock_console.status.return_value.__enter__ = MagicMock(return_value=mock_status)
        mock_console.status.return_value.__exit__ = MagicMock(return_value=False)

        logger = logging.getLogger("pydatalake")

        with status_from_logs(mock_console, "Starting…"):
            logger.info("Checking cache…")
            logger.info("Executing on sqlwarehouse…")

        calls = [c.args[0] for c in mock_status.update.call_args_list]
        assert "[bold blue]Checking cache…[/]" in calls
        assert "[bold blue]Executing on sqlwarehouse…[/]" in calls

    def test_initial_message_shown(self):
        mock_console = MagicMock()
        mock_status = MagicMock()
        mock_console.status.return_value.__enter__ = MagicMock(return_value=mock_status)
        mock_console.status.return_value.__exit__ = MagicMock(return_value=False)

        with status_from_logs(mock_console, "Initializing…"):
            pass

        mock_console.status.assert_called_once_with("[bold blue]Initializing…[/]", spinner="dots")

    def test_restores_logger_state(self):
        mock_console = MagicMock()
        mock_status = MagicMock()
        mock_console.status.return_value.__enter__ = MagicMock(return_value=mock_status)
        mock_console.status.return_value.__exit__ = MagicMock(return_value=False)

        logger = logging.getLogger("pydatalake")
        original_level = logger.level
        original_propagate = logger.propagate

        with status_from_logs(mock_console, "Test…"):
            assert logger.propagate is False

        assert logger.level == original_level
        assert logger.propagate == original_propagate

    def test_removes_handler_on_exit(self):
        mock_console = MagicMock()
        mock_status = MagicMock()
        mock_console.status.return_value.__enter__ = MagicMock(return_value=mock_status)
        mock_console.status.return_value.__exit__ = MagicMock(return_value=False)

        logger = logging.getLogger("pydatalake")
        handler_count_before = len(logger.handlers)

        with status_from_logs(mock_console, "Test…"):
            pass

        assert len(logger.handlers) == handler_count_before

    def test_cleans_up_on_exception(self):
        mock_console = MagicMock()
        mock_status = MagicMock()
        mock_console.status.return_value.__enter__ = MagicMock(return_value=mock_status)
        mock_console.status.return_value.__exit__ = MagicMock(return_value=False)

        logger = logging.getLogger("pydatalake")
        original_level = logger.level
        handler_count_before = len(logger.handlers)

        try:
            with status_from_logs(mock_console, "Test…"):
                raise ValueError("boom")
        except ValueError:
            pass

        assert logger.level == original_level
        assert len(logger.handlers) == handler_count_before
