import sys
from unittest.mock import MagicMock

import narwhals as nw
import pyarrow as pa
import pytest


def _install_bq_mock(monkeypatch, arrow_table):
    """Install a fake google.cloud.bigquery module and return the mock client."""
    bq_module = MagicMock()
    client = MagicMock()
    job = MagicMock()
    job.result.return_value.to_arrow.return_value = arrow_table
    client.query.return_value = job
    bq_module.Client.return_value = client
    monkeypatch.setitem(sys.modules, "google", MagicMock())
    monkeypatch.setitem(sys.modules, "google.cloud", MagicMock())
    monkeypatch.setitem(sys.modules, "google.cloud.bigquery", bq_module)
    return bq_module, client


def test_execute_returns_narwhals_frame(monkeypatch):
    arrow = pa.table({"n": [3]})
    _install_bq_mock(monkeypatch, arrow)

    from pydatalake.backends.bigquery import BigQueryBackend

    backend = BigQueryBackend(project="proj")
    result = backend.execute("SELECT COUNT(*) AS n FROM my_dataset.t")

    assert isinstance(result, nw.DataFrame)
    assert result.to_native().column("n").to_pylist() == [3]


def test_two_part_table_gets_project_prepended(monkeypatch):
    arrow = pa.table({"n": [1]})
    _install_bq_mock(monkeypatch, arrow)
    from pydatalake.backends.bigquery import BigQueryBackend

    backend = BigQueryBackend(project="my-gcp-project")
    qualified = backend._qualify_project("SELECT * FROM my_dataset.t")
    assert "my-gcp-project" in qualified
    assert "my_dataset" in qualified


def test_three_part_table_passes_through(monkeypatch):
    arrow = pa.table({"n": [1]})
    _install_bq_mock(monkeypatch, arrow)
    from pydatalake.backends.bigquery import BigQueryBackend

    backend = BigQueryBackend(project="other-proj")
    q = "SELECT * FROM `myproj`.my_dataset.t"
    qualified = backend._qualify_project(q)
    # The original project survives; the default is NOT injected.
    assert "myproj" in qualified
    assert "other-proj" not in qualified


def test_cte_name_not_qualified(monkeypatch):
    _install_bq_mock(monkeypatch, pa.table({"n": [1]}))
    from pydatalake.backends.bigquery import BigQueryBackend

    backend = BigQueryBackend(project="p")
    q = "WITH cte AS (SELECT 1 AS x) SELECT * FROM cte"
    qualified = backend._qualify_project(q)
    assert "p.cte" not in qualified.replace("`", "")


def test_auth_error_raises_authentication_error(monkeypatch):
    bq_module, client = _install_bq_mock(monkeypatch, pa.table({"n": [1]}))
    client.query.side_effect = RuntimeError("Could not automatically determine credentials")
    from pydatalake.backends.bigquery import BigQueryBackend
    from pydatalake.exceptions import AuthenticationError

    backend = BigQueryBackend(project="p")
    with pytest.raises(AuthenticationError, match="pdl login -c bigquery"):
        backend.execute("SELECT * FROM ds.t")


def test_non_auth_error_propagates(monkeypatch):
    bq_module, client = _install_bq_mock(monkeypatch, pa.table({"n": [1]}))
    client.query.side_effect = ValueError("syntax error near FRO")
    from pydatalake.backends.bigquery import BigQueryBackend

    backend = BigQueryBackend(project="p")
    with pytest.raises(ValueError, match="syntax error"):
        backend.execute("SELECT * FROM ds.t")


def test_columns_from_client_schema(monkeypatch):
    bq_module, client = _install_bq_mock(monkeypatch, pa.table({"n": [1]}))
    field_a = MagicMock()
    field_a.name = "id"
    field_a.field_type = "INTEGER"
    field_b = MagicMock()
    field_b.name = "ts"
    field_b.field_type = "TIMESTAMP"
    table_obj = MagicMock()
    table_obj.schema = [field_a, field_b]
    table_obj.time_partitioning = None
    table_obj.range_partitioning = None
    client.get_table.return_value = table_obj

    from pydatalake.backends.bigquery import BigQueryBackend

    backend = BigQueryBackend(project="my-gcp-project")
    cols = backend.columns("my_dataset.t")
    assert cols == [("id", "INTEGER"), ("ts", "TIMESTAMP")]


