"""Tests for the shared remote-display sentinel protocol."""

from __future__ import annotations

import base64

import pytest

from pydatalake._internal.display_protocol import (
    DISP_SENTINEL,
    extract_display,
    make_epilogue,
)


def _encode_disp(kind: str, text: str) -> str:
    payload = base64.b64encode(text.encode("utf-8")).decode()
    return f"{DISP_SENTINEL} {kind} {payload}"


def test_extract_display_pulls_last_payload_and_strips_line():
    stdout = "\n".join(["hello", _encode_disp("text", "42"), "world"])
    clean, disp = extract_display(stdout)
    assert clean == "hello\nworld"
    assert disp == ("text", "42")


def test_extract_display_last_wins():
    stdout = "\n".join([_encode_disp("text", "first"), _encode_disp("text", "second")])
    _, disp = extract_display(stdout)
    assert disp == ("text", "second")


def test_extract_display_none_when_absent():
    clean, disp = extract_display("just stdout\nlines")
    assert clean == "just stdout\nlines"
    assert disp is None


def test_extract_display_returns_png_path_verbatim():
    path = "/tmp/pydatalake_disp_deadbeef0badf00d.png"
    payload = base64.b64encode(path.encode("utf-8")).decode()
    stdout = f"line one\n{DISP_SENTINEL} png {payload}\nline two"
    clean, disp = extract_display(stdout)
    assert clean == "line one\nline two"
    assert disp == ("png", path)


def test_extract_display_undecodable_line_dropped_not_raised():
    # A sentinel line whose payload can't be base64-decoded (bad padding) is
    # dropped (not crashed on, not dumped as base64 noise).
    bad = f"{DISP_SENTINEL} html abc"
    _, disp = extract_display(f"before\n{bad}\nafter")
    assert disp is None


def test_extract_display_valid_after_undecodable_still_extracts():
    bad = f"{DISP_SENTINEL} html abc"
    good = _encode_disp("text", "ok")
    _, disp = extract_display("\n".join([bad, good]))
    assert disp == ("text", "ok")


def test_extract_display_truncated_output_returns_note():
    # When the cluster caps stdout, the sentinel payload is cut off (undecodable)
    # and the truncation marker is present — surface a note, not nothing.
    stdout = (
        f"{DISP_SENTINEL} html <truncated-not-base64\n"
        "*** WARNING: max output size exceeded, skipping output. ***"
    )
    _, disp = extract_display(stdout)
    assert disp is not None
    assert disp[0] == "text"
    assert "too large" in disp[1]


def test_make_epilogue_text_only_has_no_html_branch():
    epi = make_epilogue(html=False)
    assert "_repr_html_" not in epi
    assert DISP_SENTINEL in epi


def test_make_epilogue_html_has_html_branch():
    epi = make_epilogue(html=True)
    assert "_repr_html_" in epi


def _run_epilogue(epi: str, last: object) -> str:
    """Exec a generated epilogue with ``_pdl_last`` bound and capture stdout.

    The epilogue is source that runs on the cluster; running it locally with a
    captured stdout proves the generated code is both syntactically valid and
    behaviourally correct, not merely the right substring.
    """
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(epi, "<epilogue>", "exec"), {"_pdl_last": last})  # noqa: S102
    return out.getvalue()


def test_make_epilogue_text_round_trips_through_extract():
    disp = extract_display(_run_epilogue(make_epilogue(html=False), 42))[1]
    assert disp == ("text", "42")


def test_make_epilogue_html_prefers_repr_html_then_falls_back():
    class _HasHtml:
        def _repr_html_(self) -> str:
            return "<b>hi</b>"

    html_disp = extract_display(_run_epilogue(make_epilogue(html=True), _HasHtml()))[1]
    assert html_disp == ("html", "<b>hi</b>")
    # No _repr_html_ -> falls back to repr, tagged text.
    text_disp = extract_display(_run_epilogue(make_epilogue(html=True), 7))[1]
    assert text_disp == ("text", "7")


def test_make_epilogue_emits_nothing_for_none():
    assert _run_epilogue(make_epilogue(html=False), None) == ""


