from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

import api.main as main
from storage.document_store import DocumentStore


class FakeDocumentWorker:
    def __init__(self):
        self.enqueued = []
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def enqueue_ingest(self, *, doc_id: str, task_id: str) -> str:
        self.enqueued.append({"doc_id": doc_id, "task_id": task_id})
        return "stream-id"


class FakeKnowledgeBase:
    def __init__(self):
        self.deleted = []

    def delete_document(self, doc_id: str) -> int:
        self.deleted.append(doc_id)
        return 1


class FakeSagClient:
    def __init__(self, *, mode="enforce", error=None):
        self.config = SimpleNamespace(mode=mode)
        self.error = error
        self.deleted = []

    async def delete_document(self, *, tenant_id: str, doc_id: str) -> bool:
        self.deleted.append((tenant_id, doc_id))
        if self.error:
            raise self.error
        return True


class DocumentListAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = DocumentStore(db_path=str(root / "docflow.sqlite3"))
        self.worker = FakeDocumentWorker()
        self.knowledge_base = FakeKnowledgeBase()
        self.old_document_store = main._document_store
        self.old_document_worker = main._document_worker
        self.old_document_skill_service = main._document_skill_service
        self.old_document_kb = main._document_kb
        self.old_document_worker_retry_after = main._document_worker_retry_after
        self.old_document_worker_last_error = main._document_worker_last_error
        self.env_patch = patch.dict(os.environ, {
            "DOCFLOW_UPLOAD_DIR": str(root / "uploads"),
            "DOCFLOW_DEV_USER_ID": "user-1",
            "DOCFLOW_DEV_TENANT_ID": "default",
        }, clear=False)
        self.env_patch.start()
        main._document_store = self.store
        main._document_worker = self.worker
        main._document_skill_service = object()
        main._document_kb = self.knowledge_base
        main._document_worker_retry_after = 0.0
        main._document_worker_last_error = None

    async def asyncTearDown(self):
        main._document_store = self.old_document_store
        main._document_worker = self.old_document_worker
        main._document_skill_service = self.old_document_skill_service
        main._document_kb = self.old_document_kb
        main._document_worker_retry_after = self.old_document_worker_retry_after
        main._document_worker_last_error = self.old_document_worker_last_error
        self.env_patch.stop()
        self.tmp.cleanup()

    async def test_list_documents_returns_frontend_contract(self):
        self.store.create_document(
            doc_id="doc-queued",
            title="Queued",
            original_filename="queued.md",
            file_type="md",
            file_path="/tmp/queued.md",
            status="uploaded",
            user_id="user-1",
            tenant_id="default",
            conv_id="conv-1",
        )
        self.store.create_document(
            doc_id="doc-processing",
            title="Processing",
            original_filename="processing.txt",
            file_type="txt",
            file_path="/tmp/processing.txt",
            status="indexing",
            user_id="user-1",
            tenant_id="default",
            conv_id="conv-1",
        )
        self.store.create_document(
            doc_id="doc-ready",
            title="Ready",
            original_filename="ready.json",
            file_type="json",
            file_path="/tmp/ready.json",
            status="ready",
            user_id="user-1",
            tenant_id="default",
            conv_id="conv-1",
        )
        self.store.create_document(
            doc_id="doc-failed",
            title="Failed",
            original_filename="failed.txt",
            file_type="txt",
            file_path="/tmp/failed.txt",
            status="failed",
            user_id="user-1",
            tenant_id="default",
            conv_id="conv-1",
        )
        self.store.update_document(
            "doc-failed",
            failed_stage="parser",
            error_message="parser failed",
        )

        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get("/documents", params={"scope": "user"})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        documents = {item["doc_id"]: item for item in body["documents"]}
        self.assertEqual(documents["doc-queued"]["status"], "queued")
        self.assertEqual(documents["doc-processing"]["status"], "processing")
        self.assertEqual(documents["doc-ready"]["status"], "ready")
        self.assertEqual(documents["doc-failed"]["status"], "failed")
        self.assertEqual(documents["doc-failed"]["failed_stage"], "parser")
        self.assertEqual(documents["doc-failed"]["error_message"], "parser failed")
        for item in documents.values():
            self.assertEqual(
                sorted(item.keys()),
                [
                    "attached_conv_id",
                    "chunk_count",
                    "conv_id",
                    "created_at",
                    "doc_id",
                    "error_message",
                    "failed_stage",
                    "file_type",
                    "original_filename",
                    "status",
                    "tenant_id",
                    "title",
                    "updated_at",
                    "user_id",
                ],
            )

    async def test_same_document_can_be_attached_to_multiple_conversations(self):
        self.store.create_document(
            doc_id="doc-shared",
            title="Shared",
            original_filename="shared.md",
            file_type="md",
            file_path="/tmp/shared.md",
            status="ready",
            user_id="user-1",
            tenant_id="default",
            conv_id="conv-1",
        )
        self.store.link_document_to_session(
            doc_id="doc-shared",
            user_id="user-1",
            tenant_id="default",
            conv_id="conv-2",
            source="manual",
        )

        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            conv1 = await client.get("/documents", params={"conv_id": "conv-1"})
            conv2 = await client.get("/documents", params={"conv_id": "conv-2"})
            conv3 = await client.get("/documents", params={"conv_id": "conv-3"})

        self.assertEqual(conv1.status_code, 200)
        self.assertEqual(conv2.status_code, 200)
        self.assertEqual(conv3.status_code, 200)
        self.assertEqual([item["doc_id"] for item in conv1.json()["documents"]], ["doc-shared"])
        self.assertEqual([item["doc_id"] for item in conv2.json()["documents"]], ["doc-shared"])
        self.assertEqual(conv1.json()["documents"][0]["conv_id"], "")
        self.assertEqual(conv2.json()["documents"][0]["conv_id"], "")
        self.assertEqual(conv1.json()["documents"][0]["attached_conv_id"], "conv-1")
        self.assertEqual(conv2.json()["documents"][0]["attached_conv_id"], "conv-2")
        self.assertEqual(conv3.json()["documents"], [])

    async def test_upload_accepts_pdf_docx_and_pptx_extensions(self):
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            for filename in ("brief.pdf", "brief.docx", "brief.pptx"):
                response = await client.post(
                    "/documents/upload",
                    data={"conv_id": "conv-1"},
                    files={"file": (filename, b"placeholder", "application/octet-stream")},
                )
                self.assertEqual(response.status_code, 200, filename)
                self.assertEqual(response.json()["file_type"], filename.rsplit(".", 1)[-1])

        self.assertEqual(len(self.worker.enqueued), 3)

    async def test_upload_recovers_missing_document_worker(self):
        recovered_worker = FakeDocumentWorker()
        main._document_worker = None

        transport = httpx.ASGITransport(app=main.app)
        with patch.object(main, "_create_document_worker", return_value=recovered_worker):
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                response = await client.post(
                    "/documents/upload",
                    data={"conv_id": "conv-1"},
                    files={"file": ("brief.txt", b"hello worker", "text/plain")},
                )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(recovered_worker.started)
        self.assertIs(main._document_worker, recovered_worker)
        self.assertEqual(len(recovered_worker.enqueued), 1)

    async def test_upload_requires_conversation_scope_for_supported_document(self):
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(
                "/documents/upload",
                files={"file": ("brief.txt", b"hello", "text/plain")},
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("conv_id is required", response.json()["detail"])

    async def test_upload_rejects_legacy_office_extensions(self):
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(
                "/documents/upload",
                files={"file": ("legacy.doc", b"placeholder", "application/msword")},
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("txt / md / json / pdf / docx / pptx", response.json()["detail"])

    async def test_delete_document_cascades_server_owned_original_and_index(self):
        from storage.document_paths import document_original_path

        path = document_original_path(
            tenant_id="default", doc_id="doc-delete", file_type="xlsx"
        )
        path.parent.mkdir(parents=True)
        path.write_bytes(b"xlsx")
        self.store.create_document(
            doc_id="doc-delete", title="Delete", original_filename="delete.xlsx",
            file_type="xlsx", file_path=str(path), status="ready",
            user_id="user-1", tenant_id="default", conv_id="conv-1",
        )

        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.delete("/documents/doc-delete")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(path.exists())
        self.assertIsNone(self.store.get_document("doc-delete"))
        self.assertEqual(self.knowledge_base.deleted, ["doc-delete"])

    async def test_delete_document_removes_sag_derivative_first(self):
        self.store.create_document(
            doc_id="doc-sag-delete", title="Delete", original_filename="delete.txt",
            file_type="txt", file_path="/tmp/delete.txt", status="ready",
            user_id="user-1", tenant_id="default", conv_id="conv-1",
        )
        sag = FakeSagClient()
        main._document_skill_service = SimpleNamespace(_sag_retrieval=sag)

        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.delete("/documents/doc-sag-delete")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["sag_deleted"])
        self.assertEqual(sag.deleted, [("default", "doc-sag-delete")])
        self.assertEqual(self.knowledge_base.deleted[-1], "doc-sag-delete")

    async def test_enforce_delete_failure_preserves_canonical_document(self):
        self.store.create_document(
            doc_id="doc-sag-fail", title="Keep", original_filename="keep.txt",
            file_type="txt", file_path="/tmp/keep.txt", status="ready",
            user_id="user-1", tenant_id="default", conv_id="conv-1",
        )
        sag = FakeSagClient(error=RuntimeError("offline"))
        main._document_skill_service = SimpleNamespace(_sag_retrieval=sag)

        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.delete("/documents/doc-sag-fail")

        self.assertEqual(response.status_code, 503)
        self.assertIsNotNone(self.store.get_document("doc-sag-fail"))
        self.assertNotIn("doc-sag-fail", self.knowledge_base.deleted)


if __name__ == "__main__":
    unittest.main()
