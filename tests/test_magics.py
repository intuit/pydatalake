"""Tests for the hidden IPython magics (pydatalake.magics)."""

from __future__ import annotations

import base64
from unittest.mock import MagicMock, patch

import narwhals as nw
import pandas as pd
import pytest
from IPython.core.error import UsageError
from IPython.testing import globalipapp

from pydatalake._internal.display_protocol import DISP_SENTINEL as _DISP_SENTINEL
from pydatalake.exceptions import (
    AuthenticationError,
    MutationNotAllowedError,
    RemoteExecutionError,
)
from pydatalake.magics import (
    PydatalakeMagics,
    _build_remote_sql_code,
    _extract_display,
    _parse_connect_args,
    _render_display,
    _split_cell_for_display,
    _split_names,
    _validate_remote_var,
    load_ipython_extension,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def ip():
    """A shared InteractiveShell instance for magic invocation.

    ``start_ipython()`` self-guards to run only once per process, so it returns
    the shell on the first call and ``None`` after; fetch the singleton via the
    rebound ``get_ipython`` to stay robust across tests.
    """
    globalipapp.start_ipython()
    return globalipapp.get_ipython()


@pytest.fixture
def magics(ip):
    """Register fresh magics with RemoteSession patched; yield (instance, mock_cls)."""
    with patch("pydatalake.magics.RemoteSession") as mock_cls:
        load_ipython_extension(ip)
        instance = ip.magics_manager.registry["PydatalakeMagics"]
        yield instance, mock_cls


def _connect(ip, magics, cluster_id="c-123"):
    """Helper: connect and return the mocked session instance."""
    instance, mock_cls = magics
    session = MagicMock()
    mock_cls.return_value = session
    ip.run_line_magic("pdl_connect", f"cluster_id={cluster_id}")
    return session


# ---------------------------------------------------------------------------
# %pdl_connect
# ---------------------------------------------------------------------------


def test_connect_binds_session(ip, magics):
    instance, mock_cls = magics
    session = _connect(ip, magics)
    mock_cls.assert_called_once_with(cluster_id="c-123")
    assert instance._session is session
    # Connect now establishes the execution context eagerly.
    session.connect.assert_called_once_with()


def test_connect_failure_wrapped_and_unbound(ip, magics):
    """A failed connect surfaces as UsageError and leaves no half-bound session."""
    instance, mock_cls = magics
    session = MagicMock()
    session.connect.side_effect = RuntimeError("cluster TERMINATED")
    mock_cls.return_value = session
    with pytest.raises(UsageError, match="Failed to connect"):
        ip.run_line_magic("pdl_connect", "cluster_id=c-123")
    assert instance._session is None
    # The half-built session is torn down rather than orphaned.
    session.close.assert_called_once()


def test_reconnect_failure_unbinds_prior_session(ip, magics):
    """A failed reconnect must not leave the old (closed) session bound."""
    instance, mock_cls = magics
    first = MagicMock()
    second = MagicMock()
    second.connect.side_effect = RuntimeError("cluster TERMINATED")
    mock_cls.side_effect = [first, second]

    ip.run_line_magic("pdl_connect", "cluster_id=a")
    assert instance._session is first

    with pytest.raises(UsageError, match="Failed to connect"):
        ip.run_line_magic("pdl_connect", "cluster_id=b")
    # Prior session was closed and unbound; no stale session survives.
    first.close.assert_called_once()
    assert instance._session is None


def test_connect_no_args_uses_config(ip, magics):
    instance, mock_cls = magics
    session = MagicMock()
    mock_cls.return_value = session
    ip.run_line_magic("pdl_connect", "")
    # No kwargs passed -> RemoteSession resolves the cluster from env/config.
    mock_cls.assert_called_once_with()
    assert instance._session is session


def test_connect_rebind_closes_prior(ip, magics):
    instance, mock_cls = magics
    first = MagicMock()
    second = MagicMock()
    mock_cls.side_effect = [first, second]
    ip.run_line_magic("pdl_connect", "cluster_id=a")
    ip.run_line_magic("pdl_connect", "cluster_id=b")
    first.close.assert_called_once()
    assert instance._session is second


# ---------------------------------------------------------------------------
# %%pdl_remote
# ---------------------------------------------------------------------------


def test_remote_requires_session(ip, magics):
    instance, _ = magics
    instance._session = None
    with pytest.raises(UsageError, match="pdl_connect"):
        ip.run_cell_magic("pdl_remote", "", "x = 1")


def test_remote_input_injection(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    ip.user_ns["a"] = 42
    ip.run_cell_magic("pdl_remote", "-i a", "b = a + 1")
    session.set.assert_called_once_with("a", 42)


def test_remote_input_missing_raises(ip, magics):
    _connect(ip, magics)
    ip.user_ns.pop("missing_var", None)
    with pytest.raises(UsageError, match="missing_var"):
        ip.run_cell_magic("pdl_remote", "-i missing_var", "x = 1")


def test_remote_output_pull(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    session.get.return_value = "pulled"
    ip.run_cell_magic("pdl_remote", "-o b", "b = 1")
    session.get.assert_called_once_with("b")
    assert ip.user_ns["b"] == "pulled"


def test_remote_error_reformatted(ip, magics):
    session = _connect(ip, magics)
    session.run.side_effect = RemoteExecutionError("boom")
    with pytest.raises(UsageError, match="Remote Traceback"):
        ip.run_cell_magic("pdl_remote", "", "raise ValueError()")


def test_remote_prints_stdout(ip, magics, capsys):
    session = _connect(ip, magics)
    session.run.return_value = "hello from cluster"
    ip.run_cell_magic("pdl_remote", "", "print('hello from cluster')")
    assert "hello from cluster" in capsys.readouterr().out


def test_remote_default_timeout_not_forwarded(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    ip.run_cell_magic("pdl_remote", "", "x = 1")
    assert "timeout" not in session.run.call_args.kwargs


def test_remote_timeout_forwarded(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    ip.run_cell_magic("pdl_remote", "-t 1800", "x = 1")
    assert session.run.call_args.kwargs["timeout"] == 1800


# ---------------------------------------------------------------------------
# %%pdl_local
# ---------------------------------------------------------------------------


def test_local_runs_in_local_shell(ip, magics):
    ip.run_cell_magic("pdl_local", "", "loc_var = 7 * 6")
    assert ip.user_ns["loc_var"] == 42


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_split_names():
    assert _split_names("a, b ,c") == ["a", "b", "c"]
    assert _split_names("") == []
    assert _split_names(None) == []
    assert _split_names(" , ,a") == ["a"]


def test_parse_connect_args_valid():
    assert _parse_connect_args("cluster_id=c1 profile=p1") == {
        "cluster_id": "c1",
        "profile": "p1",
    }
    assert _parse_connect_args("") == {}


def test_parse_connect_args_cluster_name_quoted():
    assert _parse_connect_args('cluster_name="My Cluster"') == {"cluster_name": "My Cluster"}


def test_connect_by_name_binds_session(ip, magics):
    instance, mock_cls = magics
    session = MagicMock()
    mock_cls.return_value = session
    ip.run_line_magic("pdl_connect", 'cluster_name="My Cluster"')
    mock_cls.assert_called_once_with(cluster_name="My Cluster")
    assert instance._session is session


def test_parse_connect_args_bad_key():
    with pytest.raises(UsageError, match="Unknown option"):
        _parse_connect_args("bogus=1")


def test_parse_connect_args_no_equals():
    with pytest.raises(UsageError, match="key=value"):
        _parse_connect_args("cluster_id")


def test_split_cell_expr_appends_epilogue():
    code, has_display = _split_cell_for_display("x = 1\nx + 1")
    assert has_display is True
    assert "_pdl_last = x + 1" in code
    assert _DISP_SENTINEL in code


def test_split_cell_non_expr_unchanged():
    cell = "x = 1\ny = 2"
    code, has_display = _split_cell_for_display(cell)
    assert has_display is False
    assert code == cell


def test_split_cell_syntax_error_unchanged():
    cell = "x = (1 +"
    code, has_display = _split_cell_for_display(cell)
    assert has_display is False
    assert code == cell


def test_extract_display_html():
    payload = base64.b64encode(b"<b>hi</b>").decode()
    stdout = f"line1\n{_DISP_SENTINEL} html {payload}\nline2"
    clean, disp = _extract_display(stdout)
    assert clean == "line1\nline2"
    assert disp == ("html", "<b>hi</b>")


def test_extract_display_none():
    clean, disp = _extract_display("just\noutput")
    assert clean == "just\noutput"
    assert disp is None


def test_extract_display_last_wins():
    p1 = base64.b64encode(b"first").decode()
    p2 = base64.b64encode(b"second").decode()
    stdout = f"{_DISP_SENTINEL} text {p1}\n{_DISP_SENTINEL} text {p2}"
    _, disp = _extract_display(stdout)
    assert disp == ("text", "second")


def test_render_display_html():
    with (
        patch("pydatalake.magics.display") as mock_display,
        patch("pydatalake.magics.HTML") as mock_html,
    ):
        _render_display(("html", "<b>x</b>"), MagicMock())
        mock_html.assert_called_once_with("<b>x</b>")
        mock_display.assert_called_once()


def test_render_display_text(capsys):
    _render_display(("text", "plain value"), MagicMock())
    assert "plain value" in capsys.readouterr().out


def test_render_display_none():
    with patch("pydatalake.magics.display") as mock_display:
        _render_display(None, MagicMock())
        mock_display.assert_not_called()


# ---------------------------------------------------------------------------
# RemoteSession.run_expr
# ---------------------------------------------------------------------------


def _make_run_expr_session():
    sdk = MagicMock()
    sdk.WorkspaceClient = MagicMock
    modules = {
        "databricks": MagicMock(),
        "databricks.sdk": sdk,
    }
    with patch.dict("sys.modules", modules):
        from pydatalake.remote_session import RemoteSession

        sess = RemoteSession(cluster_id="c-1")
    sess._execute = MagicMock(return_value="")
    sess.get = MagicMock(return_value="expr_value")
    return sess


def test_run_expr_returns_final_expression():
    sess = _make_run_expr_session()
    result = sess.run_expr("x = 1\nx + 1")
    assert result == "expr_value"
    executed = sess._execute.call_args[0][0]
    assert "_pdl_expr = x + 1" in executed
    sess.get.assert_called_once_with("_pdl_expr", timeout=600)


def test_run_expr_no_expression_returns_none():
    sess = _make_run_expr_session()
    result = sess.run_expr("x = 1\ny = 2")
    assert result is None
    sess.get.assert_not_called()
    sess._execute.assert_called_once()


def test_magics_class_is_registered(ip, magics):
    instance, _ = magics
    assert isinstance(instance, PydatalakeMagics)


def test_top_level_load_ext_delegates(ip):
    """``%load_ext pydatalake`` routes to the magics extension loader."""
    import pydatalake

    with patch("pydatalake.magics.load_ipython_extension") as mock_load:
        pydatalake.load_ipython_extension(ip)
    mock_load.assert_called_once_with(ip)


# ---------------------------------------------------------------------------
# %%pdl_remote_sql
# ---------------------------------------------------------------------------


def _run_code(session) -> str:
    """Return the code passed to the first session.run call."""
    return session.run.call_args_list[0].args[0]


def _stub_get(session, *, preview="preview", pulled="pulled"):
    """Make session.get return sane values keyed by the var name the magic pulls."""

    def _fake_get(name, **_):
        return {"_pdl_preview": preview, "_pdl_pulled": pulled}[name]

    session.get.side_effect = _fake_get


def test_remote_sql_requires_session(ip, magics):
    instance, _ = magics
    instance._session = None
    with pytest.raises(UsageError, match="pdl_connect"):
        ip.run_cell_magic("pdl_remote_sql", "", "SELECT 1")


def test_remote_sql_ships_query_via_set(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    _stub_get(session)
    ip.run_cell_magic("pdl_remote_sql", "", "SELECT 1")
    session.set.assert_called_once_with("_pdl_query", "SELECT 1")


def test_remote_sql_default_remote_var(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    _stub_get(session)
    ip.run_cell_magic("pdl_remote_sql", "", "SELECT 1")
    assert "_pdl_sql_result = spark.sql(_pdl_query)" in _run_code(session)


def test_remote_sql_named_remote_var(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    _stub_get(session)
    ip.run_cell_magic("pdl_remote_sql", "big", "SELECT 1")
    assert "big = spark.sql(_pdl_query)" in _run_code(session)


def test_remote_sql_invalid_var_raises(ip, magics):
    session = _connect(ip, magics)
    with pytest.raises(UsageError, match="identifier"):
        ip.run_cell_magic("pdl_remote_sql", "1bad", "SELECT 1")
    session.set.assert_not_called()
    session.run.assert_not_called()


def test_remote_sql_preview_default_and_flag(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    _stub_get(session)
    ip.run_cell_magic("pdl_remote_sql", "", "SELECT 1")
    code = _run_code(session)
    assert ".limit(10).toPandas()" in code

    session.run.reset_mock()
    ip.run_cell_magic("pdl_remote_sql", "--preview 5", "SELECT 1")
    assert ".limit(5).toPandas()" in _run_code(session)


def test_remote_sql_validate_read_only_called(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    _stub_get(session)
    with patch("pydatalake.magics.validate_read_only") as mock_validate:
        ip.run_cell_magic("pdl_remote_sql", "", "SELECT 1")
    mock_validate.assert_called_once_with("SELECT 1")


def test_remote_sql_mutation_raises_usageerror(ip, magics):
    session = _connect(ip, magics)
    with pytest.raises(UsageError, match="DROP"):
        ip.run_cell_magic("pdl_remote_sql", "", "DROP TABLE t")
    session.set.assert_not_called()
    session.run.assert_not_called()


def test_remote_sql_sensitive_udf_raises_usageerror(ip, magics, monkeypatch):
    monkeypatch.setenv("PYDATALAKE_SENSITIVE_UDFS", "decrypt_ssn")
    monkeypatch.delenv("PYDATALAKE_ALLOW_PII", raising=False)
    session = _connect(ip, magics)
    with pytest.raises(UsageError, match="decrypt_ssn"):
        ip.run_cell_magic("pdl_remote_sql", "", "SELECT decrypt_ssn(x) FROM t")
    session.set.assert_not_called()
    session.run.assert_not_called()


def test_remote_sql_runs_site_query_validators(ip, magics, monkeypatch):
    from pydatalake import _site
    from pydatalake.exceptions import QueryRefusedError

    def refuse(query, dialect, fetcher):
        assert (dialect, fetcher) == ("spark", None)
        raise QueryRefusedError(f"refused: {query}")

    monkeypatch.setattr(_site, "query_validators", [refuse])
    session = _connect(ip, magics)
    with pytest.raises(UsageError, match="^refused: SELECT 1$"):
        ip.run_cell_magic("pdl_remote_sql", "", "SELECT 1")
    session.set.assert_not_called()
    session.run.assert_not_called()


def test_remote_sql_output_pull_topandas(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    full = MagicMock(name="full_frame")
    _stub_get(session, pulled=full)
    ip.run_cell_magic("pdl_remote_sql", "big -o df", "SELECT 1")
    # The full frame is materialized once into _pdl_pulled on the cluster.
    assert "_pdl_pulled = big.toPandas()" in _run_code(session)
    # Only the full frame is pulled back; the preview is sliced from it locally
    # (no second download of _pdl_preview).
    got = [c.args[0] for c in session.get.call_args_list]
    assert got == ["_pdl_pulled"]
    assert ip.user_ns["df"] is full
    full.head.assert_called_once_with(10)  # local preview slice


def test_remote_sql_no_output_does_not_pull_full(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    _stub_get(session)
    ip.run_cell_magic("pdl_remote_sql", "", "SELECT 1")
    # Without -o, the full frame is never pulled (only preview + col count).
    got = [c.args[0] for c in session.get.call_args_list]
    assert "_pdl_pulled" not in got
    assert "_pdl_preview" in got


def test_remote_sql_error_reformatted(ip, magics):
    session = _connect(ip, magics)
    session.run.side_effect = RemoteExecutionError("boom")
    with pytest.raises(UsageError, match="Remote Traceback"):
        ip.run_cell_magic("pdl_remote_sql", "", "SELECT 1")


def test_remote_sql_timeout_forwarded(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    _stub_get(session)
    ip.run_cell_magic("pdl_remote_sql", "-t 1800", "SELECT 1")
    assert session.run.call_args_list[0].kwargs["timeout"] == 1800


def test_remote_sql_default_timeout_not_forwarded(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    _stub_get(session)
    ip.run_cell_magic("pdl_remote_sql", "", "SELECT 1")
    assert "timeout" not in session.run.call_args_list[0].kwargs


def test_remote_sql_renders_preview(ip, magics):
    session = _connect(ip, magics)
    session.run.return_value = ""
    _stub_get(session, preview="the_preview_frame")
    with patch("pydatalake.magics.show") as mock_show:
        ip.run_cell_magic("pdl_remote_sql", "--preview 7", "SELECT 1")
    # The pulled preview is rendered locally via show(), at the requested rows.
    mock_show.assert_called_once_with("the_preview_frame", num_rows=7)


def test_remote_sql_empty_raises(ip, magics):
    session = _connect(ip, magics)
    with pytest.raises(UsageError, match="No SQL"):
        ip.run_cell_magic("pdl_remote_sql", "", "   ")
    session.set.assert_not_called()


def test_build_remote_sql_code():
    no_pull = _build_remote_sql_code("big", 5, pull=False)
    assert no_pull == ("big = spark.sql(_pdl_query)\n_pdl_preview = big.limit(5).toPandas()\n")

    # With pull, only the full frame is materialized; the magic slices the
    # preview from it locally (no _pdl_preview bind on the cluster).
    pull = _build_remote_sql_code("big", 5, pull=True)
    assert pull == "big = spark.sql(_pdl_query)\n_pdl_pulled = big.toPandas()\n"


def test_validate_remote_var():
    _validate_remote_var("ok_name")  # no raise
    with pytest.raises(UsageError, match="identifier"):
        _validate_remote_var("1bad")


# ---------------------------------------------------------------------------
# %%pdl_sql / %pdl_sql
# ---------------------------------------------------------------------------


@pytest.fixture
def sql_magics(ip):
    """Register magics with DataFetcher/show patched.

    Yields ``(instance, mock_cls, fetcher, mock_show)``. ``fetcher.sql`` returns
    an eager narwhals DataFrame by default; the magic converts it to pandas before
    binding/rendering. Override per test for errors.
    """
    import pyarrow as pa

    df = nw.from_native(pa.table({"a": [1, 2]}), eager_only=True)
    with (
        patch("pydatalake.magics.DataFetcher") as mock_cls,
        patch("pydatalake.magics.show") as mock_show,
    ):
        load_ipython_extension(ip)
        instance = ip.magics_manager.registry["PydatalakeMagics"]
        fetcher = mock_cls.return_value
        fetcher.sql.return_value = df
        fetcher.last_backend_name = "athena"
        fetcher.last_cache_hit = False
        instance._fetchers.clear()
        yield instance, mock_cls, fetcher, mock_show


def test_sql_cell_calls_fetcher_sql(ip, sql_magics):
    _, _, fetcher, mock_show = sql_magics
    ip.run_cell_magic("pdl_sql", "", "SELECT 1")
    fetcher.sql.assert_called_once_with("SELECT 1")
    mock_show.assert_called_once()


def test_sql_line_form_no_assignment(ip, sql_magics):
    _, _, fetcher, mock_show = sql_magics
    ip.user_ns.pop("SELECT", None)
    ip.run_line_magic("pdl_sql", "SELECT 1")
    fetcher.sql.assert_called_once_with("SELECT 1")
    mock_show.assert_called_once()


def test_sql_output_assignment(ip, sql_magics):
    ip.run_cell_magic("pdl_sql", "df", "SELECT 1")
    result = ip.user_ns["df"]
    assert isinstance(result, pd.DataFrame)
    assert result["a"].tolist() == [1, 2]


def test_sql_no_show_suppresses_render(ip, sql_magics):
    _, _, _, mock_show = sql_magics
    ip.run_cell_magic("pdl_sql", "--no-show v", "SELECT 1")
    mock_show.assert_not_called()
    assert isinstance(ip.user_ns["v"], pd.DataFrame)


def test_sql_backend_flag(ip, sql_magics):
    _, mock_cls, _, _ = sql_magics
    ip.run_cell_magic("pdl_sql", "--backend athena", "SELECT 1")
    mock_cls.assert_called_once_with(backend="athena")


def test_sql_dialect_flag(ip, sql_magics):
    _, mock_cls, _, _ = sql_magics
    ip.run_cell_magic("pdl_sql", "--dialect trino", "SELECT 1")
    mock_cls.assert_called_once_with(sql_dialect="trino")


def test_sql_limit_flag(ip, sql_magics):
    _, _, fetcher, _ = sql_magics
    ip.run_cell_magic("pdl_sql", "--limit 50", "SELECT 1")
    fetcher.sql.assert_called_once_with("SELECT 1", limit=50)


def test_sql_invalid_backend_rejected(ip, sql_magics):
    with pytest.raises(UsageError):
        ip.run_cell_magic("pdl_sql", "--backend bogus", "SELECT 1")


def test_sql_fetcher_cached_by_key(ip, sql_magics):
    _, mock_cls, _, _ = sql_magics
    ip.run_cell_magic("pdl_sql", "", "SELECT 1")
    ip.run_cell_magic("pdl_sql", "", "SELECT 2")
    assert mock_cls.call_count == 1
    ip.run_cell_magic("pdl_sql", "--backend athena", "SELECT 3")
    assert mock_cls.call_count == 2


def test_sql_auth_error_wrapped(ip, sql_magics):
    _, _, fetcher, _ = sql_magics
    fetcher.sql.side_effect = AuthenticationError("token expired")
    with pytest.raises(UsageError, match="Authentication"):
        ip.run_cell_magic("pdl_sql", "", "SELECT 1")


def test_sql_mutation_error_wrapped(ip, sql_magics):
    _, _, fetcher, _ = sql_magics
    fetcher.sql.side_effect = MutationNotAllowedError("INSERT")
    with pytest.raises(UsageError, match="DataModifier"):
        ip.run_cell_magic("pdl_sql", "", "INSERT INTO t VALUES (1)")


def test_sql_generic_error_wrapped(ip, sql_magics):
    _, _, fetcher, _ = sql_magics
    fetcher.sql.side_effect = RuntimeError("backend down")
    with pytest.raises(UsageError, match="Query failed"):
        ip.run_cell_magic("pdl_sql", "", "SELECT 1")


def test_sql_caption_printed(ip, sql_magics, capsys):
    _, _, fetcher, _ = sql_magics
    fetcher.last_backend_name = "athena"
    fetcher.last_cache_hit = True
    ip.run_cell_magic("pdl_sql", "", "SELECT 1")
    out = capsys.readouterr().out
    assert "athena" in out
    assert "cache hit" in out
    assert "2 rows" in out


def test_sql_sparkremote_backend_rejected(ip, sql_magics):
    # %%pdl_sql is local-only; remote Spark is served by %%pdl_remote_sql, so
    # sparkremote is not an accepted --backend choice (rejected by argparse).
    with pytest.raises(UsageError):
        ip.run_cell_magic("pdl_sql", "--backend sparkremote", "SELECT 1")


def test_sql_invalid_positional_rejected(ip, sql_magics):
    with pytest.raises(UsageError, match="not a valid variable name"):
        ip.run_cell_magic("pdl_sql", "9bad", "SELECT 1")


def test_sql_works_without_connect(ip, sql_magics):
    instance, _, fetcher, _ = sql_magics
    instance._session = None
    ip.run_cell_magic("pdl_sql", "", "SELECT 1")
    fetcher.sql.assert_called_once()


def test_render_display_png_downloads_and_renders(tmp_path):
    import os
    from unittest.mock import MagicMock, patch

    from pydatalake import magics as magics_mod

    local_png = tmp_path / "fig.png"
    local_png.write_bytes(b"\x89PNG\r\n\x1a\nlocal")

    session = MagicMock()
    session._download_driver_file.return_value = str(local_png)

    captured = {}

    def _fake_display(obj):
        captured["obj"] = obj

    fake_image = MagicMock(name="ImageClass")
    with (
        patch.object(magics_mod, "display", _fake_display),
        patch.object(magics_mod, "Image", fake_image),
    ):
        magics_mod._render_display(("png", "/tmp/pydatalake_disp_abc123.png"), session)

    session._download_driver_file.assert_called_once_with("/tmp/pydatalake_disp_abc123.png")
    fake_image.assert_called_once_with(data=b"\x89PNG\r\n\x1a\nlocal")
    assert captured["obj"] is fake_image.return_value
    assert not os.path.exists(str(local_png))
    # Driver-side temp file is cleaned up too, not just the local one.
    session._cleanup_driver_file.assert_called_once_with("/tmp/pydatalake_disp_abc123.png")


def test_render_display_png_download_failure_propagates():
    from unittest.mock import MagicMock

    from pydatalake import magics as magics_mod
    from pydatalake.exceptions import RemoteExecutionError

    session = MagicMock()
    session._download_driver_file.side_effect = RemoteExecutionError("cluster gone")

    with pytest.raises(RemoteExecutionError, match="cluster gone"):
        magics_mod._render_display(("png", "/tmp/pydatalake_disp_abc123.png"), session)

    # The driver-side file is still swept even when the download itself fails.
    session._cleanup_driver_file.assert_called_once_with("/tmp/pydatalake_disp_abc123.png")