def test_partition_columns_time_partitioning(monkeypatch):
    bq_module, client = _install_bq_mock(monkeypatch, pa.table({"n": [1]}))
    tp = MagicMock()
    tp.field = "event_date"
    table_obj = MagicMock()
    table_obj.time_partitioning = tp
    table_obj.range_partitioning = None
    client.get_table.return_value = table_obj

    from pydatalake.backends.bigquery import BigQueryBackend

    backend = BigQueryBackend(project="my-gcp-project")
    assert backend.partition_columns("my_dataset.t") == ["event_date"]


def test_list_databases_returns_sorted_dataset_ids(monkeypatch):
    bq_module, client = _install_bq_mock(monkeypatch, pa.table({"n": [1]}))
    ds_b = MagicMock()
    ds_b.dataset_id = "my_dataset"
    ds_a = MagicMock()
    ds_a.dataset_id = "analytics"
    client.list_datasets.return_value = [ds_b, ds_a]

    from pydatalake.backends.bigquery import BigQueryBackend

    backend = BigQueryBackend(project="my-gcp-project")
    assert backend.list_databases() == ["analytics", "my_dataset"]
    client.list_datasets.assert_called_once_with(project="my-gcp-project")


def test_list_tables_returns_sorted_table_ids(monkeypatch):
    bq_module, client = _install_bq_mock(monkeypatch, pa.table({"n": [1]}))
    t_b = MagicMock()
    t_b.table_id = "events"
    t_a = MagicMock()
    t_a.table_id = "daily_mau"
    client.list_tables.return_value = [t_b, t_a]

    from pydatalake.backends.bigquery import BigQueryBackend

    backend = BigQueryBackend(project="my-gcp-project")
    assert backend.list_tables("my_dataset") == [
        "daily_mau",
        "events",
    ]
    client.list_tables.assert_called_once_with("my-gcp-project.my_dataset")


def test_list_databases_auth_error_raises_authentication_error(monkeypatch):
    bq_module, client = _install_bq_mock(monkeypatch, pa.table({"n": [1]}))
    client.list_datasets.side_effect = RuntimeError("403 permission denied")
    from pydatalake.backends.bigquery import BigQueryBackend
    from pydatalake.exceptions import AuthenticationError

    backend = BigQueryBackend(project="p")
    with pytest.raises(AuthenticationError, match="pdl login -c bigquery"):
        backend.list_databases()


def test_list_tables_non_auth_error_propagates(monkeypatch):
    bq_module, client = _install_bq_mock(monkeypatch, pa.table({"n": [1]}))
    original = ValueError("dataset not found")
    client.list_tables.side_effect = original
    from pydatalake.backends.bigquery import BigQueryBackend

    backend = BigQueryBackend(project="p")
    with pytest.raises(ValueError, match="dataset not found") as exc_info:
        backend.list_tables("nope")
    # Non-auth errors re-raise the original exception unchanged — no self-referential
    # __cause__ chain (regression guard for `raise exc from exc`).
    assert exc_info.value is original
    assert exc_info.value.__cause__ is not exc_info.value


def test_execute_non_auth_error_has_no_self_cause(monkeypatch):
    bq_module, client = _install_bq_mock(monkeypatch, pa.table({"n": [1]}))
    original = ValueError("syntax error near FRO")
    client.query.side_effect = original
    from pydatalake.backends.bigquery import BigQueryBackend

    backend = BigQueryBackend(project="p")
    with pytest.raises(ValueError) as exc_info:
        backend.execute("SELECT * FROM ds.t")
    assert exc_info.value is original
    assert exc_info.value.__cause__ is not exc_info.value


def test_authenticate_without_timeout_keeps_client_defaults(monkeypatch):
    _bq_module, client = _install_bq_mock(monkeypatch, pa.table({"n": [1]}))

    from pydatalake.backends.bigquery import BigQueryBackend

    BigQueryBackend(project="my-gcp-project").authenticate()
    client.query.assert_called_once_with("SELECT 1")
    client.query.return_value.result.assert_called_once_with()


def test_authenticate_with_timeout_bounds_requests_and_retries(monkeypatch):
    bq_module, client = _install_bq_mock(monkeypatch, pa.table({"n": [1]}))

    from pydatalake.backends.bigquery import BigQueryBackend

    BigQueryBackend(project="my-gcp-project").authenticate(timeout=5)
    bounds = client.query.call_args.kwargs
    assert bounds["timeout"] == 5
    bq_module.retry.DEFAULT_RETRY.with_deadline.assert_called_once_with(5)
    bq_module.retry.DEFAULT_JOB_RETRY.with_deadline.assert_called_once_with(5)
    client.query.return_value.result.assert_called_once_with(**bounds)
