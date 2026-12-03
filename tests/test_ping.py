"""Tests for pydatalake.cli.query.ping parallel execution and timeout."""

from __future__ import annotations

import json
import time
from unittest.mock import patch

from pydatalake.cli.query.ping import _PING_TIMEOUT_SECONDS

# The glyphs rich's ``Spinner("dots")`` cycles through; used to assert the
# spinner rendered/animated rather than sitting on a single frozen frame.
_DOTS_FRAMES = set("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏")


def _slow_ping(backend: str) -> tuple:
    time.sleep(_PING_TIMEOUT_SECONDS + 5)
    return ("ok", 0.0, None)


def test_ping_backends_run_in_parallel():
    """Both backends complete faster than running them sequentially would."""
    from pydatalake.cli.query.ping import _BACKENDS_TO_TEST

    # A large per-ping sleep makes the parallel/sequential gap dwarf the fixed
    # CLI-runner + thread-scheduling overhead that flakes a small absolute
    # ceiling on contended CI agents.
    per_ping = 0.5
    n = len(_BACKENDS_TO_TEST)

    def _fast_ping(backend: str) -> tuple:
        time.sleep(per_ping)
        return ("ok", per_ping, None)

    with patch("pydatalake.cli.query.ping._ping_one", side_effect=_fast_ping):
        t0 = time.monotonic()
        from typer.testing import CliRunner

        from pydatalake.cli import app

        runner = CliRunner()
        runner.invoke(app, ["ping", "--format", "json"])
        elapsed = time.monotonic() - t0

    # The real invariant is "faster than sequential". Parallel run ≈ per_ping
    # (+overhead); sequential would be n * per_ping. Bound just under sequential
    # so the test only fails if parallelism truly broke — tolerating up to
    # ~(n-1)*per_ping of overhead (0.45s for n=2) before flaking, well above the
    # CLI-runner + scheduling overhead seen even on contended CI agents.
    sequential = n * per_ping
    bound = sequential - 0.05
    assert elapsed < bound, (
        f"Expected parallel execution (< {bound:.2f}s, sequential would be "
        f"{sequential:.2f}s) but took {elapsed:.2f}s"
    )


def test_ping_timeout_returns_failed():
    """Slow backends share one deadline (non-live path) and are marked failed.

    Both backends sleep past the timeout, so a single shared deadline finishes
    in ~1s; a per-backend timeout loop would take ~len(backends) * 1s. The
    ceiling is set below that so this fails if the shared deadline regresses.
    """
    from pydatalake.cli.query.ping import _BACKENDS_TO_TEST

    with patch("pydatalake.cli.query.ping._ping_one", side_effect=_slow_ping):
        from typer.testing import CliRunner

        from pydatalake.cli import app

        runner = CliRunner()
        t0 = time.monotonic()
        result = runner.invoke(app, ["ping", "--format", "json", "--verbose", "--timeout", "1"])
        elapsed = time.monotonic() - t0

    # Shared deadline => ~1s regardless of backend count. Bound below
    # 2 * timeout so a regression to per-backend timeouts trips this.
    ceiling = 1 + len(_BACKENDS_TO_TEST) * 0.4
    assert elapsed < ceiling, f"Expected shared ~1s deadline but took {elapsed:.2f}s"
    assert "timed out" in result.output


def test_ping_timeout_message_is_backend_neutral():
    """Timeout error message uses backend-neutral wording (not warehouse-specific)."""
    with patch("pydatalake.cli.query.ping._ping_one", side_effect=_slow_ping):
        from typer.testing import CliRunner

        from pydatalake.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["ping", "--format", "json", "--verbose", "--timeout", "1"])

    assert "backend may still be starting" in result.output


def test_ping_unconfigured_athena_skips_connection():
    """Unconfigured athena returns not_configured without probing AWS or boto3."""
    with patch("pydatalake.cli._internal.helpers.load_config", return_value={}):
        from pydatalake.cli.query.ping import _ping_one

        state, elapsed, error = _ping_one("athena")

    assert state == "not_configured"
    assert elapsed == 0.0
    assert error is None


def test_ping_unconfigured_athena_json_output():
    """Ping with unconfigured athena shows not_configured in JSON output."""
    with patch(
        "pydatalake.cli.query.ping._ping_one",
        side_effect=lambda b: ("not_configured", 0.0, None),
    ):
        from typer.testing import CliRunner

        from pydatalake.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["ping", "-b", "athena", "--format", "json"])

    payload = json.loads(result.output)
    assert payload["backends"]["athena"]["state"] == "not_configured"


def test_render_ping_grid_running_row_shows_spinner_and_elapsed():
    from rich.console import Console
    from rich.spinner import Spinner

    from pydatalake.cli.query.ping import _render_ping_grid

    spinner = Spinner("dots")
    grid = _render_ping_grid(
        {"sqlwarehouse": ("running", 1.4, None)},
        verbose=False,
        spinner=spinner,
    )
    console = Console(width=80)
    out = console.capture()
    with out:
        console.print(grid)
    text = out.get()
    # The "dots" spinner renders some braille frame from its cycle; which
    # frame depends on wall-clock time, so accept any of them.
    assert any(ch in _DOTS_FRAMES for ch in text), f"no spinner frame in {text!r}"
    assert "1.4s" in text


def test_render_ping_grid_ok_row_matches_panel_format():
    from rich.console import Console

    from pydatalake.cli.query.ping import _render_ping_grid

    grid = _render_ping_grid(
        {"athena": ("ok", 0.8, None)},
        verbose=False,
    )
    console = Console(width=80)
    cap = console.capture()
    with cap:
        console.print(grid)
    text = cap.get()
    assert "0.8s" in text
    assert "✔" in text  # _STATUS_ICON connected glyph


