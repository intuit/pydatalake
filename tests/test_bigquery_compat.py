import sys


def test_bigquery_not_eagerly_imported():
    """Importing pydatalake must not pull in google-cloud-bigquery.

    This test must not leak ``sys.modules`` changes to later tests: it
    snapshots and restores every ``pydatalake.*`` / ``google*`` entry it
    touches. Without the restore, deleting the cached ``pydatalake.*`` modules
    forces later tests to re-import fresh module objects whose mocks no longer
    line up — which previously let Databricks-SDK-backed tests fall through to
    real network calls and hang on the per-test timeout.
    """
    saved = {
        name: mod
        for name, mod in sys.modules.items()
        if name == "pydatalake" or name.startswith(("pydatalake.", "google"))
    }
    try:
        for name in saved:
            del sys.modules[name]

        import pydatalake  # noqa: F401

        assert "google.cloud.bigquery" not in sys.modules
    finally:
        # Drop anything imported during the test, then restore the originals,
        # leaving sys.modules exactly as we found it.
        for name in [
            n for n in sys.modules if n == "pydatalake" or n.startswith(("pydatalake.", "google"))
        ]:
            del sys.modules[name]
        sys.modules.update(saved)


def test_default_datafetcher_constructs_without_bigquery(monkeypatch):
    """A default DataFetcher must construct even if bigquery client is absent."""
    monkeypatch.setattr("pydatalake.core._fetcher.is_databricks", lambda: False)
    # Ensure the google client is not importable in this test.
    monkeypatch.setitem(sys.modules, "google.cloud.bigquery", None)

    from pydatalake.core._fetcher import DataFetcher

    # sqlwarehouse default — never touches bigquery.
    fetcher = DataFetcher()
    assert fetcher._backend.name in ("sqlwarehouse", "spark")
