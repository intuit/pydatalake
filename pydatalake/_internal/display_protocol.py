"""Shared sentinel protocol for shipping a trailing expression's display back.

Both the notebook magics (:mod:`pydatalake.magics`) and the terminal REPL
(:mod:`pydatalake.repl`) run a remote epilogue that binds a cell/line's final
expression to ``_pdl_last``, then prints its rendering base64-encoded on a
single sentinel-framed line. The local side strips those lines from stdout and
decodes the last one. Keeping the protocol in one place stops the two
front-ends from drifting apart.
"""

from __future__ import annotations

import base64
import logging

_logger = logging.getLogger(__name__)

# One line, base64 payload so multi-line HTML/repr never spans lines. The parser
# takes the LAST match, so user code printing this string cannot shadow the
# epilogue we append.
DISP_SENTINEL = "__PDL_DISP__"

# The Databricks Commands API injects this when a command's stdout exceeds its
# size cap, dropping the overflow — which can destroy a large display payload.
# Kept as a local copy (mirrors ``dbx._remote_context._OUTPUT_TRUNCATED_MARKER``)
# so this dependency-light display module stays free of the dbx/SDK layer.
_OUTPUT_TRUNCATED_MARKER = "max output size exceeded"


def make_epilogue(*, html: bool) -> str:
    """Build the remote epilogue that ships ``_pdl_last``'s rendering back.

    The caller must have already bound the trailing expression to ``_pdl_last``
    (e.g. via :func:`pydatalake.remote_session.rebind_trailing_expr`).

    Parameters
    ----------
    html : bool
        When ``True``, pick the payload in this order: the trailing object's
        ``_repr_html_()`` (tagged ``html``); else an active matplotlib figure
        rendered to PNG (tagged ``png``); else ``repr()`` of the trailing object
        (tagged ``text``). The figure is read from ``matplotlib.pyplot``'s
        current-figure state, not the trailing expression, because plotting
        calls return an ``Axes`` / ``list[Line2D]`` / ``None`` that carry no
        ``_repr_png_``. matplotlib is never imported here; a figure is captured
        only if the user's cell already imported ``pyplot``. For the ``png``
        kind the image bytes are written to a driver file
        ``/tmp/pydatalake_disp_<uuid>.png`` and the payload carries that path,
        not the bytes (the Commands API caps inline stdout). ``plt.show()`` is
        unsupported (the inline backend clears the figure before capture) and
        yields a short reminder note. When ``False``, always ship ``repr()``
        tagged ``text`` (the terminal REPL has no HTML or figure rendering).

    Returns
    -------
    str
        Syntactically valid Python source to append after the user's code.
    """
    if html:
        # Capture order: a trailing object's own _repr_html_ wins; otherwise an
        # active matplotlib figure (drawn by this cell) is shipped as a PNG;
        # otherwise the trailing object's repr. The figure is keyed off pyplot's
        # current-figure state, NOT _pdl_last, because plotting calls return an
        # Axes / list[Line2D] / None — none of which carry _repr_png_ — yet the
        # notebook still expects the plot to render. We never import matplotlib;
        # we only act if the user's cell already imported pyplot.
        #
        # ``plt.show()`` is unsupported: the cluster's matplotlib_inline backend
        # *unregisters* figures on show(), so by the time this epilogue runs
        # there is no current figure to capture. We detect that case (pyplot
        # loaded, fignums now empty) and return a short note instead of nothing,
        # rather than wrap show() (fragile; matplotlib is often imported inside
        # the cell, so there is no reliable point to patch it beforehand).
        render = (
            '_pdl_html = getattr(_pdl_last, "_repr_html_", None)\n'
            "_pdl_rendered = _pdl_html() if callable(_pdl_html) else None\n"
            "_pdl_fig_png = None\n"
            "_pdl_show_note = None\n"
            "if _pdl_rendered is None:\n"
            "    import sys as _pdl_sys\n"
            '    _pdl_plt = _pdl_sys.modules.get("matplotlib.pyplot")\n'
            "    if _pdl_plt is not None and _pdl_plt.get_fignums():\n"
            "        _pdl_fig = _pdl_plt.gcf()\n"
            "        if _pdl_fig.get_axes():\n"
            "            import io as _pdl_io\n"
            "            _pdl_buf = _pdl_io.BytesIO()\n"
            '            _pdl_fig.savefig(_pdl_buf, format="png", bbox_inches="tight")\n'
            "            _pdl_fig_png = _pdl_buf.getvalue()\n"
            "            _pdl_plt.close(_pdl_fig)\n"
            "            del _pdl_io, _pdl_buf\n"
            "        del _pdl_fig\n"
            "    elif _pdl_plt is not None and _pdl_last is None:\n"
            "        _pdl_show_note = (\n"
            '            "pydatalake: no figure to display. If you called '
            'plt.show(), remove it — "\n'
            '            "end the cell on the plot (e.g. df.plot()) and the '
            'figure renders automatically."\n'
            "        )\n"
            "    del _pdl_sys, _pdl_plt\n"
            "if _pdl_rendered is not None:\n"
            '    _pdl_kind, _pdl_text = "html", _pdl_rendered\n'
            "elif _pdl_fig_png is not None:\n"
            "    import uuid as _pdl_uuid\n"
            '    _pdl_text = "/tmp/pydatalake_disp_%s.png" % _pdl_uuid.uuid4().hex[:16]\n'
            '    with open(_pdl_text, "wb") as _pdl_f:\n'
            "        _pdl_f.write(_pdl_fig_png)\n"
            '    _pdl_kind = "png"\n'
            "    del _pdl_uuid, _pdl_f\n"
            "elif _pdl_show_note is not None:\n"
            '    _pdl_kind, _pdl_text = "text", _pdl_show_note\n'
            "elif _pdl_last is not None:\n"
            '    _pdl_kind, _pdl_text = "text", repr(_pdl_last)\n'
            "else:\n"
            "    _pdl_kind, _pdl_text = None, None\n"
        )
        cleanup = (
            "del _pdl_html, _pdl_rendered, _pdl_fig_png, _pdl_show_note, _pdl_kind, _pdl_text\n"
        )
    else:
        render = (
            "_pdl_kind, _pdl_text = "
            '("text", repr(_pdl_last)) if _pdl_last is not None else (None, None)\n'
        )
        cleanup = "del _pdl_kind, _pdl_text\n"

    return (
        "import base64 as _pdl_b64\n"
        # The capture block runs whether or not a trailing expression was bound:
        # a figure drawn by the cell should render even when the last statement
        # is not an expression. _pdl_last is normalised to None if unbound.
        "_pdl_last = globals().get('_pdl_last', None)\n"
        f"{render}"
        "if _pdl_kind is not None:\n"
        "    print(\n"
        f'        "{DISP_SENTINEL}",\n'
        "        _pdl_kind,\n"
        '        _pdl_b64.b64encode(_pdl_text.encode("utf-8")).decode(),\n'
        "    )\n"
        f"{cleanup}"
        "del _pdl_b64, _pdl_last\n"
    )


