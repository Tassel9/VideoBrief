from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import shutil
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Optional, Protocol

from core.video_processing import VideoContextProcessor
from storage.media_store import MediaStore
from storage.object_store import ObjectStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VideoTaskMessage:
    task_id: str
    media_id: str
    trace_id: str = ""

    def to_dict(self) -> Dict[str, str]:
        return {"task_id": self.task_id, "media_id": self.media_id, "trace_id": self.trace_id}

    @classmethod
    def from_dict(cls, value: Dict[str, Any]) -> "VideoTaskMessage":
        task_id = str(value.get("task_id") or "").strip()
        media_id = str(value.get("media_id") or "").strip()
        if not task_id or not media_id:
            raise ValueError("video task message requires task_id and media_id")
        return cls(task_id=task_id, media_id=media_id, trace_id=str(value.get("trace_id") or ""))


VideoTaskHandler = Callable[[VideoTaskMessage], Awaitable[None]]


class VideoTaskQueue(Protocol):
    async def start(self, handler: VideoTaskHandler) -> None:
        ...

    async def publish(self, message: VideoTaskMessage) -> None:
        ...

    async def close(self) -> None:
        ...


class InMemoryVideoTaskQueue:
    """Deterministic development/test queue; production uses RabbitMQ."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue[Optional[VideoTaskMessage]] = asyncio.Queue()
        self._handler: Optional[VideoTaskHandler] = None
        self._consumer: Optional[asyncio.Task] = None

    async def start(self, handler: VideoTaskHandler) -> None:
        if self._consumer and not self._consumer.done():
            return
        self._handler = handler
        self._consumer = asyncio.create_task(self._consume(), name="videobrief-video-memory-worker")

    async def publish(self, message: VideoTaskMessage) -> None:
        await self._queue.put(message)

    async def join(self) -> None:
        await self._queue.join()

    async def get_queue_length(self) -> int:
        return self._queue.qsize()

    async def close(self) -> None:
        if self._consumer and not self._consumer.done():
            await self._queue.put(None)
            await self._consumer
        self._consumer = None

    async def _consume(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                if item is None:
                    return
                if self._handler is None:
                    raise RuntimeError("video queue handler is not configured")
                await self._handler(item)
            finally:
                self._queue.task_done()


class RabbitMQVideoTaskQueue:
    def __init__(
        self,
        *,
        url: str,
        queue_name: str = "videobrief.video.jobs",
        dead_letter_queue: str = "videobrief.video.jobs.dead",
        prefetch_count: int = 2,
    ) -> None:
        self.url = url
        self.queue_name = queue_name
        self.dead_letter_queue = dead_letter_queue
        self.prefetch_count = max(int(prefetch_count), 1)
        self._connection: Any = None
        self._channel: Any = None
        self._queue: Any = None
        self._handler: Optional[VideoTaskHandler] = None

    async def start(self, handler: VideoTaskHandler) -> None:
        try:
            import aio_pika
        except ImportError as ex:  # pragma: no cover - integration dependency.
            raise RuntimeError("aio-pika is required for the RabbitMQ video queue") from ex
        self._handler = handler
        self._connection = await aio_pika.connect_robust(self.url)
        self._channel = await self._connection.channel(publisher_confirms=True)
        await self._channel.set_qos(prefetch_count=self.prefetch_count)
        dead_exchange = await self._channel.declare_exchange(
            f"{self.dead_letter_queue}.exchange",
            aio_pika.ExchangeType.DIRECT,
            durable=True,
        )
        dead_queue = await self._channel.declare_queue(self.dead_letter_queue, durable=True)
        await dead_queue.bind(dead_exchange, routing_key=self.dead_letter_queue)
        self._queue = await self._channel.declare_queue(
            self.queue_name,
            durable=True,
            arguments={
                "x-dead-letter-exchange": dead_exchange.name,
                "x-dead-letter-routing-key": self.dead_letter_queue,
            },
        )
        await self._queue.consume(self._consume, no_ack=False)

    async def publish(self, message: VideoTaskMessage) -> None:
        if self._channel is None:
            raise RuntimeError("RabbitMQ video queue is not started")
        import aio_pika

        body = json.dumps(message.to_dict(), ensure_ascii=False).encode("utf-8")
        await self._channel.default_exchange.publish(
            aio_pika.Message(
                body=body,
                content_type="application/json",
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                message_id=message.task_id,
                correlation_id=message.trace_id or None,
                headers={"media_id": message.media_id},
            ),
            routing_key=self.queue_name,
            mandatory=True,
        )

    async def close(self) -> None:
        if self._connection is not None:
            await self._connection.close()
        self._connection = None
        self._channel = None
        self._queue = None

    async def get_queue_length(self) -> int:
        if self._channel is None or self._connection is None or self._connection.is_closed:
            raise RuntimeError("RabbitMQ video queue is disconnected")
        queue = await self._channel.declare_queue(self.queue_name, passive=True)
        declaration = getattr(queue, "declaration_result", None)
        return int(getattr(declaration, "message_count", 0) or 0)

    async def _consume(self, incoming: Any) -> None:
        try:
            payload = json.loads(incoming.body.decode("utf-8"))
            message = VideoTaskMessage.from_dict(payload)
            if self._handler is None:
                raise RuntimeError("video queue handler is not configured")
            await self._handler(message)
        except (ValueError, json.JSONDecodeError) as ex:
            logger.error("Discarding malformed video task message: %s", ex)
            await incoming.reject(requeue=False)
            return
        except Exception:
            logger.exception("Video task delivery failed before durable task state was settled")
            await incoming.nack(requeue=False)
            return
        await incoming.ack()


Indexer = Callable[[Dict[str, Any], Dict[str, Any]], Any]
EventPublisher = Callable[[Dict[str, Any]], Any]


class VideoWorker:
    def __init__(
        self,
        *,
        store: MediaStore,
        processor: VideoContextProcessor,
        queue: VideoTaskQueue,
        object_store: Optional[ObjectStore] = None,
        indexer: Optional[Indexer] = None,
        event_publisher: Optional[EventPublisher] = None,
        worker_id: Optional[str] = None,
    ) -> None:
        self.store = store
        self.processor = processor
        self.queue = queue
        self.object_store = object_store
        self.indexer = indexer
        self.event_publisher = event_publisher
        self.worker_id = worker_id or f"video-worker-{uuid.uuid4().hex[:10]}"

    async def start(self) -> None:
        await self.queue.start(self.handle)

    async def close(self) -> None:
        await self.queue.close()

    async def get_queue_length(self) -> int:
        getter = getattr(self.queue, "get_queue_length", None)
        return int(await getter()) if getter is not None else 0

    async def health_check(self) -> Dict[str, Any]:
        queue_length = await self.get_queue_length()
        runner = getattr(self.processor, "runner", None)
        ffmpeg = getattr(runner, "ffmpeg_path", "")
        ffprobe = getattr(runner, "ffprobe_path", "")
        ffmpeg_ready = _command_available(ffmpeg) if ffmpeg else False
        ffprobe_ready = _command_available(ffprobe) if ffprobe else False
        providers = {
            name: type(getattr(self.processor, name, None)).__name__
            for name in ("asr_adapter", "ocr_adapter", "caption_adapter")
        }
        return {
            "status": "healthy" if ffmpeg_ready and ffprobe_ready else "degraded",
            "queue": type(self.queue).__name__,
            "queue_length": queue_length,
            "ffmpeg": ffmpeg_ready,
            "ffprobe": ffprobe_ready,
            "providers": providers,
        }

    async def enqueue(self, task: Dict[str, Any], *, trace_id: str = "") -> None:
        await self.queue.publish(
            VideoTaskMessage(
                task_id=str(task["task_id"]),
                media_id=str(task["media_id"]),
                trace_id=trace_id,
            )
        )

    async def handle(self, message: VideoTaskMessage) -> None:
        task = self.store.claim_media_task(message.task_id, worker_id=self.worker_id)
        if task is None:
            # A duplicate durable delivery after completion/retry settlement is safe.
            return
        asset = self.store.get_media_asset(message.media_id)
        if asset is None:
            self.store.update_media_task(
                message.task_id,
                status="failed",
                stage="failed",
                progress=1.0,
                error="media asset does not exist",
            )
            return

        checkpoint = task.get("checkpoint") if isinstance(task.get("checkpoint"), dict) else {}
        checkpoint_extraction_id = str(checkpoint.get("extraction_id") or "")
        checkpoint_context_id = str(checkpoint.get("context_id") or "")
        if checkpoint_extraction_id and checkpoint_context_id:
            extraction = self.store.get_extraction(checkpoint_extraction_id)
            context = self.store.get_video_context(checkpoint_context_id)
            if extraction is not None and context is not None:
                try:
                    await self._finish_indexing(
                        message=message,
                        asset=asset,
                        extraction=extraction,
                        context_id=checkpoint_context_id,
                    )
                except Exception as ex:
                    logger.exception("Video task checkpoint resume failed task_id=%s", message.task_id)
                    settled = self.store.retry_media_task(message.task_id, error=str(ex))
                    await self._publish_event(settled or {})
                    if settled and settled.get("status") == "retrying":
                        await self.queue.publish(message)
                return

        try:
            await self._stage(message.task_id, "probing", 0.05, {"trace_id": message.trace_id})
            await self._stage(
                message.task_id,
                "multimodal",
                0.15,
                {"parallel_branches": ["asr", "keyframe_ocr_caption"], "trace_id": message.trace_id},
            )
            local_path = _asset_path(asset)
            if local_path is not None:
                result = await self.processor.process_file(
                    media_id=message.media_id,
                    video_path=local_path,
                    source_name=str(asset.get("filename") or "video"),
                )
            else:
                object_uri = str(asset.get("object_uri") or "")
                if self.object_store is None or not object_uri:
                    raise FileNotFoundError("persisted media original is unavailable")
                content = await self.object_store.get_bytes(object_uri)
                result = await self.processor.process_bytes(
                    media_id=message.media_id,
                    filename=str(asset.get("filename") or "video.mp4"),
                    content=content,
                )
            await self._stage(
                message.task_id,
                "merging",
                0.65,
                {"video_context": result.context.to_dict(), "telemetry": result.telemetry},
            )
            extraction = self.store.record_extraction(
                media_id=message.media_id,
                pipeline="audio_asr_frame_ocr_caption",
                provider="composite_video",
                status="success",
                text=result.text,
                metadata={
                    "video_context": result.context.to_dict(),
                    "warnings": list(result.warnings),
                    "telemetry": result.telemetry,
                    "trace_id": message.trace_id,
                },
            )
            context_row = self.store.save_video_context(
                result.context,
                extraction_id=str(extraction["extraction_id"]),
            )
            await self._finish_indexing(
                message=message,
                asset=asset,
                extraction=extraction,
                context_id=str(context_row["context_id"]),
            )
        except Exception as ex:
            logger.exception("Video task failed task_id=%s media_id=%s", message.task_id, message.media_id)
            settled = self.store.retry_media_task(message.task_id, error=str(ex))
            await self._publish_event(settled or {})
            if settled and settled.get("status") == "retrying":
                await self.queue.publish(message)

    async def _finish_indexing(
        self,
        *,
        message: VideoTaskMessage,
        asset: Dict[str, Any],
        extraction: Dict[str, Any],
        context_id: str,
    ) -> None:
        checkpoint = {
            "context_id": context_id,
            "extraction_id": extraction["extraction_id"],
            "trace_id": message.trace_id,
        }
        await self._stage(message.task_id, "indexing", 0.8, checkpoint)
        if self.indexer is not None:
            await _maybe_await(self.indexer(asset, extraction))
        completed = self.store.update_media_task(
            message.task_id,
            status="completed",
            stage="completed",
            progress=1.0,
            checkpoint=checkpoint,
            result_extraction_id=str(extraction["extraction_id"]),
            error="",
            worker_id=self.worker_id,
        )
        await self._publish_event(completed or {})

    async def _stage(
        self,
        task_id: str,
        stage: str,
        progress: float,
        checkpoint: Dict[str, Any],
    ) -> None:
        task = self.store.update_media_task(
            task_id,
            status="processing",
            stage=stage,
            progress=progress,
            checkpoint=checkpoint,
            worker_id=self.worker_id,
        )
        await self._publish_event(task or {})

    async def _publish_event(self, task: Dict[str, Any]) -> None:
        if self.event_publisher is not None and task:
            await _maybe_await(self.event_publisher(task))


def video_task_queue_from_env() -> VideoTaskQueue:
    backend = os.getenv("VIDEO_QUEUE_BACKEND", "memory").strip().lower()
    if backend == "rabbitmq":
        return RabbitMQVideoTaskQueue(
            url=os.getenv("RABBITMQ_URL", "amqp://guest:guest@rabbitmq:5672/"),
            queue_name=os.getenv("VIDEO_QUEUE_NAME", "videobrief.video.jobs"),
            dead_letter_queue=os.getenv("VIDEO_DEAD_LETTER_QUEUE", "videobrief.video.jobs.dead"),
            prefetch_count=int(os.getenv("VIDEO_WORKER_PREFETCH", "2")),
        )
    if backend != "memory":
        raise ValueError("VIDEO_QUEUE_BACKEND must be memory or rabbitmq")
    if os.getenv("DOCFLOW_ENV", "development").lower() in {"prod", "production"}:
        raise RuntimeError("production video processing requires VIDEO_QUEUE_BACKEND=rabbitmq")
    return InMemoryVideoTaskQueue()


def _asset_path(asset: Dict[str, Any]):
    from pathlib import Path

    path = Path(str(asset.get("storage_path") or ""))
    return path if path.is_file() else None


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _command_available(value: str) -> bool:
    path = str(value or "").strip()
    return bool(path and (shutil.which(path) or os.path.isfile(path)))
