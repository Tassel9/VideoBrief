from __future__ import annotations

import json
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path

from storage.media_store import MediaStore
from core.video_context import FrameEvidence, VideoContext, VideoSegment


class MediaStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db_path = root / "docflow.sqlite3"
        self.media_root = root / "media"
        self.store = MediaStore(db_path=str(self.db_path), media_root=str(self.media_root))

    def tearDown(self):
        self.tmp.cleanup()

    def test_media_tables_and_indexes_are_initialized(self):
        conn = sqlite3.connect(self.db_path)
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                ).fetchall()
            }
            foreign_keys = conn.execute("PRAGMA foreign_key_list(media_extractions)").fetchall()
        finally:
            conn.close()

        self.assertIn("media_assets", tables)
        self.assertIn("media_extractions", tables)
        self.assertIn("media_tasks", tables)
        self.assertIn("video_contexts", tables)
        self.assertIn("video_segments", tables)
        self.assertIn("idx_media_assets_digest", indexes)
        self.assertIn("idx_media_assets_doc_user", indexes)
        self.assertIn("idx_media_session_links_scope", indexes)
        self.assertIn("idx_media_extractions_media_created", indexes)
        self.assertIn("idx_media_tasks_status_updated", indexes)
        self.assertIn("idx_video_segments_media_timeline", indexes)
        self.assertEqual(foreign_keys[0][2], "media_assets")

    def test_original_media_file_uses_safe_storage_path_and_asset_is_readable(self):
        asset = self.store.save_original(
            filename="../unsafe invoice 01.PNG",
            content_type="image/png",
            modality="image",
            content=b"image-bytes",
            doc_id="doc-1",
            user_id="user-1",
            tenant_id="default",
            conv_id="conv-1",
        )

        storage_path = Path(asset["storage_path"])
        self.assertEqual(storage_path.parent, self.media_root / asset["media_id"])
        self.assertEqual(storage_path.name, "original.png")
        self.assertEqual(storage_path.read_bytes(), b"image-bytes")
        self.assertEqual(asset["filename"], "../unsafe invoice 01.PNG")
        self.assertEqual(asset["content_type"], "image/png")
        self.assertEqual(asset["modality"], "image")
        self.assertEqual(asset["doc_id"], "doc-1")
        self.assertEqual(asset["user_id"], "user-1")
        self.assertEqual(asset["tenant_id"], "default")
        self.assertEqual(asset["conv_id"], "")
        self.assertEqual(
            self.store.list_session_media_ids(user_id="user-1", tenant_id="default", conv_id="conv-1"),
            [asset["media_id"]],
        )

    def test_streamed_original_is_copied_without_changing_stream_position(self):
        stream = io.BytesIO(b"large-video-placeholder")
        stream.seek(5)
        asset = self.store.save_original_stream(
            filename="demo.mp4",
            content_type="video/mp4",
            modality="video",
            stream=stream,
            size_bytes=len(b"large-video-placeholder"),
            digest="digest",
            user_id="user-1",
            tenant_id="default",
            conv_id="conv-1",
        )
        self.assertEqual(Path(asset["storage_path"]).read_bytes(), b"large-video-placeholder")
        self.assertEqual(stream.tell(), 5)
        self.assertTrue(
            self.store.has_media_access(
                asset["media_id"],
                user_id="user-1",
                tenant_id="default",
                conv_id="conv-1",
                require_session_link=True,
            )
        )
        self.assertFalse(
            self.store.has_media_access(
                asset["media_id"],
                user_id="user-1",
                tenant_id="default",
                conv_id="conv-2",
                require_session_link=True,
            )
        )
        self.assertEqual(self.store.get_media_asset(asset["media_id"]), asset)

    def test_media_extractions_are_written_and_read_for_all_audit_statuses(self):
        asset = self.store.save_original(
            filename="meeting.wav",
            content_type="audio/wav",
            modality="audio",
            content=b"audio",
        )

        for status in ["success", "failed", "unavailable", "skipped"]:
            self.store.record_extraction(
                media_id=asset["media_id"],
                pipeline="asr",
                provider="fake",
                model="fake-model",
                status=status,
                text="transcript" if status == "success" else "",
                metadata={"children": [{"status": status}]},
                error="" if status == "success" else f"{status} error",
                extraction_id=f"ext-{status}",
            )

        rows = self.store.list_media_extractions(asset["media_id"])
        statuses = {row["status"] for row in rows}
        self.assertEqual(statuses, {"success", "failed", "unavailable", "skipped"})
        failed = next(row for row in rows if row["status"] == "failed")
        self.assertEqual(failed["error"], "failed error")
        self.assertEqual(json.loads(failed["metadata_json"])["children"][0]["status"], "failed")

    def test_media_task_idempotency_claim_progress_retry_and_completion(self):
        asset = self.store.save_original(
            filename="course.mp4",
            content_type="video/mp4",
            modality="video",
            content=b"video",
        )
        first = self.store.create_media_task(
            media_id=asset["media_id"],
            idempotency_key="tenant:user:digest:video-context-v1",
            max_attempts=2,
        )
        duplicate = self.store.create_media_task(
            media_id=asset["media_id"],
            idempotency_key="tenant:user:digest:video-context-v1",
            max_attempts=2,
        )
        self.assertEqual(first["task_id"], duplicate["task_id"])
        self.assertEqual(first["status"], "queued")

        claimed = self.store.claim_media_task(first["task_id"], worker_id="worker-1")
        self.assertEqual(claimed["status"], "processing")
        self.assertEqual(claimed["stage"], "probing")
        self.assertEqual(claimed["attempt_count"], 1)
        self.assertIsNone(self.store.claim_media_task(first["task_id"], worker_id="worker-2"))

        updated = self.store.update_media_task(
            first["task_id"],
            stage="merging",
            progress=0.65,
            checkpoint={"asr": "completed", "frames": "completed"},
        )
        self.assertEqual(updated["progress"], 0.65)
        self.assertEqual(updated["checkpoint"]["asr"], "completed")

        retry = self.store.retry_media_task(first["task_id"], error="temporary provider failure")
        self.assertEqual(retry["status"], "retrying")
        second_claim = self.store.claim_media_task(first["task_id"], worker_id="worker-2")
        self.assertEqual(second_claim["attempt_count"], 2)
        failed = self.store.retry_media_task(first["task_id"], error="still failing")
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["stage"], "failed")

    def test_video_context_and_segments_are_persisted_as_recovery_source(self):
        asset = self.store.save_original(
            filename="course.mp4",
            content_type="video/mp4",
            modality="video",
            content=b"video",
        )
        extraction = self.store.record_extraction(
            media_id=asset["media_id"],
            pipeline="audio_asr_frame_ocr_caption",
            provider="composite_video",
            status="success",
            text="timeline",
        )
        context = VideoContext(
            media_id=asset["media_id"],
            source="course.mp4",
            duration_ms=120_000,
            summary="课程摘要",
            segments=(
                VideoSegment(
                    0,
                    60_000,
                    transcript="第一段",
                    ocr_texts=("标题",),
                    frame_refs=("frame-1.jpg",),
                    evidence=(FrameEvidence(1_000, "frame-1.jpg", ocr_text="标题"),),
                ),
                VideoSegment(60_000, 120_000, transcript="第二段"),
            ),
        )

        saved = self.store.save_video_context(context, extraction_id=extraction["extraction_id"])

        self.assertEqual(saved["media_id"], asset["media_id"])
        self.assertEqual(saved["context"]["summary"], "课程摘要")
        latest = self.store.get_latest_video_context(asset["media_id"])
        self.assertEqual(latest["context_id"], saved["context_id"])
        segments = self.store.list_video_segments(saved["context_id"])
        self.assertEqual(len(segments), 2)
        self.assertEqual(segments[0]["start_ms"], 0)
        self.assertEqual(segments[0]["ocr_texts"], ["标题"])
        self.assertEqual(segments[0]["evidence"][0]["timestamp_ms"], 1000)

    def test_media_listing_is_scoped_and_contains_latest_task_and_extraction(self):
        first = self.store.save_original(
            filename="one.mp4",
            content_type="video/mp4",
            modality="video",
            content=b"one",
            user_id="alice",
            tenant_id="tenant-a",
            conv_id="conv-1",
        )
        self.store.save_original(
            filename="other.mp4",
            content_type="video/mp4",
            modality="video",
            content=b"other",
            user_id="bob",
            tenant_id="tenant-a",
            conv_id="conv-1",
        )
        self.store.record_extraction(
            media_id=first["media_id"],
            pipeline="video",
            provider="fake",
            status="success",
            text="content",
        )
        self.store.create_media_task(media_id=first["media_id"], idempotency_key="one")

        rows = self.store.list_media_assets(
            user_id="alice",
            tenant_id="tenant-a",
            conv_id="conv-1",
            modality="video",
        )

        self.assertEqual([row["media_id"] for row in rows], [first["media_id"]])
        self.assertEqual(rows[0]["latest_extraction"]["status"], "success")
        self.assertEqual(rows[0]["latest_task"]["status"], "queued")

    def test_find_media_by_digest_is_tenant_and_user_scoped(self):
        asset = self.store.save_original(
            filename="same.mp4",
            content_type="video/mp4",
            modality="video",
            content=b"same-content",
            user_id="alice",
            tenant_id="tenant-a",
        )

        self.assertEqual(
            self.store.find_media_by_digest(
                asset["digest"], user_id="alice", tenant_id="tenant-a", modality="video"
            )["media_id"],
            asset["media_id"],
        )
        self.assertIsNone(
            self.store.find_media_by_digest(
                asset["digest"], user_id="bob", tenant_id="tenant-a", modality="video"
            )
        )


if __name__ == "__main__":
    unittest.main()
