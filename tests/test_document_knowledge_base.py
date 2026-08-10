from __future__ import annotations

import asyncio
import unittest

from mcp.document_knowledge_base import DocumentKnowledgeBase
from mcp.document_skills import DocumentSkillService


class FakeCollection:
    def __init__(self):
        self.rows = []
        self.deletes = []

    def add(self, *, ids, documents, metadatas):
        for chroma_id, document, metadata in zip(ids, documents, metadatas):
            self.rows.append({"id": chroma_id, "document": document, "metadata": metadata})

    def delete(self, *, where=None):
        self.deletes.append(where or {})
        if not where:
            return
        self.rows = [
            row for row in self.rows
            if not all(row["metadata"].get(key) == value for key, value in where.items())
        ]

    def query(self, **kwargs):
        query = (kwargs["query_texts"][0] or "").lower()
        where = kwargs.get("where") or {}
        n_results = kwargs.get("n_results", 5)
        rows = [
            row for row in self.rows
            if all(row["metadata"].get(key) == value for key, value in where.items())
        ]
        rows.sort(key=lambda row: 0 if query in row["document"].lower() else 1)
        rows = rows[:n_results]
        return {
            "documents": [[row["document"] for row in rows]],
            "metadatas": [[row["metadata"] for row in rows]],
            "distances": [[0.05 + (index * 0.1) for index, _ in enumerate(rows)]],
        }

    def get(self, **kwargs):
        where = kwargs.get("where") or {}
        requested_ids = set(kwargs.get("ids") or [])
        rows = [
            row for row in self.rows
            if not requested_ids or row["id"] in requested_ids
            if all(row["metadata"].get(key) == value for key, value in where.items())
        ]
        return {
            "ids": [row["id"] for row in rows],
            "documents": [row["document"] for row in rows],
            "metadatas": [row["metadata"] for row in rows],
        }

    def count(self):
        return len(self.rows)


class FakeLargeDistanceCollection(FakeCollection):
    def query(self, **kwargs):
        result = super().query(**kwargs)
        result["distances"] = [[1.5 for _ in result["documents"][0]]]
        return result


class FakeSearchKB:
    def __init__(self):
        self.calls = []

    def search(self, *, query, top_k=5, doc_id=None):
        self.calls.append({"query": query, "top_k": top_k, "doc_id": doc_id})
        return [{"content": "ok"}]