def extract_display(stdout: str) -> tuple[str, tuple[str, str] | None]:
    """Pull the display payload out of remote stdout.

    Returns ``(clean_stdout, (kind, text) | None)`` where the sentinel line(s)
    are stripped from ``clean_stdout`` and the last payload wins.

    Parameters
    ----------
    stdout : str
        Raw stdout string from the remote cluster execution.

    Returns
    -------
    tuple[str, tuple[str, str] | None]
        A pair of ``(clean_stdout, display_payload)`` where ``display_payload``
        is ``(kind, text)`` for the last sentinel line found, or ``None`` if no
        sentinel line was present.

    Notes
    -----
    Decoding is lenient (``base64.b64decode`` without ``validate``) so a stray
    byte in the cluster's output doesn't reject the whole payload; a line that
    still fails to decode is dropped rather than crashing or dumping base64
    noise. If the command's stdout was truncated past the API's size cap and no
    payload survived, a short "too large" note is returned instead of nothing.
    """
    kept: list[str] = []
    disp: tuple[str, str] | None = None
    for line in stdout.splitlines():
        parts = line.split(" ", 2)
        if parts[0] == DISP_SENTINEL and len(parts) == 3:
            _, kind, payload = parts
            try:
                disp = (kind, base64.b64decode(payload).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                _logger.debug("Discarding undecodable display payload (kind=%r)", kind)
        else:
            kept.append(line)
    if disp is None and _OUTPUT_TRUNCATED_MARKER in stdout:
        # The cluster capped this command's stdout and dropped the overflow, so
        # the display payload (e.g. a very large _repr_html_) couldn't be
        # recovered. Surface a clear note instead of rendering nothing.
        disp = (
            "text",
            "pydatalake: output too large to display — the cluster truncated it. "
            "Show fewer rows/columns (e.g. df.head() or a column subset).",
        )
    return "\n".join(kept), disp