def _exec_epilogue(epi: str, namespace: dict) -> str:
    """Exec a generated epilogue against ``namespace`` and capture stdout.

    Unlike :func:`_run_epilogue`, the caller supplies the namespace so a test
    can pre-populate ``matplotlib.pyplot`` / a current figure (the real driver
    of the ``png`` path) and inspect the post-exec namespace for leaks.
    """
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(epi, "<epilogue>", "exec"), namespace)  # noqa: S102
    return out.getvalue()


def _draw_figure():
    """Draw a real matplotlib figure on the Agg backend (headless, like a cluster).

    Returns the trailing ``Axes`` — matching ``df.plot()`` / ``ax.plot(...)``,
    whose return value has no ``_repr_png_`` and so must be captured via
    pyplot's current-figure state instead.
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ax = plt.subplot()
    ax.plot([1, 2, 3], [1, 4, 9])
    return ax


def test_make_epilogue_html_wins_over_a_drawn_figure():
    pytest.importorskip("matplotlib")

    class _HasHtml:
        def _repr_html_(self) -> str:
            return "<b>hi</b>"

    ax = _draw_figure()  # a figure is current, but the trailing object has HTML
    _ = ax
    disp = extract_display(_exec_epilogue(make_epilogue(html=True), {"_pdl_last": _HasHtml()}))[1]
    assert disp == ("html", "<b>hi</b>")


def test_make_epilogue_captures_current_figure_as_png():
    import os

    pytest.importorskip("matplotlib")

    ax = _draw_figure()  # X_test.plot() returns an Axes; the figure is current
    stdout = _exec_epilogue(make_epilogue(html=True), {"_pdl_last": ax})
    _, disp = extract_display(stdout)
    assert disp is not None
    kind, path = disp
    try:
        assert kind == "png"
        assert path.startswith("/tmp/pydatalake_disp_")
        assert path.endswith(".png")
        with open(path, "rb") as f:
            assert f.read().startswith(b"\x89PNG")
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_make_epilogue_captures_figure_even_when_trailing_expr_is_none():
    import os

    pytest.importorskip("matplotlib")

    _draw_figure()  # cell ends in e.g. plt.show(): _pdl_last unbound, figure current
    stdout = _exec_epilogue(make_epilogue(html=True), {})
    _, disp = extract_display(stdout)
    assert disp is not None
    try:
        assert disp[0] == "png"
    finally:
        if os.path.exists(disp[1]):
            os.remove(disp[1])


def test_make_epilogue_no_figure_falls_back_to_text():
    pytest.importorskip("matplotlib")

    import matplotlib.pyplot as plt

    plt.close("all")  # no current figure
    _, disp = extract_display(_exec_epilogue(make_epilogue(html=True), {"_pdl_last": 42}))
    assert disp == ("text", "42")


def test_make_epilogue_notes_when_show_cleared_the_figure():
    # The cluster's matplotlib_inline backend unregisters figures on show(), so
    # by epilogue time pyplot is loaded but has no current figure and the cell's
    # trailing expression is None (plt.show() returns None). Emit a help note,
    # not silence.
    pytest.importorskip("matplotlib")

    import matplotlib.pyplot as plt

    plt.close("all")  # simulate post-show(): pyplot loaded, no current figure
    _, disp = extract_display(_exec_epilogue(make_epilogue(html=True), {"_pdl_last": None}))
    assert disp is not None
    assert disp[0] == "text"
    assert "plt.show()" in disp[1]


def test_make_epilogue_terminal_path_is_text_only():
    # The REPL (html=False) has no HTML/figure rendering, so it must ship only
    # repr text and never reference matplotlib.
    epi = make_epilogue(html=False)
    assert "matplotlib" not in epi
    assert "savefig" not in epi
    assert _run_epilogue(epi, 7) != ""
    assert _run_epilogue(epi, None) == ""


def test_make_epilogue_png_path_leaves_no_stray_names():
    import os

    pytest.importorskip("matplotlib")

    ax = _draw_figure()
    ns = {"_pdl_last": ax}
    stdout = _exec_epilogue(make_epilogue(html=True), ns)
    try:
        leaked = [k for k in ns if k.startswith("_pdl_")]
        assert leaked == [], f"leaked names: {leaked}"
    finally:
        _, disp = extract_display(stdout)
        if disp and disp[0] == "png" and os.path.exists(disp[1]):
            os.remove(disp[1])