def test_ping_json_emits_no_spinner_on_stderr():
    """--format json path prints clean JSON to stdout, nothing to stderr."""
    per_ping = 0.05

    def _fast_ping(backend: str) -> tuple:
        time.sleep(per_ping)
        return ("ok", per_ping, None)

    from typer.testing import CliRunner

    from pydatalake.cli import app

    with patch("pydatalake.cli.query.ping._ping_one", side_effect=_fast_ping):
        # Click 8.2+ always separates stderr; result.stderr is available without
        # any extra CliRunner flag (older mix_stderr=False is gone in this click).
        runner = CliRunner()
        result = runner.invoke(app, ["ping", "--format", "json"])

    payload = json.loads(result.stdout)
    assert payload["status"] in {"ok", "partial", "failed", "not_configured"}
    assert result.stderr == ""


def test_ping_non_tty_skips_live_but_still_reports():
    """Non-TTY (CliRunner) must not animate; final states still correct."""
    per_ping = 0.05

    def _fast_ping(backend: str) -> tuple:
        time.sleep(per_ping)
        return ("ok", per_ping, None)

    from typer.testing import CliRunner

    from pydatalake.cli import app

    with patch("pydatalake.cli.query.ping._ping_one", side_effect=_fast_ping):
        runner = CliRunner()
        result = runner.invoke(app, ["ping"])

    assert result.exit_code == 0
    # No spinner braille frames leaked into output.
    assert "⠋" not in result.output


def test_run_pings_live_marks_unresolved_backend_as_timed_out():
    """Direct unit test for _run_pings_live with timeout fallback.

    This tests the live-path timeout behavior that CliRunner cannot reach
    (non-TTY means Live is a no-op). We use a real ThreadPoolExecutor with
    a slow future and a non-TTY console to verify timeout handling.
    """
    from concurrent.futures import ThreadPoolExecutor

    from rich.console import Console

    from pydatalake.cli.query.ping import _run_pings_live

    def _slow(backend: str) -> tuple:
        time.sleep(5)
        return ("ok", 5.0, None)

    def _quick(backend: str) -> tuple:
        return ("ok", 0.01, None)

    def _dispatch(backend: str) -> tuple:
        return _quick(backend) if backend == "athena" else _slow(backend)

    executor = ThreadPoolExecutor(max_workers=2)
    futures = {
        executor.submit(_dispatch, "athena"): "athena",
        executor.submit(_dispatch, "sqlwarehouse"): "sqlwarehouse",
    }
    # force_terminal=False -> Live renders as no-op; logic still runs.
    err_console = Console(stderr=True, force_terminal=False)
    results = _run_pings_live(futures, timeout=1, verbose=False, err_console=err_console)
    executor.shutdown(wait=False, cancel_futures=True)

    assert results["athena"][0] == "ok"
    assert results["sqlwarehouse"][0] == "failed"
    assert "timed out after 1s" in results["sqlwarehouse"][2]


def test_run_pings_live_animates_spinner_during_wait():
    """The spinner must advance across refreshes while a backend is pending.

    Regression guard: an earlier version handed Live a static grid with a
    frozen spinner frame, so nothing animated during the wait. Here we drive
    _run_pings_live against a forced-terminal buffer and assert the output
    contains at least two distinct "dots" braille frames — proof that Live's
    auto-refresh re-rendered the live Spinner more than once.
    """
    import io
    from concurrent.futures import ThreadPoolExecutor

    from rich.console import Console

    from pydatalake.cli.query.ping import _run_pings_live

    def _slow(backend: str) -> tuple:
        time.sleep(0.6)
        return ("ok", 0.6, None)

    executor = ThreadPoolExecutor(max_workers=1)
    futures = {executor.submit(_slow, "sqlwarehouse"): "sqlwarehouse"}

    buffer = io.StringIO()
    # force_terminal=True makes Live actually animate into the buffer.
    err_console = Console(file=buffer, force_terminal=True)
    results = _run_pings_live(futures, timeout=5, verbose=False, err_console=err_console)
    executor.shutdown(wait=False, cancel_futures=True)

    assert results["sqlwarehouse"][0] == "ok"
    # The "dots" spinner cycles ⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏; ≥2 distinct frames => it moved.
    seen = {ch for ch in buffer.getvalue() if ch in _DOTS_FRAMES}
    assert len(seen) >= 2, f"spinner did not animate; frames seen: {seen!r}"


def test_run_pings_live_returns_submit_order_not_finish_order():
    """Rows stay in submit order even when a later backend finishes first.

    Regression guard for stable panel ordering: sqlwarehouse is submitted
    first but athena resolves first, so a finish-order return would put athena
    first. The returned dict must keep submit order (sqlwarehouse, athena) so
    the final panel matches the live animation's fixed row positions.
    """
    from concurrent.futures import ThreadPoolExecutor

    from rich.console import Console

    from pydatalake.cli.query.ping import _run_pings_live

    def _dispatch(backend: str) -> tuple:
        if backend == "athena":
            return ("ok", 0.01, None)  # finishes first
        time.sleep(0.4)
        return ("ok", 0.4, None)  # sqlwarehouse finishes later

    executor = ThreadPoolExecutor(max_workers=2)
    # Insertion order here is the submit order the panel must preserve.
    futures = {
        executor.submit(_dispatch, "sqlwarehouse"): "sqlwarehouse",
        executor.submit(_dispatch, "athena"): "athena",
    }
    err_console = Console(stderr=True, force_terminal=False)
    results = _run_pings_live(futures, timeout=5, verbose=False, err_console=err_console)
    executor.shutdown(wait=False, cancel_futures=True)

    assert list(results.keys()) == ["sqlwarehouse", "athena"]
