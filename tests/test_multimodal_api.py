from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import api.main as main
from core.multimodal_extraction import ExtractionResult, ExtractionStatus, MultimodalExtractionService
from core.multimodal_input import InputModality, MultimodalInputNormalizer
from storage.media_store import MediaStore
from storage.object_store import LocalObjectStore
from core.video_context import VideoContext, VideoSegment


class EnqueueSpy:
    def __init__(self):
        self.messages = []

    async def enqueue(self, task, *, trace_id=""):
        self.messages.append((task, trace_id))


class FakeExtractor:
    def __init__(self, result: ExtractionResult):
        self.result = result
        self.calls = []

    async def extract_upload(self, *, filename: str, content_type: str = "", content: bytes = b"", metadata=None):
        self.calls.append(
            {
                "filename": filename,
                "content_type": content_type,
                "content": content,
                "metadata": metadata or {},
            }
        )
        block = MultimodalInputNormalizer().from_upload(
            filename=filename,
            content_type=content_type,
            content=content,
            metadata=metadata,
        )
        return MultimodalExtractionService._block_with_extraction(block, self.result), self.result


class NoCallASR:
    async def transcribe(self, content, *, filename="", content_type=""):
        raise AssertionError("video request should not call ASR")


class NoCallOCR:
    async def extract_text(self, content, *, filename="", content_type=""):
        raise AssertionError("video request should not call OCR")


class NoCallCaption:
    async def caption(self, content, *, filename="", content_type=""):
        raise AssertionError("video request should not call caption")


class SpyDocumentKB:
    def __init__(self):
        self.calls = []

    def index_media_extraction(self, **kwargs):
        self.calls.append(kwargs)
        return [{"id": "chunk-1", "chroma_id": "media_chunk_1"}]


class SpyToolManager:
    def __init__(self):
        self.invalidated = []

    def invalidate_cache(self, name=None):
        self.invalidated.append(name)
        return 1


class MultimodalAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = MediaStore(
            db_path=str(root / "docflow.sqlite3"),
            media_root=str(root / "media"),
        )
        self.kb = SpyDocumentKB()
        self.tool_manager = SpyToolManager()
        self.old_extractor = main._multimodal_extractor
        self.old_media_store = main._media_store
        self.old_document_kb = main._document_kb
        self.old_tool_manager = main._tool_manager
        self.old_document_store = main._document_store
        self.old_object_store = main._object_store
        self.old_video_worker = main._video_worker
        self.env_patch = patch.dict(os.environ, {"DOCFLOW_DEV_USER_ID": "user-1", "DOCFLOW_DEV_TENANT_ID": "default"}, clear=False)
        self.env_patch.start()
        main._media_store = self.store
        main._document_kb = self.kb
        main._tool_manager = self.tool_manager
        main._document_store = None
        main._object_store = LocalObjectStore(root / "objects")
        main._video_worker = EnqueueSpy()

    async def asyncTearDown(self):
        main._multimodal_extractor = self.old_extractor
        main._media_store = self.old_media_store
        main._document_kb = self.old_document_kb
        main._tool_manager = self.old_tool_manager
        main._document_store = self.old_document_store
        main._object_store = self.old_object_store
        main._video_worker = self.old_video_worker
        self.env_patch.stop()
        self.tmp.cleanup()

    async def _post_extract(self, *, filename: str, content: bytes, content_type: str, data=None):
        form_data = {"conv_id": "conv-1", **(data or {})}
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.post(
                "/multimodal/extract",
                data=form_data,
                files={"file": (filename, content, content_type)},
            )

    async def test_extract_returns_ids_and_persists_asset_and_extraction(self):
        main._multimodal_extractor = FakeExtractor(
            ExtractionResult(
                modality=InputModality.AUDIO,
                pipeline="asr",
                provider="fake_asr",
                model="fake-model",
                status=ExtractionStatus.SUCCESS,
                text="meeting transcript",
                metadata={"duration": 3.0},
            )
        )

        response = await self._post_extract(
            filename="meeting.wav",
            content=b"audio",
            content_type="audio/wav",
            data={"user_id": "user-1", "doc_id": "doc-1"},
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("media_id", body)
        self.assertIn("extraction_id", body)
        self.assertEqual(body["extraction"]["status"], "success")
        self.assertTrue(body["rag_indexed"])
        self.assertEqual(body["indexed_chunks"], 1)

        asset = self.store.get_media_asset(body["media_id"])
        self.assertIsNotNone(asset)
        self.assertEqual(asset["filename"], "meeting.wav")
        self.assertEqual(asset["doc_id"], "doc-1")
        self.assertEqual(asset["user_id"], "user-1")
        self.assertEqual(asset["tenant_id"], "default")
        self.assertEqual(asset["conv_id"], "")
        self.assertEqual(
            self.store.list_session_media_ids(user_id="user-1", tenant_id="default", conv_id="conv-1"),
            [body["media_id"]],
        )
        self.assertEqual(Path(asset["storage_path"]).read_bytes(), b"audio")

        rows = self.store.list_media_extractions(body["media_id"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["extraction_id"], body["extraction_id"])
        self.assertEqual(rows[0]["status"], "success")
        self.assertEqual(rows[0]["text"], "meeting transcript")
        self.assertEqual(len(self.kb.calls), 1)
        self.assertEqual(self.kb.calls[0]["media_id"], body["media_id"])
        self.assertEqual(self.kb.calls[0]["extraction_id"], body["extraction_id"])
        self.assertEqual(self.kb.calls[0]["doc_id"], "doc-1")
        self.assertEqual(self.kb.calls[0]["user_id"], "user-1")
        self.assertEqual(self.kb.calls[0]["tenant_id"], "default")
        self.assertEqual(self.kb.calls[0]["conv_id"], "")
        self.assertEqual(self.kb.calls[0]["modality"], "audio")
        self.assertEqual(self.kb.calls[0]["pipeline"], "asr")
        self.assertEqual(self.kb.calls[0]["provider"], "fake_asr")
        self.assertEqual(self.kb.calls[0]["model"], "fake-model")
        self.assertEqual(self.kb.calls[0]["filename"], "meeting.wav")
        self.assertEqual(self.kb.calls[0]["text"], "meeting transcript")
        self.assertEqual(self.tool_manager.invalidated, ["doc_search", "doc_table_query"])

        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            media_response = await client.get(f"/media/{body['media_id']}")
            linked_media_response = await client.get(
                f"/media/{body['media_id']}",
                params={"conv_id": "conv-1"},
            )
            blocked_media_response = await client.get(
                f"/media/{body['media_id']}",
                params={"conv_id": "conv-2"},
            )
            attach_response = await client.post(
                f"/media/{body['media_id']}/attach",
                json={"conv_id": "conv-2"},
            )
            attached_media_response = await client.get(
                f"/media/{body['media_id']}",
                params={"conv_id": "conv-2"},
            )
            extraction_response = await client.get(
                f"/media/{body['media_id']}/extractions",
                params={"conv_id": "conv-1"},
            )
        self.assertEqual(media_response.status_code, 200)
        self.assertEqual(linked_media_response.status_code, 200)
        self.assertEqual(blocked_media_response.status_code, 403)
        self.assertEqual(attach_response.status_code, 200)
        self.assertEqual(attached_media_response.status_code, 200)
        self.assertEqual(extraction_response.status_code, 200)
        self.assertEqual(extraction_response.json()["extractions"][0]["status"], "success")
        self.assertEqual(
            self.tool_manager.invalidated,
            ["doc_search", "doc_table_query", "doc_search", "doc_table_query"],
        )

    async def test_failed_result_is_persisted(self):
        main._multimodal_extractor = FakeExtractor(
            ExtractionResult(
                modality=InputModality.AUDIO,
                pipeline="asr",
                provider="fake_asr",
                model="fake-model",
                status=ExtractionStatus.FAILED,
                error="adapter failed",
            )
        )

        response = await self._post_extract(
            filename="broken.wav",
            content=b"audio",
            content_type="audio/wav",
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        rows = self.store.list_media_extractions(body["media_id"])
        self.assertEqual(rows[0]["status"], "failed")
        self.assertEqual(rows[0]["error"], "adapter failed")
        self.assertEqual(self.kb.calls, [])
        self.assertEqual(self.tool_manager.invalidated, [])

    async def test_skipped_result_is_persisted(self):
        main._multimodal_extractor = FakeExtractor(
            ExtractionResult(
                modality=InputModality.TEXT,
                pipeline="text",
                provider="local",
                status=ExtractionStatus.SKIPPED,
                text="plain text",
                metadata={"reason": "already_text"},
            )
        )

        response = await self._post_extract(
            filename="notes.txt",
            content=b"plain text",
            content_type="text/plain",
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        rows = self.store.list_media_extractions(body["media_id"])
        self.assertEqual(rows[0]["status"], "skipped")
        self.assertEqual(rows[0]["provider"], "local")
        self.assertEqual(len(self.kb.calls), 1)
        self.assertEqual(self.kb.calls[0]["pipeline"], "text")
        self.assertEqual(self.kb.calls[0]["text"], "plain text")
        self.assertEqual(self.tool_manager.invalidated, ["doc_search", "doc_table_query"])

    async def test_size_limit_returns_clear_error_before_persistence(self):
        fake = FakeExtractor(
            ExtractionResult(
                modality=InputModality.AUDIO,
                pipeline="asr",
                provider="fake_asr",
                text="should not run",
            )
        )
        main._multimodal_extractor = fake

        with patch.dict(os.environ, {"DOCFLOW_MEDIA_MAX_BYTES": "3"}, clear=False):
            response = await self._post_extract(
                filename="too-large.wav",
                content=b"1234",
                content_type="audio/wav",
            )

        self.assertEqual(response.status_code, 413)
        self.assertIn("3 bytes", response.json()["detail"])
        self.assertEqual(fake.calls, [])

    async def test_video_returns_durable_async_task_and_deduplicates_upload(self):
        main._multimodal_extractor = MultimodalExtractionService(
            asr_adapter=NoCallASR(),
            ocr_adapter=NoCallOCR(),
            caption_adapter=NoCallCaption(),
        )

        response = await self._post_extract(
            filename="clip.mp4",
            content=b"video",
            content_type="video/mp4",
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["modality"], "video")
        self.assertEqual(body["status"], "queued")
        self.assertFalse(body["deduplicated"])
        self.assertEqual(len(main._video_worker.messages), 1)
        rows = self.store.list_media_extractions(body["media_id"])
        self.assertEqual(rows, [])
        self.assertEqual(self.kb.calls, [])
        self.assertEqual(self.tool_manager.invalidated, [])

        duplicate = await self._post_extract(
            filename="clip-copy.mp4",
            content=b"video",
            content_type="video/mp4",
        )
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(duplicate.json()["media_id"], body["media_id"])
        self.assertEqual(duplicate.json()["task_id"], body["task_id"])
        self.assertTrue(duplicate.json()["deduplicated"])
        self.assertEqual(len(main._video_worker.messages), 1)

        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            task_response = await client.get(
                f"/media/tasks/{body['task_id']}", params={"conv_id": "conv-1"}
            )
            list_response = await client.get("/media", params={"conv_id": "conv-1"})
            content_response = await client.get(
                f"/media/{body['media_id']}/content", params={"conv_id": "conv-1"}
            )
        self.assertEqual(task_response.status_code, 200)
        self.assertEqual(task_response.json()["task"]["stage"], "queued")
        self.assertEqual(len(list_response.json()["media"]), 1)
        self.assertEqual(content_response.content, b"video")

    def test_long_video_context_layers_summary_recent_and_goal_recall(self):
        asset = self.store.save_original(
            filename="long.mp4",
            content_type="video/mp4",
            modality="video",
            content=b"long-video",
            user_id="user-1",
            tenant_id="default",
            conv_id="conv-1",
        )
        context = VideoContext(
            media_id=asset["media_id"],
            source="long.mp4",
            duration_ms=12 * 60_000,
            summary="这是全局摘要",
            segments=(
                VideoSegment(start_ms=0, end_ms=60_000, transcript="开场讨论年度预算"),
                VideoSegment(start_ms=11 * 60_000, end_ms=12 * 60_000, transcript="最后确认行动项"),
            ),
        )
        extraction = self.store.record_extraction(
            media_id=asset["media_id"], pipeline="video", provider="fake", status="success", text="video"
        )
        self.store.save_video_context(context, extraction_id=extraction["extraction_id"])

        items = main._layered_video_context_items([asset["media_id"]], "预算")

        self.assertEqual(len(items), 1)
        self.assertIn("[全局摘要]", items[0]["content"])
        self.assertIn("[最近片段]", items[0]["content"])
        self.assertIn("最后确认行动项", items[0]["content"])
        self.assertIn("[目标相关召回]", items[0]["content"])
        self.assertIn("开场讨论年度预算", items[0]["content"])


if __name__ == "__main__":
    unittest.main()
