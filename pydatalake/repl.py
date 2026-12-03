"""Interactive terminal Python REPL that runs on a Databricks cluster.

Each submitted statement or block is evaluated on the cluster via
:class:`pydatalake.remote_session.RemoteSession`, with state persisting across
inputs. A trailing bare expression echoes its ``repr()``, like the stdlib
``>>>`` prompt. This is the terminal counterpart to the notebook magics in
:mod:`pydatalake.magics`; both share the display protocol in
:mod:`pydatalake._display_protocol`.

The :class:`RemoteRepl` class is decoupled from prompt I/O: :meth:`submit` is
pure logic over an injected session, so it can be unit-tested without a TTY.
Later tasks add meta-command dispatch and the ``prompt_toolkit`` loop.
"""

from __future__ import annotations

import codeop
from collections.abc import Callable
from typing import TYPE_CHECKING

from pydatalake._internal.display_protocol import extract_display, make_epilogue
from pydatalake._lazy import install_extras_hint
from pydatalake.exceptions import RemoteExecutionError
from pydatalake.remote_session import rebind_trailing_expr

if TYPE_CHECKING:
    from pydatalake.remote_session import RemoteSession

_EPILOGUE = make_epilogue(html=False)


class _ReplExit(Exception):
    """Internal signal to leave the interactive loop."""


_META_HELP = (
    "Meta-commands:\n"
    "  :exit / :quit      leave the shell (Ctrl-D also works)\n"
    "  :local <code>      run one line in the LOCAL python process\n"
    "  :help              show this help\n"
    "Anything else is Python, run on the cluster."
)


def _make_prompt_reader() -> Callable[[str], str]:
    """Build a line reader backed by a persistent ``prompt_toolkit`` session.

    Lazy-imported: ``prompt_toolkit`` is an optional extra. Surfaces a clear
    install hint if it is missing, matching how RemoteSession handles a missing
    databricks-sdk.
    """
    try:
        from prompt_toolkit import PromptSession
    except ImportError:
        raise ImportError(
            "prompt_toolkit is required for `pydatalake shell` but is not installed.\n"
            f"{install_extras_hint('notebook', 'local')}"
        ) from None
    ptk_session: PromptSession = PromptSession()
    # Wrap rather than return the bound method: PromptSession.prompt is overloaded
    # with many kwargs and a str | None return; the lambda pins the Callable[[str], str].
    return lambda message: ptk_session.prompt(message)


class RemoteRepl:
    """Drive an interactive REPL whose lines run on a Databricks cluster.

    Parameters
    ----------
    session : RemoteSession
        An already-constructed session. The REPL does not resolve clusters
        itself; the CLI command builds the session and injects it here.
    """

    def __init__(self, session: RemoteSession):
        self._session = session

    def submit(self, code: str) -> None:
        """Run one complete statement/block on the cluster and echo any result.

        Rewrites a trailing bare expression to ``_pdl_last`` and appends the
        text-only display epilogue, runs it, prints cleaned stdout, then prints
        the trailing expression's ``repr()`` when its value is not ``None``. A
        :class:`RemoteExecutionError` is printed, not raised, so the loop
        survives user errors.
        """
        rewritten, has_expr = rebind_trailing_expr(code, "_pdl_last")
        to_run = rewritten + "\n" + _EPILOGUE if has_expr else code
        try:
            stdout = self._session.run(to_run)
        except RemoteExecutionError as exc:
            print(f"Remote Traceback (cluster):\n{exc}")
            return
        clean, disp = extract_display(stdout)
        if clean.strip():
            print(clean)
        if disp is not None:
            print(disp[1])

    def _handle_meta(self, line: str) -> bool:
        """Dispatch a ``:``-prefixed meta-command. Return whether it handled the line."""
        stripped = line.strip()
        if not stripped.startswith(":"):
            return False
        if stripped in (":exit", ":quit"):
            raise _ReplExit
        if stripped == ":help":
            print(_META_HELP)
            return True
        if stripped.startswith(":local"):
            local_code = stripped[len(":local") :].strip()
            try:
                exec(compile(local_code, "<repl-local>", "single"))  # noqa: S102
            except Exception as exc:  # surface local errors without exiting
                print(f"Local error: {exc!r}")
            return True
        print(f"Unknown meta-command: {stripped!r}. Try :help")
        return True

    def interact(self, read_line: Callable[[str], str] | None = None) -> None:
        """Run the read-eval-print loop until EOF or ``:exit``.

        Parameters
        ----------
        read_line : callable, optional
            Reads one input line given a prompt string and returns it, raising
            ``EOFError`` at end of input and ``KeyboardInterrupt`` on Ctrl-C.
            Defaults to a ``prompt_toolkit`` session. Injectable for testing.
        """
        if read_line is None:
            read_line = _make_prompt_reader()
        buffer = ""
        prompt = ">>> "
        try:
            while True:
                try:
                    line = read_line(prompt)
                except EOFError:
                    break
                except KeyboardInterrupt:
                    buffer, prompt = "", ">>> "
                    continue

                if not buffer and (not line.strip() or self._handle_meta(line)):
                    continue

                buffer = line if not buffer else f"{buffer}\n{line}"
                try:
                    # "exec" mode: a compound statement compiles as soon as it is
                    # syntactically complete, so (unlike the CPython "single"-mode
                    # REPL) no trailing blank line is needed to close a def/if/for.
                    code = codeop.compile_command(buffer, "<repl>", "exec")
                except (SyntaxError, OverflowError, ValueError) as exc:
                    print(f"SyntaxError: {exc}")
                    buffer, prompt = "", ">>> "
                    continue
                if code is None:
                    prompt = "... "
                    continue
                self.submit(buffer)
                buffer, prompt = "", ">>> "
        except _ReplExit:
            pass
        finally:
            self._session.close()
