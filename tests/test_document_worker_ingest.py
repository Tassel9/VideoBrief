from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from docx import Document

from mcp.document_knowledge_base import DocumentKnowledgeBase
from core.document_text_extractor import DocumentParseError
from storage.document_store import DocumentStore
from workers.document_worker import DocumentWorker


class FakeCollection:
    def __init__(self):
        self.rows = []

    def add(self, *, ids, documents, metadatas):
        for chroma_id, document, metadata in zip(ids, documents, metadatas):
            self.rows.append({"id": chroma_id, "document": document, "metadata": metadata})

    def delete(self, *, where=None):
        if not where:
            return
        self.rows = [
            row for row in self.rows
            if not all(row["metadata"].get(key) == value for key, value in where.items())
        ]

    def count(self):
        return len(self.rows)


class FakeSkillService:
    def __init__(self):
        self.refresh_count = 0

    async def summarize_handler(self, params, context):
        return {}

    async def keywords_handler(self, params, context):
        return {}

    def refresh_hybrid_index(self):
        self.refresh_count += 1
        return True


class FakeCleanupRedis:
    def __init__(self):
        self.messages = []
        self.acks = []

    async def xadd(self, stream, payload):
        self.messages.append((stream, payload))

    async def xack(self, stream, group, message_id):
        self.acks.append((stream, group, message_id))


class DocumentWorkerIngestTests(unittest.IsolatedAsyncioTestCase):
    def _knowledge_base(self):
        kb = DocumentKnowledgeBase.__new__(DocumentKnowledgeBase)
        kb._collection = FakeCollection()
        return kb

    def test_parser_validation_error_is_not_retryable(self):
        error = DocumentParseError("DOCUMENT_XLSX_TEXT_LIMIT_EXCEEDED", "over budget")
        self.assertFalse(DocumentWorker._is_retryable_error(error))
        self.assertTrue(DocumentWorker._is_retryable_error(RuntimeError("temporary backend failure")))

    async def test_docx_upload_file_is_parsed_chunked_and_marked_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            doc_path = root / "sample.docx"
            document = Document()
            document.add_paragraph("DocFlow worker regression paragraph")
            table = document.add_table(rows=1, cols=2)
            table.cell(0, 0).text = "风险"
            table.cell(0, 1).text = "依赖缺失"
            document.save(doc_path)

            store = DocumentStore(db_path=str(root / "docflow.sqlite3"))
            store.create_document(
                doc_id="doc-1",
                title="Sample",
                original_filename="sample.docx",
                file_type="docx",
                file_path=str(doc_path),
            )
            store.create_task(task_id="task-1", doc_id="doc-1", task_type="ingest")

            skills = FakeSkillService()
            worker = DocumentWorker(
                redis_url="redis://127.0.0.1:1/0",
                store=store,
                knowledge_base=self._knowledge_base(),
                skill_service=skills,
            )

            await worker._process_ingest(doc_id="doc-1", task_id="task-1")

            task = store.get_task("task-1")
            doc = store.get_document("doc-1")
            chunks = store.list_chunks("doc-1")

            self.assertEqual(task["status"], "success")
            self.assertIsNone(task["failed_stage"])
            self.assertIsNone(task["error_message"])
            self.assertEqual(doc["status"], "ready")
            self.assertIsNone(doc["failed_stage"])
            self.assertIsNone(doc["error_message"])
            self.assertGreater(doc["chunk_count"], 0)
            self.assertEqual(len(chunks), doc["chunk_count"])
            self.assertIn("DocFlow worker regression paragraph", chunks[0]["text_preview"])
            self.assertEqual(skills.refresh_count, 1)

    async def test_terminal_failure_cleans_sag_before_canonical_chunks(self):
        events = []

        class Store:
            def get_task(self, task_id):
                return {"attempts": 0, "failed_stage": "indexing"}

            def update_task(self, *args, **kwargs):
                return None

            def update_document(self, *args, **kwargs):
                return None

            def get_document(self, doc_id):
                return {"id": doc_id, "tenant_id": "tenant-a"}

            def delete_document_artifacts(self, doc_id):
                events.append("artifacts")

        class KB:
            def delete_document(self, doc_id):
                events.append("canonical")
                return 1

        class Sag:
            config = type("Config", (), {"mode": "enforce"})()

            async def delete_document(self, *, tenant_id, doc_id):
                events.append("sag")
                return True

        worker = DocumentWorker.__new__(DocumentWorker)
        worker._store = Store()
        worker._kb = KB()
        worker._skills = type("Skills", (), {"_sag_retrieval": Sag()})()
        worker._redis = FakeCleanupRedis()
        worker._stream = "jobs"
        worker._dead_stream = "dead"
        worker._group = "workers"
        worker._max_attempts = 1

        await worker._retry_or_fail("message-1", "doc-a", "task-a", RuntimeError("boom"))

        self.assertEqual(events[:2], ["sag", "canonical"])
        self.assertEqual(worker._redis.acks, [("jobs", "workers", "message-1")])


if __name__ == "__main__":
    unittest.main()
