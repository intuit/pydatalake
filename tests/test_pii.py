"""Tests for sensitive-UDF (PII) query guarding."""

from unittest.mock import patch

import pytest

from pydatalake._internal import query_tag
from pydatalake._internal.query_tag import Caller
from pydatalake.exceptions import SensitiveDataAccessError
from pydatalake.sql import _pii
from pydatalake.sql._pii import SENSITIVE_UDFS_ENV, find_sensitive_udfs

# Tests clear os.environ to drop the PYDATALAKE_ALLOW_PII bypass; the UDF
# registration must survive that, so splice this in rather than starting empty.
_UDF_ENV = {"PYDATALAKE_SENSITIVE_UDFS": "decrypt_ssn"}


@pytest.fixture(autouse=True)
def _register_sensitive_udf(monkeypatch):
    """Register a sensitive UDF for these tests.

    No UDFs are guarded by default (the set is deployment-specific), so the
    guard is inert until one is configured.
    """
    monkeypatch.setenv(SENSITIVE_UDFS_ENV, "decrypt_ssn")


class TestSensitiveDataAccessError:
    """Test the custom exception."""

    def test_message_contains_udf_name(self):
        err = SensitiveDataAccessError({"decrypt_ssn"})
        assert "decrypt_ssn" in str(err)

    def test_message_says_wrapping_is_not_a_workaround(self):
        """Wrapped calls are refused too, so the message must not imply that
        hashing in client SQL is an escape hatch."""
        err = SensitiveDataAccessError({"decrypt_ssn"})
        assert "not a workaround" in str(err)

    def test_message_offers_a_workable_alternative(self):
        err = SensitiveDataAccessError({"decrypt_ssn"})
        assert "pre-hashed" in str(err)

    def test_message_does_not_leak_env_var_name(self):
        """The message must not hand an agent the bypass recipe."""
        err = SensitiveDataAccessError({"decrypt_ssn"})
        assert "PYDATALAKE_ALLOW_PII" not in str(err)

    def test_multiple_udfs_are_sorted(self):
        err = SensitiveDataAccessError({"zzz_udf", "aaa_udf"})
        assert "aaa_udf, zzz_udf" in str(err)

    def test_is_exception(self):
        assert issubclass(SensitiveDataAccessError, Exception)


class TestFindSensitiveUdfs:
    """Test AST-based detection of sensitive UDF calls."""

    @pytest.mark.parametrize(
        "query",
        [
            "SELECT decrypt_ssn(ssn) FROM t",
            "SELECT sc.decrypt_ssn(ssn) FROM t",
            "SELECT DECRYPT_SSN(ssn) FROM t",
            "WITH c AS (SELECT decrypt_ssn(ssn) s FROM t) SELECT * FROM c",
            "SELECT * FROM (SELECT decrypt_ssn(ssn) s FROM t) x",
            "SELECT a FROM t WHERE decrypt_ssn(ssn) = '1'",
        ],
    )
    def test_detects_sensitive_udf(self, query):
        assert find_sensitive_udfs(query) == {"decrypt_ssn"}

    @pytest.mark.parametrize(
        "query",
        [
            "SELECT decrypt_ssn FROM t",
            "SELECT 'decrypt_ssn' AS lit FROM t",
            "SELECT a FROM t -- decrypt_ssn here",
            "SELECT other_udf(ssn) FROM t",
            "SELECT * FROM my_table",
        ],
    )
    def test_ignores_non_calls(self, query):
        assert find_sensitive_udfs(query) == set()

    def test_wrapped_call_is_still_detected(self):
        """Wrapping the UDF does not evade detection.

        The error message tells users this explicitly, so pin the behaviour:
        if this ever stops being true, the message becomes a lie.
        """
        assert find_sensitive_udfs("SELECT sha2(decrypt_ssn(ssn), 256) FROM t") == {"decrypt_ssn"}
        assert find_sensitive_udfs("SELECT substr(decrypt_ssn(ssn), 1, 4) FROM t") == {
            "decrypt_ssn"
        }

    def test_unparseable_sql_falls_back_to_substring_scan(self):
        """Fail closed on parse failure, matching validate_read_only."""
        assert find_sensitive_udfs("SELECT decrypt_ssn(ssn FROM t WHERE") == {"decrypt_ssn"}

    def test_unparseable_sql_without_udf_is_clean(self):
        assert find_sensitive_udfs("SELECT a FROM t WHERE") == set()

    def test_unparseable_sql_ignores_commented_mention(self):
        assert find_sensitive_udfs("-- decrypt_ssn\nSELECT a FROM t WHERE") == set()


