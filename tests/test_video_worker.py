from pathlib import Path

import pytest

from core.video_context import VideoContext, VideoSegment
from core.video_processing import VideoProcessingResult
from storage.media_store import MediaStore
from workers.video_worker import InMemoryVideoTaskQueue, VideoWorker


class FakeProcessor:
    def __init__(self, *, fail_count=0):
        self.fail_count = fail_count
        self.calls = 0

    async def process_file(self, *, media_id, video_path, source_name, user_goal=""):
        self.calls += 1
        if self.calls <= self.fail_count:
            raise RuntimeError("temporary video provider failure")
        return VideoProcessingResult(
            context=VideoContext(
                media_id=media_id,
                source=source_name,
                duration_ms=60_000,
                segments=(VideoSegment(0, 60_000, transcript="视频转写"),),
                summary="视频摘要",
            ),
            telemetry={"fake": True},
        )


def _store_and_task(tmp_path, *, max_attempts=3):
    store = MediaStore(str(tmp_path / "db.sqlite3"), str(tmp_path / "media"))
    asset = store.save_original(
        filename="course.mp4",
        content_type="video/mp4",
        modality="video",
        content=b"video",
        user_id="alice",
        tenant_id="tenant-a",
        conv_id="conv-1",
    )
    task = store.create_media_task(
        media_id=asset["media_id"],
        idempotency_key=f"tenant-a:alice:{asset['digest']}:v1",
        max_attempts=max_attempts,
    )
    return store, asset, task


@pytest.mark.asyncio
async def test_video_worker_completes_extraction_context_and_indexing(tmp_path):
    store, asset, task = _store_and_task(tmp_path)
    queue = InMemoryVideoTaskQueue()
    indexed = []
    worker = VideoWorker(
        store=store,
        processor=FakeProcessor(),
        queue=queue,
        indexer=lambda current_asset, extraction: indexed.append(
            (current_asset["media_id"], extraction["extraction_id"])
        ),
        worker_id="worker-test",
    )
    await worker.start()
    try:
        await worker.enqueue(task, trace_id="trace-1")
        await queue.join()
    finally:
        await worker.close()

    completed = store.get_media_task(task["task_id"])
    assert completed["status"] == "completed"
    assert completed["stage"] == "completed"
    assert completed["progress"] == 1.0
    assert completed["checkpoint"]["trace_id"] == "trace-1"
    assert store.list_media_extractions(asset["media_id"])[0]["status"] == "success"
    assert store.get_latest_video_context(asset["media_id"])["context"]["summary"] == "视频摘要"
    assert indexed and indexed[0][0] == asset["media_id"]


@pytest.mark.asyncio
async def test_video_worker_health_exposes_queue_and_dependency_status(tmp_path):
    store, _, _ = _store_and_task(tmp_path)
    worker = VideoWorker(
        store=store,
        processor=FakeProcessor(),
        queue=InMemoryVideoTaskQueue(),
        worker_id="worker-test",
    )
    await worker.start()
    try:
        health = await worker.health_check()
    finally:
        await worker.close()

    assert health["queue"] == "InMemoryVideoTaskQueue"
    assert health["queue_length"] == 0
    assert health["status"] == "degraded"


@pytest.mark.asyncio
async def test_video_worker_retries_transient_failure_and_claims_each_attempt_once(tmp_path):
    store, asset, task = _store_and_task(tmp_path, max_attempts=2)
    queue = InMemoryVideoTaskQueue()
    processor = FakeProcessor(fail_count=1)
    worker = VideoWorker(store=store, processor=processor, queue=queue, worker_id="worker-test")
    await worker.start()
    try:
        await worker.enqueue(task)
        await queue.join()
        # A duplicate durable delivery after completion must not repeat processing.
        await worker.enqueue(task)
        await queue.join()
    finally:
        await worker.close()

    completed = store.get_media_task(task["task_id"])
    assert completed["status"] == "completed"
    assert completed["attempt_count"] == 2
    assert processor.calls == 2


@pytest.mark.asyncio
async def test_video_worker_resumes_indexing_checkpoint_without_reprocessing_video(tmp_path):
    store, asset, task = _store_and_task(tmp_path, max_attempts=2)
    queue = InMemoryVideoTaskQueue()
    processor = FakeProcessor()
    index_calls = []

    def flaky_indexer(current_asset, extraction):
        index_calls.append((current_asset["media_id"], extraction["extraction_id"]))
        if len(index_calls) == 1:
            raise RuntimeError("temporary vector index failure")

    worker = VideoWorker(
        store=store,
        processor=processor,
        queue=queue,
        indexer=flaky_indexer,
        worker_id="worker-test",
    )
    await worker.start()
    try:
        await worker.enqueue(task, trace_id="trace-checkpoint")
        await queue.join()
    finally:
        await worker.close()

    completed = store.get_media_task(task["task_id"])
    assert completed["status"] == "completed"
    assert completed["attempt_count"] == 2
    assert completed["checkpoint"]["trace_id"] == "trace-checkpoint"
    assert processor.calls == 1
    assert len(index_calls) == 2
    assert len(store.list_media_extractions(asset["media_id"])) == 1


@pytest.mark.asyncio
async def test_video_worker_exhausts_retry_budget(tmp_path):
    store, asset, task = _store_and_task(tmp_path, max_attempts=2)
    queue = InMemoryVideoTaskQueue()
    processor = FakeProcessor(fail_count=10)
    worker = VideoWorker(store=store, processor=processor, queue=queue, worker_id="worker-test")
    await worker.start()
    try:
        await worker.enqueue(task)
        await queue.join()
    finally:
        await worker.close()

    failed = store.get_media_task(task["task_id"])
    assert failed["status"] == "failed"
    assert failed["stage"] == "failed"
    assert failed["attempt_count"] == 2
    assert "temporary video provider failure" in failed["error"]
