from __future__ import annotations

from pathlib import Path

import pytest

from core.document_text_extractor import extract_document
from mcp.spreadsheet_query import query_spreadsheet_chunks
from storage.document_store import DocumentStore
from storage.document_paths import document_original_path
from storage.workbook_artifact import build_workbook_artifact, load_workbook_chunks


def test_workbook_artifact_is_tenant_partitioned_queryable_and_cascade_deleted(tmp_path, monkeypatch):
    from openpyxl import Workbook
    from openpyxl.workbook.defined_name import DefinedName

    monkeypatch.setenv("XLSX_INGEST_ENABLED", "1")
    database = tmp_path / "docflow.sqlite3"
    monkeypatch.setenv("DOCFLOW_WORKBOOK_DB_PATH", str(database))
    source = tmp_path / "sales.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Sales"
    sheet.append(["Region", "Amount"])
    sheet.append(["East", 120])
    sheet.append(["West", 80])
    workbook.defined_names.add(DefinedName("SalesAmount", attr_text="'Sales'!$B$2:$B$3"))
    workbook.save(source)

    parsed = extract_document(source, "xlsx")
    artifact = build_workbook_artifact(
        parsed_document=parsed,
        source_path=source,
        doc_id="doc-1",
        tenant_id="tenant-a",
        user_id="alice",
    )
    artifact_key = artifact["path"]
    assert len(artifact_key) == 64
    assert "tenant-a" not in artifact_key
    chunks, state = load_workbook_chunks(artifact_key)
    result = query_spreadsheet_chunks("Sales Amount sum", chunks, operation="aggregate")
    assert state["manifest"]["schema_version"] == "workbook-manifest-v1"
    assert result["answerability"] == "sufficient"
    assert result["aggregates"]["Amount"]["value"] == 200.0

    store = DocumentStore(str(database))
    store.create_document(
        doc_id="doc-1",
        title="sales",
        original_filename=source.name,
        file_type="xlsx",
        file_path=str(source),
        user_id="alice",
        tenant_id="tenant-a",
    )
    store.upsert_document_artifact(
        doc_id="doc-1",
        artifact_type="workbook_mysql",
        tenant_id="tenant-a",
        owner_user_id="alice",
        path=artifact["path"],
        checksum=artifact["checksum"],
        source_checksum=artifact["source_checksum"],
        schema_version=artifact["schema_version"],
        parser_version=artifact["parser_version"],
    )
    assert store.delete_document("doc-1") is True
    assert load_workbook_chunks(artifact_key)[1]["reason_code"] == "workbook_artifact_missing"
    assert store.get_document_artifact("doc-1", "workbook_mysql") is None


@pytest.mark.asyncio
async def test_table_query_cannot_open_another_tenants_workbook_artifact(tmp_path):
    from mcp.document_skills import DocumentSkillService

    source = tmp_path / "private.xlsx"
    source.write_bytes(b"placeholder")
    artifact_path = tmp_path / "private.sqlite3"
    artifact_path.write_bytes(b"not-opened")
    store = DocumentStore(str(tmp_path / "docflow.sqlite3"))
    store.create_document(
        doc_id="doc-private",
        title="private",
        original_filename=source.name,
        file_type="xlsx",
        file_path=str(source),
        user_id="bob",
        tenant_id="tenant-b",
    )
    store.upsert_document_artifact(
        doc_id="doc-private",
        artifact_type="workbook_mysql",
        tenant_id="tenant-b",
        owner_user_id="bob",
        path=str(artifact_path),
        checksum="checksum",
        source_checksum="source",
        schema_version="v1",
        parser_version="v1",
    )
    service = DocumentSkillService.__new__(DocumentSkillService)
    service._store = store
    service._kb = object()

    with pytest.raises(PermissionError):
        await service.table_query_handler(
            {"query": "sum", "doc_id": "doc-private"},
            {"user_id": "alice", "tenant_id": "tenant-a", "conv_id": ""},
        )


def test_document_original_is_tenant_partitioned_and_only_server_path_is_deleted(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCFLOW_UPLOAD_DIR", str(tmp_path / "uploads"))
    path = document_original_path(
        tenant_id="tenant-a", doc_id="doc-original", file_type="xlsx"
    )
    path.parent.mkdir(parents=True)
    path.write_bytes(b"xlsx")
    assert "tenant-a" not in str(path)
    store = DocumentStore(str(tmp_path / "docflow.sqlite3"))
    store.create_document(
        doc_id="doc-original", title="original", original_filename="original.xlsx",
        file_type="xlsx", file_path=str(path), user_id="alice", tenant_id="tenant-a",
    )

    assert store.delete_document("doc-original", delete_original=True)
    assert not path.exists()


def test_expired_workbook_artifact_is_purged_without_deleting_document(tmp_path, monkeypatch):
    database = tmp_path / "docflow.sqlite3"
    monkeypatch.setenv("DOCFLOW_WORKBOOK_DB_PATH", str(database))
    store = DocumentStore(str(database))
    source = tmp_path / "source.xlsx"
    source.write_bytes(b"source")
    store.create_document(
        doc_id="doc-expired", title="expired", original_filename="source.xlsx",
        file_type="xlsx", file_path=str(source), user_id="alice", tenant_id="tenant-a",
    )
    from storage.workbook_artifact import workbook_artifact_key

    artifact = workbook_artifact_key(tenant_id="tenant-a", doc_id="doc-expired")
    store.upsert_document_artifact(
        doc_id="doc-expired", artifact_type="workbook_mysql", tenant_id="tenant-a",
        owner_user_id="alice", path=artifact, checksum="x",
        source_checksum="y", schema_version="v1", parser_version="v1",
        retention_until="2020-01-01T00:00:00+00:00",
    )

    assert store.purge_expired_document_artifacts(now="2021-01-01T00:00:00+00:00") == 1
    assert store.get_document("doc-expired") is not None
