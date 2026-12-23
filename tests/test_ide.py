"""Tests for pydatalake._ide pure helpers."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from pydatalake import _constants
from pydatalake._ide import (
    ATHENA_AUTH_PROVIDER,
    ATHENA_DRIVER_REF,
    ATHENA_JDBC_DRIVER_CLASS,
    DBX_DRIVER_REF,
    DBX_JDBC_DRIVER_CLASS,
    NO_AUTH_PROVIDER,
    build_athena_datasource,
    build_databricks_sqlwarehouse_datasource,
    merge_datasource,
    stable_uuid,
)


def test_stable_uuid_is_deterministic() -> None:
    u1 = stable_uuid("athena", "us-west-2", "default", "primary")
    u2 = stable_uuid("athena", "us-west-2", "default", "primary")
    assert u1 == u2


def test_stable_uuid_differs_across_inputs() -> None:
    base = stable_uuid("athena", "us-west-2", "default", "primary")
    assert stable_uuid("athena", "us-west-2", "default", "other_wg") != base
    assert stable_uuid("athena", "us-east-1", "default", "primary") != base
    assert stable_uuid("athena", "us-west-2", "eng", "primary") != base


def test_stable_uuid_shape() -> None:
    u = stable_uuid("athena", "us-west-2", "default", "primary")
    parts = u.split("-")
    assert len(parts) == 5
    assert [len(p) for p in parts] == [8, 4, 4, 4, 12]


def _property_map(parent: ET.Element, container: str) -> dict[str, str]:
    wrapper = parent.find(container)
    assert wrapper is not None
    return {p.get("name", ""): p.get("value", "") for p in wrapper.findall("property")}


def test_build_athena_datasource_structure() -> None:
    ds = build_athena_datasource(
        region="us-west-2",
        aws_profile="corp",
        workgroup="primary",
        name="Athena (pydatalake)",
    )
    assert ds.tag == "data-source"
    assert ds.get("source") == "LOCAL"
    assert ds.get("name") == "Athena (pydatalake)"
    assert ds.get("uuid") == stable_uuid("athena", "us-west-2", "corp", "primary")

    assert ds.findtext("driver-ref") == ATHENA_DRIVER_REF
    assert ds.findtext("jdbc-driver") == ATHENA_JDBC_DRIVER_CLASS
    assert ds.findtext("jdbc-url") == "jdbc:awsathena://AwsRegion=us-west-2"
    assert ds.findtext("auth-provider") == ATHENA_AUTH_PROVIDER
    assert ds.findtext("synchronize") == "true"
    assert ds.findtext("working-dir") == "$ProjectFileDir$"

    jdbc_extra = _property_map(ds, "jdbc-additional-properties")
    assert jdbc_extra == {"Profile": "corp"}

    driver_props = _property_map(ds, "driver-properties")
    assert driver_props == {"WorkGroup": "primary"}


def test_build_athena_datasource_default_profile_uses_the_credential_chain() -> None:
    ds = build_athena_datasource(
        region="us-west-2", aws_profile="default", workgroup="primary", name="Athena"
    )
    assert ds.find("jdbc-additional-properties") is None
    assert ds.findtext("auth-provider") == NO_AUTH_PROVIDER
    assert _property_map(ds, "driver-properties") == {
        "WorkGroup": "primary",
        "CredentialsProvider": "DefaultChain",
    }
    # Unchanged, so entries written by earlier versions are updated in place.
    assert ds.get("uuid") == stable_uuid("athena", "us-west-2", "default", "primary")


def test_build_athena_datasource_default_profile_by_name(monkeypatch) -> None:
    monkeypatch.setattr(_constants, "DEFAULT_PROFILE_USES_CREDENTIAL_CHAIN", False)
    ds = build_athena_datasource(
        region="us-west-2", aws_profile="default", workgroup="primary", name="Athena"
    )
    assert _property_map(ds, "jdbc-additional-properties") == {"Profile": "default"}
    assert ds.findtext("auth-provider") == ATHENA_AUTH_PROVIDER


def test_build_athena_datasource_preserves_case() -> None:
    ds = build_athena_datasource(
        region="us-west-2",
        aws_profile="default",
        workgroup="primary",
        name="Athena",
    )
    assert _property_map(ds, "driver-properties")["WorkGroup"] == "primary"
    assert "workgroup" not in _property_map(ds, "driver-properties")


def test_build_athena_datasource_sets_default_catalog() -> None:
    ds = build_athena_datasource(
        region="us-west-2",
        aws_profile="corp",
        workgroup="primary",
        name="Athena",
        data_source="AwsDataCatalog",
    )
    driver_props = _property_map(ds, "driver-properties")
    assert driver_props == {"WorkGroup": "primary", "Catalog": "AwsDataCatalog"}


def test_build_athena_datasource_uuid_is_stable_without_catalog() -> None:
    without_catalog = build_athena_datasource(
        region="us-west-2", aws_profile="default", workgroup="primary", name="Athena"
    )
    with_catalog = build_athena_datasource(
        region="us-west-2",
        aws_profile="default",
        workgroup="primary",
        name="Athena",
        data_source="AwsDataCatalog",
    )
    assert without_catalog.get("uuid") == with_catalog.get("uuid")


def test_build_databricks_datasource_structure() -> None:
    ds = build_databricks_sqlwarehouse_datasource(
        server_hostname="dbc.example.cloud.databricks.com",
        http_path="/sql/1.0/warehouses/abc123",
        access_token="token-123",
        name="Databricks SQL (pydatalake)",
    )
    assert ds.tag == "data-source"
    assert ds.get("source") == "LOCAL"
    assert ds.get("name") == "Databricks SQL (pydatalake)"
    assert ds.get("uuid") == stable_uuid(
        "sqlwarehouse",
        "dbc.example.cloud.databricks.com",
        "/sql/1.0/warehouses/abc123",
    )
    assert ds.findtext("driver-ref") == DBX_DRIVER_REF
    assert ds.findtext("jdbc-driver") == DBX_JDBC_DRIVER_CLASS
    assert ds.findtext("synchronize") == "true"
    assert ds.findtext("configured-by-url") == "true"
    assert ds.findtext("user-name") == "token"
    assert ds.findtext("working-dir") == "$ProjectFileDir$"
    jdbc_url = ds.findtext("jdbc-url")
    assert jdbc_url is not None
    assert "jdbc:databricks://dbc.example.cloud.databricks.com:443/default" in jdbc_url
    assert "AuthMech=3" in jdbc_url
    assert "httpPath=/sql/1.0/warehouses/abc123" in jdbc_url
    assert "UID=token" in jdbc_url
    assert "PWD=token-123" in jdbc_url
    assert ds.find("driver-properties") is None


def test_build_databricks_datasource_catalog_schema() -> None:
    ds = build_databricks_sqlwarehouse_datasource(
        server_hostname="dbc.example.cloud.databricks.com",
        http_path="/sql/1.0/warehouses/abc123",
        access_token="token-123",
        name="Databricks SQL",
        sql_catalog="main",
        sql_schema="analytics",
    )
    jdbc_url = ds.findtext("jdbc-url")
    assert jdbc_url is not None
    assert "ConnCatalog=main" in jdbc_url
    assert "ConnSchema=analytics" in jdbc_url
    assert ds.find("driver-properties") is None


def test_build_databricks_datasource_uuid_ignores_token() -> None:
    first = build_databricks_sqlwarehouse_datasource(
        server_hostname="dbc.example.cloud.databricks.com",
        http_path="/sql/1.0/warehouses/abc123",
        access_token="token-1",
        name="Databricks SQL",
    )
    second = build_databricks_sqlwarehouse_datasource(
        server_hostname="dbc.example.cloud.databricks.com",
        http_path="/sql/1.0/warehouses/abc123",
        access_token="token-2",
        name="Databricks SQL",
    )
    assert first.get("uuid") == second.get("uuid")


def test_merge_datasource_creates_new_file(tmp_path: Path) -> None:
    target = tmp_path / ".idea" / "dataSources.xml"
    ds = build_athena_datasource(
        region="us-west-2", aws_profile="default", workgroup="primary", name="Athena"
    )
    merge_datasource(target, ds)

    assert target.is_file()
    tree = ET.parse(target)
    root = tree.getroot()
    assert root.tag == "project"
    component = root.find("./component[@name='DataSourceManagerImpl']")
    assert component is not None
    sources = component.findall("data-source")
    assert len(sources) == 1
    assert sources[0].get("name") == "Athena"


def test_merge_datasource_is_idempotent(tmp_path: Path) -> None:
    target = tmp_path / ".idea" / "dataSources.xml"
    ds = build_athena_datasource(
        region="us-west-2", aws_profile="default", workgroup="primary", name="Athena"
    )
    merge_datasource(target, ds)
    first = target.read_bytes()

    merge_datasource(target, ds)
    second = target.read_bytes()

    assert first == second
    sources = ET.parse(target).getroot().findall(".//data-source")
    assert len(sources) == 1


def test_merge_datasource_updates_matching_uuid(tmp_path: Path) -> None:
    target = tmp_path / ".idea" / "dataSources.xml"
    merge_datasource(
        target,
        build_athena_datasource(
            region="us-west-2",
            aws_profile="default",
            workgroup="primary",
            name="Athena (pydatalake)",
        ),
    )
    merge_datasource(
        target,
        build_athena_datasource(
            region="us-west-2",
            aws_profile="default",
            workgroup="primary",
            name="Athena (renamed)",
        ),
    )

    sources = ET.parse(target).getroot().findall(".//data-source")
    assert len(sources) == 1
    assert sources[0].get("name") == "Athena (renamed)"


def test_merge_datasource_updates_matching_dbx_uuid(tmp_path: Path) -> None:
    target = tmp_path / ".idea" / "dataSources.xml"
    merge_datasource(
        target,
        build_databricks_sqlwarehouse_datasource(
            server_hostname="dbc.example.cloud.databricks.com",
            http_path="/sql/1.0/warehouses/abc123",
            access_token="token-1",
            name="Databricks SQL",
        ),
    )
    merge_datasource(
        target,
        build_databricks_sqlwarehouse_datasource(
            server_hostname="dbc.example.cloud.databricks.com",
            http_path="/sql/1.0/warehouses/abc123",
            access_token="token-2",
            name="Databricks SQL",
        ),
    )
    sources = ET.parse(target).getroot().findall(".//data-source")
    assert len(sources) == 1
    jdbc_url = sources[0].findtext("jdbc-url")
    assert jdbc_url is not None
    assert "PWD=token-2" in jdbc_url


def test_merge_datasource_appends_different_uuid(tmp_path: Path) -> None:
    target = tmp_path / ".idea" / "dataSources.xml"
    merge_datasource(
        target,
        build_athena_datasource(
            region="us-west-2",
            aws_profile="default",
            workgroup="primary",
            name="Athena A",
        ),
    )
    merge_datasource(
        target,
        build_athena_datasource(
            region="us-east-1",
            aws_profile="default",
            workgroup="primary",
            name="Athena B",
        ),
    )

    sources = ET.parse(target).getroot().findall(".//data-source")
    assert {s.get("name") for s in sources} == {"Athena A", "Athena B"}


def test_merge_datasource_preserves_unrelated_entries(tmp_path: Path) -> None:
    target = tmp_path / ".idea" / "dataSources.xml"
    seed = """<?xml version="1.0" encoding="UTF-8"?>
<project version="4">
  <component name="DataSourceManagerImpl" format="xml" multifile-model="true">
    <data-source source="LOCAL" name="Legacy Postgres" uuid="11111111-2222-3333-4444-555555555555">
      <driver-ref>postgresql</driver-ref>
      <jdbc-url>jdbc:postgresql://localhost/db</jdbc-url>
    </data-source>
  </component>
</project>
"""
    target.parent.mkdir(parents=True)
    target.write_text(seed)

    ds = build_athena_datasource(
        region="us-west-2",
        aws_profile="default",
        workgroup="primary",
        name="Athena",
    )
    merge_datasource(target, ds)

    sources = ET.parse(target).getroot().findall(".//data-source")
    names = {s.get("name") for s in sources}
    assert names == {"Legacy Postgres", "Athena"}


def test_merge_datasource_rejects_invalid_xml(tmp_path: Path) -> None:
    target = tmp_path / ".idea" / "dataSources.xml"
    target.parent.mkdir(parents=True)
    target.write_text("not valid xml <<<")

    ds = build_athena_datasource(
        region="us-west-2",
        aws_profile="default",
        workgroup="primary",
        name="Athena",
    )
    with pytest.raises(ET.ParseError):
        merge_datasource(target, ds)
