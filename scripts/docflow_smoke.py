"""Lightweight MySQL-backed DocFlow persistence smoke check."""

from __future__ import annotations

import uuid
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from storage.document_store import DocumentStore


def main() -> None:
    store = DocumentStore()

    doc_id = str(uuid.uuid4())
    task_id = str(uuid.uuid4())

    store.create_document(
        doc_id=doc_id,
        title="DocFlow smoke document",
        original_filename="demo.md",
        file_type="md",
        file_path="data/uploads/demo/original.md",
        user_id="docflow-smoke",
        tenant_id="docflow-smoke",
    )
    store.create_task(task_id=task_id, doc_id=doc_id, task_type="ingest")
    store.update_task(task_id, status="running", progress=50)
    store.add_chunks(doc_id, [
        {
            "id": str(uuid.uuid4()),
            "chunk_index": 0,
            "chroma_id": "demo_chunk_0",
            "text_preview": "DocFlow smoke chunk",
        }
    ])
    store.update_document(doc_id, status="ready", chunk_count=1, summary="Smoke summary")
    doc = store.get_document(doc_id)
    task = store.get_task(task_id)
    chunks = store.list_chunks(doc_id)

    assert doc is not None and doc["status"] == "ready"
    assert task is not None and task["progress"] == 50
    assert len(chunks) == 1 and chunks[0]["chroma_id"] == "demo_chunk_0"
    assert store.delete_document(doc_id)
    print("docflow_mysql_smoke_ok")


if __name__ == "__main__":
    main()