class DocumentKnowledgeBaseMediaTests(unittest.TestCase):
    def _kb(self):
        kb = DocumentKnowledgeBase.__new__(DocumentKnowledgeBase)
        kb._collection = FakeCollection()
        return kb

    def test_index_media_extraction_writes_media_chunks_without_deleting_document_chunks(self):
        kb = self._kb()
        kb.index_document(
            doc_id="doc-1",
            title="Original document",
            file_type="txt",
            text="original document body",
        )

        records = kb.index_media_extraction(
            media_id="media-1",
            extraction_id="ext-1",
            doc_id="doc-1",
            user_id="user-1",
            modality="audio",
            pipeline="asr",
            provider="fake_asr",
            model="fake-model",
            filename="meeting.wav",
            text="meeting transcript about launch risk",
        )

        self.assertEqual(len(records), 1)
        self.assertEqual(kb.doc_count, 2)
        self.assertEqual(kb._collection.deletes[-1], {"extraction_id": "ext-1"})

        media_meta = [
            row["metadata"] for row in kb._collection.rows
            if row["metadata"].get("source_type") == "media_extraction"
        ][0]
        self.assertEqual(media_meta["media_id"], "media-1")
        self.assertEqual(media_meta["extraction_id"], "ext-1")
        self.assertEqual(media_meta["doc_id"], "doc-1")
        self.assertEqual(media_meta["user_id"], "user-1")
        self.assertEqual(media_meta["pipeline"], "asr")
        self.assertEqual(media_meta["provider"], "fake_asr")
        self.assertEqual(media_meta["filename"], "meeting.wav")

    def test_doc_scoped_search_can_return_media_extraction_metadata(self):
        kb = self._kb()
        kb.index_media_extraction(
            media_id="media-2",
            extraction_id="ext-2",
            doc_id="doc-2",
            user_id="user-2",
            modality="image",
            pipeline="ocr_caption",
            provider="composite_image",
            model="qwen-vl",
            filename="invoice.png",
            text="invoice total is 128 dollars",
        )

        results = kb.search("invoice total", top_k=3, doc_id="doc-2")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["source_type"], "media_extraction")
        self.assertEqual(results[0]["media_id"], "media-2")
        self.assertEqual(results[0]["extraction_id"], "ext-2")
        self.assertEqual(results[0]["modality"], "image")
        self.assertEqual(results[0]["pipeline"], "ocr_caption")
        self.assertEqual(results[0]["provider"], "composite_image")
        self.assertEqual(results[0]["model"], "qwen-vl")
        self.assertEqual(results[0]["filename"], "invoice.png")

    def test_sag_media_export_keeps_canonical_scope_and_chunk_text(self):
        kb = self._kb()
        records = kb.index_media_extraction(
            media_id="media-sag",
            extraction_id="ext-sag",
            doc_id="doc-sag-media",
            user_id="user-sag",
            tenant_id="tenant-sag",
            modality="audio",
            pipeline="asr",
            provider="test",
            model="test",
            filename="meeting.wav",
            text="canonical media evidence",
        )
        exported = kb.get_media_chunks_for_sag(
            extraction_id="ext-sag",
            tenant_id="tenant-sag",
            user_id="user-sag",
        )
        self.assertEqual(exported[0]["source_chunk_id"], records[0]["chroma_id"])
        self.assertIn("canonical media evidence", exported[0]["content"])
        self.assertEqual(exported[0]["metadata"]["doc_id"], "doc-sag-media")
        self.assertEqual(exported[0]["metadata"]["media_id"], "media-sag")
        self.assertEqual(
            kb.get_media_chunks_for_sag(
                extraction_id="ext-sag",
                tenant_id="tenant-other",
                user_id="user-sag",
            ),
            [],
        )

    def test_search_keeps_l2_distance_hits_after_normalizing_score(self):
        kb = DocumentKnowledgeBase.__new__(DocumentKnowledgeBase)
        kb._collection = FakeLargeDistanceCollection()
        kb.index_document(
            doc_id="doc-l2",
            title="Patent",
            file_type="docx",
            text="unmanned aerial vehicle wind risk replanning",
        )

        results = kb.search("wind risk", top_k=1, doc_id="doc-l2")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["score"], round(1 / (1 + 1.5), 4))

    def test_search_handler_uses_context_doc_id_and_message_when_params_are_empty(self):
        kb = FakeSearchKB()
        service = DocumentSkillService.__new__(DocumentSkillService)
        service._kb = kb

        result = asyncio.run(service.search_handler({}, {"doc_id": "doc-context", "message": "review this"}))

        self.assertEqual(result, [{"content": "ok"}])
        self.assertEqual(kb.calls[0]["doc_id"], "doc-context")
        self.assertEqual(kb.calls[0]["query"], "review this")

    def test_index_document_uses_default_overlap_chunks(self):
        kb = self._kb()
        text = "ABCDEFGHIJ" * 70

        kb.index_document(
            doc_id="doc-overlap",
            title="Overlap",
            file_type="txt",
            text=text,
        )

        chunks = [row["document"] for row in kb._collection.rows]
        self.assertGreaterEqual(len(chunks), 2)
        self.assertEqual(chunks[0][-60:], chunks[1][:60])

    def test_sag_export_and_hydration_keep_canonical_chunk_text(self):
        kb = self._kb()
        records = kb.index_document(
            doc_id="doc-sag",
            title="Canonical",
            file_type="txt",
            text="canonical evidence body",
            user_id="user-sag",
            tenant_id="tenant-sag",
        )
        exported = kb.get_document_chunks_for_sag(
            doc_id="doc-sag",
            tenant_id="tenant-sag",
            user_id="user-sag",
        )
        self.assertEqual(exported[0]["source_chunk_id"], records[0]["chroma_id"])
        self.assertEqual(exported[0]["content"], "canonical evidence body")

        hydrated = kb.hydrate_sag_results(
            [{
                "content": "untrusted SAG copy",
                "score": 0.93,
                "metadata": {"source_chunk_id": records[0]["chroma_id"]},
            }],
            tenant_id="tenant-sag",
            user_id="user-sag",
            allowed_doc_ids=["doc-sag"],
        )
        self.assertEqual(hydrated[0]["content"], "canonical evidence body")
        self.assertEqual(hydrated[0]["score"], 0.93)

    def test_sag_hydration_fails_closed_on_wrong_scope(self):
        kb = self._kb()
        records = kb.index_document(
            doc_id="doc-private",
            title="Private",
            file_type="txt",
            text="private evidence",
            user_id="owner",
            tenant_id="tenant-private",
        )
        with self.assertRaisesRegex(ValueError, "tenant"):
            kb.hydrate_sag_results(
                [{"metadata": {"source_chunk_id": records[0]["chroma_id"]}}],
                tenant_id="tenant-other",
                user_id="owner",
                allowed_doc_ids=["doc-private"],
            )

    def test_doc_search_hybrid_uses_documents_bm25_index(self):
        kb = self._kb()
        kb.index_document(
            doc_id="doc-hybrid",
            title="Hybrid document",
            file_type="txt",
            text="API_KEY_HEADER 是用于认证的精确字段。普通语义检索也可以召回。",
            user_id="user-hybrid",
            tenant_id="default",
        )
        service = DocumentSkillService.__new__(DocumentSkillService)
        service._kb = kb
        service._bm25_index = None

        refreshed = service.refresh_hybrid_index()
        result = asyncio.run(service.search_handler(
            {"query": "API_KEY_HEADER", "top_k": 1},
            {"user_id": "user-hybrid", "tenant_id": "default"},
        ))

        self.assertTrue(refreshed)
        self.assertEqual(result[0]["doc_id"], "doc-hybrid")
        self.assertIn(result[0]["retrieval_mode"], {"lexical", "hybrid"})

    def test_media_question_prioritizes_media_extractions_over_document_chunks(self):
        kb = self._kb()
        kb.index_document(
            doc_id="doc-3",
            title="Review document",
            file_type="docx",
            text="document paragraph one\nanother document paragraph",
        )
        kb.index_media_extraction(
            media_id="media-3",
            extraction_id="ext-3",
            doc_id="doc-3",
            user_id="user-3",
            modality="audio",
            pipeline="asr",
            provider="fake_asr",
            model="fake-model",
            filename="meeting.mp3",
            text="audio transcript says RTX 3080 is risky at current price",
        )

        results = kb.search("音频内容是什么", top_k=2, doc_id="doc-3")

        self.assertEqual(results[0]["source_type"], "media_extraction")
        self.assertEqual(results[0]["modality"], "audio")
        self.assertEqual(results[0]["filename"], "meeting.mp3")
        self.assertIn("RTX 3080", results[0]["content"])

    def test_session_search_uses_allowed_doc_and_media_ids_not_conv_metadata(self):
        kb = self._kb()
        kb.index_document(
            doc_id="doc-allowed",
            title="Allowed",
            file_type="txt",
            text="alpha launch plan belongs to the active conversation",
            user_id="user-1",
            tenant_id="default",
            conv_id="old-upload-conv",
        )
        kb.index_document(
            doc_id="doc-blocked",
            title="Blocked",
            file_type="txt",
            text="alpha launch plan from another conversation",
            user_id="user-1",
            tenant_id="default",
            conv_id="active-conv",
        )
        kb.index_media_extraction(
            media_id="media-allowed",
            extraction_id="ext-allowed",
            doc_id=None,
            user_id="user-1",
            tenant_id="default",
            conv_id="old-media-conv",
            modality="audio",
            pipeline="asr",
            provider="fake_asr",
            model="fake-model",
            filename="meeting.wav",
            text="audio says alpha launch is approved",
        )

        results = kb.search(
            "alpha launch",
            top_k=5,
            user_id="user-1",
            tenant_id="default",
            conv_id="active-conv",
            allowed_doc_ids=["doc-allowed"],
            allowed_media_ids=["media-allowed"],
        )

        ids = {(item.get("doc_id") or "", item.get("media_id") or "") for item in results}
        self.assertIn(("doc-allowed", ""), ids)
        self.assertIn(("", "media-allowed"), ids)
        self.assertNotIn(("doc-blocked", ""), ids)


if __name__ == "__main__":
    unittest.main()
