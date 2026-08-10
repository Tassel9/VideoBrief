"""Run the real VideoBrief media infrastructure with deterministic providers.

This gate exercises a real MP4, FFmpeg/ffprobe, RabbitMQ durable delivery,
Redis hot task state, MinIO originals/evidence frames, relational checkpoints,
and the unified VideoContext contract. Provider calls are deterministic so the
gate remains reproducible without sending media to an external model service.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageStat

from core.media_coordination import RedisMediaTaskCoordinator, media_digests, scoped_media_key
from core.redis_token_bucket import RedisTokenBucket
from core.video_context import LongVideoContextSelector, VideoContext
from core.video_evidence import VideoEvidenceValidator
from core.video_processing import FFmpegVideoCommandRunner, VideoContextProcessor
from storage.media_store import MediaStore
from storage.object_store import MinioObjectStore
from workers.video_worker import RabbitMQVideoTaskQueue, VideoWorker


@dataclass(frozen=True)
class _ProviderResult:
    text: str
    provider: str
    model: str
    confidence: float = 1.0

    @property
    def ok(self) -> bool:
        return bool(self.text)


class _DeterministicASR:
    async def transcribe(self, content: bytes, **kwargs: Any) -> _ProviderResult:
        filename = str(kwargs.get("filename") or "")
        text = (
            "会议开场，并进入预算审查。"
            if "00000" in filename
            else "团队确认后续行动计划和负责人。"
        )
        return _ProviderResult(text, "e2e-asr", "deterministic-audio-v1")


class _DeterministicOCR:
    async def extract_text(self, content: bytes, **kwargs: Any) -> _ProviderResult:
        return _ProviderResult(_visual_label(content), "e2e-ocr", "deterministic-frame-v1")


class _DeterministicCaption:
    async def caption(self, content: bytes, **kwargs: Any) -> _ProviderResult:
        label = _visual_label(content)
        return _ProviderResult(f"浅色演示画面：{label}", "e2e-caption", "deterministic-frame-v1")


def _visual_label(content: bytes) -> str:
    with Image.open(io.BytesIO(content)).convert("RGB") as image:
        red, green, blue = ImageStat.Stat(image.resize((1, 1))).mean
    if blue > green + 5:
        return "预算审查"
    if green > red + 5:
        return "行动计划"
    return "VideoBrief 开场"


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    video_path = Path(args.video).resolve()
    if not video_path.is_file():
        raise FileNotFoundError(video_path)

    run_id = uuid.uuid4().hex[:12]
    output_path = Path(args.output).resolve()
    run_root = output_path.parent / f"runtime-{run_id}"
    run_root.mkdir(parents=True, exist_ok=False)

    payload = video_path.read_bytes()
    digests = media_digests(payload)
    store = MediaStore(str(run_root / "media.sqlite3"), str(run_root / "media"))
    asset = store.save_original(
        filename=video_path.name,
        content_type="video/mp4",
        modality="video",
        content=payload,
        user_id="e2e-user",
        tenant_id="e2e-tenant",
        conv_id="e2e-conversation",
    )

    object_store = MinioObjectStore(
        endpoint=os.environ["E2E_MINIO_ENDPOINT"],
        access_key=os.environ["E2E_MINIO_ACCESS_KEY"],
        secret_key=os.environ["E2E_MINIO_SECRET_KEY"],
        bucket=os.getenv("E2E_MINIO_BUCKET", "videobrief-e2e"),
    )
    object_uri = await object_store.put_file(
        f"media/{asset['media_id']}/original.mp4",
        Path(asset["storage_path"]),
        content_type="video/mp4",
    )
    asset = store.set_media_object_uri(str(asset["media_id"]), object_uri) or asset

    coordinator = RedisMediaTaskCoordinator.from_url(
        os.environ["E2E_REDIS_URL"], namespace=f"videobrief:e2e:{run_id}"
    )
    coordination_key = scoped_media_key(
        tenant_id="e2e-tenant",
        user_id="e2e-user",
        md5=digests.md5,
        pipeline_version="video-context-v1",
    )
    owner = f"e2e-{run_id}"
    if not await coordinator.reserve(coordination_key, owner, ttl_seconds=120):
        raise RuntimeError("failed to reserve Redis media lock")

    task = store.create_media_task(
        media_id=str(asset["media_id"]),
        idempotency_key=f"e2e:{coordination_key}",
        max_attempts=2,
    )
    await coordinator.remember_task(coordination_key, str(task["task_id"]))
    await coordinator.release(coordination_key, owner)

    processor = VideoContextProcessor(
        runner=FFmpegVideoCommandRunner(command_timeout_seconds=60),
        asr_adapter=_DeterministicASR(),
        ocr_adapter=_DeterministicOCR(),
        caption_adapter=_DeterministicCaption(),
        frame_publisher=object_store.publish_frame,
        summary_builder=lambda _: "演示视频依次包含开场、预算审查和行动计划。",
        work_root=run_root / "work",
        segment_ms=6_000,
        scene_threshold=0.2,
        max_frame_interval_seconds=3.0,
        asr_concurrency=2,
        frame_concurrency=3,
    )
    queue = RabbitMQVideoTaskQueue(
        url=os.environ["E2E_RABBITMQ_URL"],
        queue_name=f"videobrief.e2e.{run_id}",
        dead_letter_queue=f"videobrief.e2e.{run_id}.dead",
        prefetch_count=1,
    )
    indexed_segments: list[dict[str, Any]] = []
    knowledge_base = None
    chroma_host = os.getenv("E2E_CHROMA_HOST", "").strip()
    if chroma_host:
        from mcp.document_knowledge_base import DocumentKnowledgeBase

        knowledge_base = DocumentKnowledgeBase(
            chroma_host=chroma_host,
            chroma_port=int(os.getenv("E2E_CHROMA_PORT", "8000")),
            chroma_path=str(run_root / "chroma-fallback"),
        )

    def indexer(_: dict[str, Any], extraction: dict[str, Any]) -> None:
        metadata = extraction.get("metadata")
        if not isinstance(metadata, dict):
            metadata = json.loads(str(extraction.get("metadata_json") or "{}"))
        context = metadata["video_context"]
        if knowledge_base is None:
            indexed_segments.extend(context.get("segments") or [])
            return
        indexed_segments.extend(knowledge_base.index_video_context(
            media_id=str(asset["media_id"]),
            extraction_id=str(extraction["extraction_id"]),
            doc_id=None,
            user_id="e2e-user",
            tenant_id="e2e-tenant",
            conv_id="e2e-conversation",
            pipeline=str(extraction.get("pipeline") or ""),
            provider=str(extraction.get("provider") or ""),
            model=str(extraction.get("model") or ""),
            filename=str(asset["filename"]),
            context=context,
            document_title="VideoBrief E2E",
        ))

    worker = VideoWorker(
        store=store,
        processor=processor,
        queue=queue,
        object_store=object_store,
        indexer=indexer,
        event_publisher=coordinator.publish_task,
        worker_id=f"e2e-worker-{run_id}",
    )
    await worker.start()
    worker_health: dict[str, Any] = {}
    try:
        await worker.enqueue(task, trace_id=f"e2e-trace-{run_id}")
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            current = store.get_media_task(str(task["task_id"]))
            if current and current["status"] in {"completed", "failed"}:
                break
            await asyncio.sleep(0.2)
        else:
            raise TimeoutError("video task did not settle before timeout")
        completed_attempt_count = int((store.get_media_task(str(task["task_id"])) or {}).get("attempt_count") or 0)
        await worker.enqueue(task, trace_id=f"e2e-duplicate-{run_id}")
        await asyncio.sleep(0.5)
        duplicate_attempt_count = int((store.get_media_task(str(task["task_id"])) or {}).get("attempt_count") or 0)
        if duplicate_attempt_count != completed_attempt_count:
            raise RuntimeError("duplicate RabbitMQ delivery repeated video processing")
        worker_health = await worker.health_check()
    finally:
        await worker.close()

    settled = store.get_media_task(str(task["task_id"]))
    context_row = store.get_latest_video_context(str(asset["media_id"]))
    hot_task = await coordinator.get_hot_task(str(task["task_id"]))
    object_health = await object_store.health_check()
    await coordinator.close()

    context = context_row["context"] if context_row else {}
    frame_refs = [
        evidence.get("frame_ref")
        for segment in context.get("segments") or []
        for evidence in segment.get("evidence") or []
    ]
    rag_results = []
    if knowledge_base is not None:
        rag_results = knowledge_base.search(
            "预算审查",
            top_k=5,
            min_score=-1.0,
            user_id="e2e-user",
            tenant_id="e2e-tenant",
            conv_id="e2e-conversation",
            allowed_media_ids=[str(asset["media_id"])],
        )
    selected_context = LongVideoContextSelector(
        recent_window_ms=6_000,
        recent_limit=1,
        recall_limit=2,
        total_limit=3,
    ).select(VideoContext.from_dict(context), "预算审查")
    evidence_items = [
        {
            "modality": "video",
            "media_id": asset["media_id"],
            "start_ms": segment["start_ms"],
            "end_ms": segment["end_ms"],
        }
        for segment in context.get("segments") or []
    ]
    evidence_validation = VideoEvidenceValidator().validate(
        "预算审查发生在 [00:04-00:06]，随后形成行动计划。",
        evidence_items,
    )
    playback_content = await object_store.get_bytes(str(asset["object_uri"]))
    token_bucket = RedisTokenBucket.from_url(
        os.environ["E2E_REDIS_URL"], namespace=f"videobrief:e2e:{run_id}:limits"
    )
    token_bucket_first = await token_bucket.consume(
        "e2e-tenant:rpm", capacity=2, amount=2, refill_period_seconds=60
    )
    token_bucket_second = await token_bucket.consume(
        "e2e-tenant:rpm", capacity=2, amount=1, refill_period_seconds=60
    )
    await token_bucket.client.aclose()
    report = {
        "run_id": run_id,
        "video": {
            "path": str(video_path),
            "size_bytes": len(payload),
            "sha256": digests.sha256,
            "md5": digests.md5,
        },
        "asset": {
            "media_id": asset["media_id"],
            "object_uri": asset["object_uri"],
        },
        "task": settled,
        "redis_hot_task": hot_task,
        "redis_token_bucket": {
            "initial_capacity_allowed": token_bucket_first,
            "over_capacity_allowed": token_bucket_second,
        },
        "worker_health": worker_health,
        "object_store_health": object_health,
        "video_context": context,
        "indexed_segment_count": len(indexed_segments),
        "rag_results": rag_results,
        "layered_context": {
            "prompt": selected_context.to_prompt_text(),
            "trace": selected_context.trace,
        },
        "evidence_validation": evidence_validation.to_dict(),
        "playback_roundtrip": {
            "size_bytes": len(playback_content),
            "sha256": hashlib.sha256(playback_content).hexdigest(),
        },
        "frame_refs": frame_refs,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if not settled or settled["status"] != "completed":
        raise RuntimeError(f"video task failed: {settled}")
    if len(context.get("segments") or []) < 2:
        raise RuntimeError("expected at least two timeline segments")
    if not frame_refs or not all(str(value).startswith("minio://") for value in frame_refs):
        raise RuntimeError("evidence frames were not persisted to MinIO")
    if not hot_task or hot_task.get("status") != "completed":
        raise RuntimeError("Redis hot task state did not reach completed")
    if knowledge_base is not None and not any(
        str(item.get("media_id") or item.get("metadata", {}).get("media_id") or "") == str(asset["media_id"])
        and item.get("start_ms", item.get("metadata", {}).get("start_ms")) is not None
        for item in rag_results
    ):
        raise RuntimeError("segment-level video RAG did not return timestamp evidence")
    if not selected_context.recalled_segments or selected_context.recalled_segments[0].start_ms != 0:
        raise RuntimeError("long-video goal recall did not select the budget segment")
    if not evidence_validation.valid:
        raise RuntimeError("timestamp evidence validation failed")
    if hashlib.sha256(playback_content).hexdigest() != digests.sha256:
        raise RuntimeError("MinIO playback round-trip changed the original media")
    if not token_bucket_first or token_bucket_second:
        raise RuntimeError("Redis token bucket did not enforce capacity atomically")
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--timeout", type=float, default=60.0)
    args = parser.parse_args()
    report = asyncio.run(_run(args))
    print(json.dumps({
        "run_id": report["run_id"],
        "task_status": report["task"]["status"],
        "timeline_segments": len(report["video_context"]["segments"]),
        "indexed_segments": report["indexed_segment_count"],
        "evidence_frames": len(report["frame_refs"]),
        "output": str(Path(args.output).resolve()),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