class TestIsTrustedCaller:
    """Test the trust gate."""

    def test_manual_caller_is_trusted(self):
        with patch.object(_pii, "detect_caller", return_value=Caller.HUMAN):
            with patch.dict("os.environ", _UDF_ENV, clear=True):
                assert _pii.is_trusted_caller() is True

    @pytest.mark.parametrize("caller", ["claude-code", "cursor"])
    def test_agent_caller_is_not_trusted(self, caller):
        with patch.object(_pii, "detect_caller", return_value=caller):
            with patch.dict("os.environ", _UDF_ENV, clear=True):
                assert _pii.is_trusted_caller() is False

    def test_override_trusts_agent_caller(self):
        with patch.object(_pii, "detect_caller", return_value=Caller.CLAUDE):
            with patch.dict("os.environ", {**_UDF_ENV, "PYDATALAKE_ALLOW_PII": "1"}, clear=True):
                assert _pii.is_trusted_caller() is True

    def test_override_only_honoured_when_exactly_one(self):
        with patch.object(_pii, "detect_caller", return_value=Caller.CLAUDE):
            with patch.dict("os.environ", {**_UDF_ENV, "PYDATALAKE_ALLOW_PII": "yes"}, clear=True):
                assert _pii.is_trusted_caller() is False


class TestAssertPiiAllowed:
    """Test the single entry point."""

    def test_raises_for_untrusted_caller(self):
        with patch.object(_pii, "detect_caller", return_value=Caller.CLAUDE):
            with patch.dict("os.environ", _UDF_ENV, clear=True):
                with pytest.raises(SensitiveDataAccessError, match="decrypt_ssn"):
                    _pii.assert_pii_allowed("SELECT decrypt_ssn(ssn) FROM t")

    def test_allows_trusted_caller(self):
        with patch.object(_pii, "detect_caller", return_value=Caller.HUMAN):
            with patch.dict("os.environ", _UDF_ENV, clear=True):
                assert _pii.assert_pii_allowed("SELECT decrypt_ssn(ssn) FROM t") is None

    def test_allows_clean_query_for_untrusted_caller(self):
        with patch.object(_pii, "detect_caller", return_value=Caller.CLAUDE):
            with patch.dict("os.environ", _UDF_ENV, clear=True):
                assert _pii.assert_pii_allowed("SELECT a FROM t") is None

    def test_does_not_detect_when_caller_is_trusted(self):
        """Trusted callers skip parsing entirely — no wasted work."""
        with patch.object(_pii, "detect_caller", return_value=Caller.HUMAN):
            with patch.dict("os.environ", _UDF_ENV, clear=True):
                with patch.object(_pii, "find_sensitive_udfs") as mock_find:
                    _pii.assert_pii_allowed("SELECT decrypt_ssn(ssn) FROM t")
                    mock_find.assert_not_called()


class TestRealEnvironmentDetection:
    """End-to-end trust checks against the REAL environment variable names.

    Every other trust test mocks ``detect_caller``. That is why a bug where
    the detector looked for a non-existent ``CLAUDE_CODE`` variable survived
    into the branch: the mocks agreed with the code, and neither matched the
    world. These tests use no mock of the detector — if the variable names
    change, they fail.
    """

    @pytest.mark.parametrize("var", ["CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"])
    def test_claude_code_session_is_refused(self, var):
        with patch.dict("os.environ", {**_UDF_ENV, var: "1"}, clear=True):
            with pytest.raises(SensitiveDataAccessError):
                _pii.assert_pii_allowed("SELECT decrypt_ssn(ssn) FROM t")

    @pytest.mark.parametrize("var", ["CURSOR_AGENT", "CURSOR_SANDBOX"])
    def test_cursor_session_is_refused(self, var):
        with patch.dict("os.environ", {**_UDF_ENV, var: "1"}, clear=True):
            with pytest.raises(SensitiveDataAccessError):
                _pii.assert_pii_allowed("SELECT decrypt_ssn(ssn) FROM t")

    def test_interactive_human_is_allowed(self):
        """A real TTY session with no agent signature is the only trusted case."""
        with patch.dict("os.environ", _UDF_ENV, clear=True):
            with patch.object(query_tag, "is_interactive", return_value=True):
                assert _pii.assert_pii_allowed("SELECT decrypt_ssn(ssn) FROM t") is None

    def test_non_interactive_is_refused(self):
        """Notebook kernels, cron jobs and pipes are UNKNOWN, so they refuse.

        Deliberate: a caller we cannot identify is more likely an agent we have
        no signature for than a human. Entitled humans use the override.
        """
        with patch.dict("os.environ", _UDF_ENV, clear=True):
            with patch.object(query_tag, "is_interactive", return_value=False):
                with pytest.raises(SensitiveDataAccessError):
                    _pii.assert_pii_allowed("SELECT decrypt_ssn(ssn) FROM t")

    def test_override_still_works_in_agent_session(self):
        env = {"CLAUDECODE": "1", "PYDATALAKE_ALLOW_PII": "1"}
        with patch.dict("os.environ", env, clear=True):
            assert _pii.assert_pii_allowed("SELECT decrypt_ssn(ssn) FROM t") is None


def test_parse_is_skipped_when_no_sensitive_udf_is_named(monkeypatch):
    monkeypatch.setenv(SENSITIVE_UDFS_ENV, "decrypt_ssn")
    with patch.object(_pii.sqlglot, "parse_one") as parse:
        assert find_sensitive_udfs("SELECT a FROM t") == set()
    parse.assert_not_called()
