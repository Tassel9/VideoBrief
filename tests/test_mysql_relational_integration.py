"""Opt-in MySQL 8 integration coverage for every production relational store."""
from __future__ import annotations

import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest


pytestmark = pytest.mark.skipif(
    os.getenv("DOCFLOW_RELATIONAL_BACKEND", "").lower() != "mysql"
    or os.getenv("DOCFLOW_MYSQL_INTEGRATION", "0") != "1",
    reason="requires the disposable mysql-eval service",
)


@pytest.mark.asyncio
async def test_all_relational_stores_bootstrap_and_round_trip(tmp_path: Path) -> None:
    from agents.coordination.sqlite_store import CoordinationStore
    from agents.coordination.types import PrincipalScope
    from agents.hitl.sqlite_store import HITLStore
    from agents.scheduler import ScheduleType, Scheduler
    from agents.task_system import TaskManager
    from core.user_confirmation import UserConfirmationManager
    from gateway.router import ChannelGateway
    from mcp.action_audit import ActionAuditLogger
    from memory.session_log import SessionLog
    from storage.document_store import DocumentStore
    from storage.media_store import MediaStore
    from storage.workbook_artifact import (
        build_workbook_artifact,
        delete_workbook_artifact,
        load_workbook_chunks,
    )

    suffix = uuid.uuid4().hex[:12]
    tenant_id = f"tenant-{suffix}"
    user_id = f"user-{suffix}"
    conv_id = f"conv-{suffix}"
    db_hint = str(tmp_path / "ignored-by-mysql.sqlite3")

    documents = DocumentStore(db_hint)
    doc_id = f"doc-{suffix}"
    long_document_path = str(tmp_path / ("document-segment-" * 12) / "integration.txt")
    document = documents.create_document(
        doc_id=doc_id,
        title="MySQL integration",
        original_filename="integration.txt",
        file_type="txt",
        file_path=long_document_path,
        user_id=user_id,
        tenant_id=tenant_id,
        conv_id=conv_id,
    )
    assert document["tenant_id"] == tenant_id
    assert documents.get_document(doc_id)["file_path"] == long_document_path
    assert documents.has_document_access(
        doc_id,
        user_id=user_id,
        tenant_id=tenant_id,
        conv_id=conv_id,
        require_session_link=True,
    )
    documents.add_chunks(
        doc_id,
        [{"id": f"chunk-{suffix}", "chunk_index": 0, "chroma_id": f"vec-{suffix}", "text_preview": "hello"}],
    )
    assert documents.list_chunks(doc_id)[0]["text_preview"] == "hello"

    media = MediaStore(db_hint, media_root=str(tmp_path / "media"))
    media_id = f"media-{suffix}"
    long_media_path = str(tmp_path / ("media-segment-" * 12) / "clip.wav")
    media.create_media_asset(
        media_id=media_id,
        filename="clip.wav",
        content_type="audio/wav",
        modality="audio",
        size_bytes=4,
        digest=uuid.uuid4().hex,
        storage_path=long_media_path,
        doc_id=doc_id,
        user_id=user_id,
        tenant_id=tenant_id,
        conv_id=conv_id,
    )
    assert media.get_media_asset(media_id)["storage_path"] == long_media_path
    extraction = media.record_extraction(
        media_id=media_id,
        pipeline="integration",
        provider="test",
        status="completed",
        text="transcript",
    )
    assert media.get_extraction(extraction["extraction_id"])["text"] == "transcript"

    session_log = SessionLog(db_hint)
    await session_log.insert_message(user_id, conv_id, "user", "hello mysql", 0)
    assert (await session_log.get_messages(user_id, conv_id))[0]["content"] == "hello mysql"

    audit = ActionAuditLogger(db_hint)
    audit_id = audit.record(tool_name="mysql_smoke", status="completed", conv_id=conv_id)
    assert any(row["audit_id"] == audit_id for row in audit.query_by_conv_id(conv_id))

    UserConfirmationManager(db_hint)
    ChannelGateway(db_path=db_hint)

    tasks = TaskManager(db_hint, worker_id=f"worker-{suffix}")
    task = tasks.create_task(conv_id=conv_id, user_id=user_id, tenant_id=tenant_id, title="mysql")
    assert tasks.get_task(task.task_id).tenant_id == tenant_id

    scheduler = Scheduler(db_hint)
    schedule = scheduler.add_schedule(
        schedule_type=ScheduleType.ONE_SHOT,
        name="mysql",
        agent_id="general",
        conv_id=conv_id,
        user_id=user_id,
    )
    assert scheduler.get_schedule(schedule.schedule_id).name == "mysql"

    hitl = HITLStore(db_hint)
    hitl_run = hitl.create_run(
        tenant_id=tenant_id,
        user_id=user_id,
        request_id=f"request-{suffix}",
        entrypoint="mysql-integration",
    )
    assert hitl.get_run(hitl_run["run_id"], tenant_id=tenant_id)["user_id"] == user_id

    coordination = CoordinationStore(db_hint)
    board = coordination.create_run(
        scope=PrincipalScope(tenant_id, user_id),
        request_id=f"coord-request-{suffix}",
        goal="verify mysql",
    )
    assert board["run"]["tenant_id"] == tenant_id

    source = tmp_path / "source.xlsx"
    source.write_bytes(b"mysql-workbook-source")
    parsed = SimpleNamespace(
        parser_version="integration-v1",
        metadata={"workbook_manifest": {"sheets": ["Sheet1"]}},
        blocks=[
            SimpleNamespace(
                block_type="sheet_row",
                sheet_name="Sheet1",
                cell_range="A1:B1",
                visible=True,
                text="name | value",
                metadata={"row_index": 1},
            )
        ],
    )
    artifact = build_workbook_artifact(
        parsed_document=parsed,
        source_path=source,
        doc_id=doc_id,
        tenant_id=tenant_id,
        user_id=user_id,
    )
    chunks, workbook_meta = load_workbook_chunks(artifact["path"])
    assert chunks[0]["content"] == "name | value"
    assert workbook_meta["schema_version"] == "workbook-mysql-v1"
    assert delete_workbook_artifact(artifact["path"])
