from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import redis.asyncio as redis_async
from redis.exceptions import ResponseError

from core.document_text_extractor import DocumentParseError, ParsedDocument, extract_document_async
from mcp.document_knowledge_base import DocumentKnowledgeBase
from mcp.document_skills import DocumentSkillService
from storage.document_store import DocumentStore

logger = logging.getLogger(__name__)


class DocumentWorker:
    """Redis Stream worker for asynchronous document ingestion."""

    def __init__(
        self,
        *,
        redis_url: str,
        store: DocumentStore,
        knowledge_base: DocumentKnowledgeBase,
        skill_service: DocumentSkillService,
        stream: str = "docflow:jobs",
        dead_stream: str = "docflow:jobs:dead",
        group: str = "docflow-workers",
        consumer: Optional[str] = None,
        max_attempts: int = 3,
        ocr_adapter: Optional[Any] = None,
    ):
        self._redis = redis_async.from_url(redis_url, decode_responses=True)
        self._store = store
        self._kb = knowledge_base
        self._skills = skill_service
        self._stream = stream
        self._dead_stream = dead_stream
        self._group = group
        self._consumer = consumer or f"worker-{uuid.uuid4().hex[:8]}"
        self._max_attempts = max_attempts
        self._ocr_adapter = ocr_adapter
        self._active = False
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        await self._ensure_group()
        if self._active:
            return
        self._active = True
        self._task = asyncio.create_task(self._loop())
        logger.info("Document worker started")

    async def stop(self) -> None:
        self._active = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        # 清理 Redis Consumer Group 中的当前消费者，避免僵尸消费者累积
        try:
            await self._redis.xgroup_delconsumer(self._stream, self._group, self._consumer)
            logger.info("Redis consumer cleaned up: %s", self._consumer)
        except Exception:
            pass
        await self._redis.aclose()
        logger.info("Document worker stopped")

    @staticmethod
    def _sanitize_error(error: str, failed_stage: str) -> str:
        """脱敏 ChromaDB / 系统级内部错误 → 用户友好提示。

        原始错误（如 "您必须提供一个嵌入函数来计算嵌入"）
        对终端用户毫无意义，需要转换为可操作的提示。
        """
        error_lower = error.lower()

        # ChromaDB 嵌入函数缺失
        if "embedding" in error_lower and ("function" in error_lower or "嵌入" in error):
            return "文档向量化服务暂未就绪，请稍后重试或联系管理员检查 Embedding 模型配置。"

        # ChromaDB 连接失败
        if "connection" in error_lower or "connect" in error_lower or "refused" in error_lower:
            return "向量数据库连接失败，请确认 ChromaDB 服务是否正常运行。"

        # 内存不足 / 模型加载失败
        if "memory" in error_lower or "cuda" in error_lower or "out of" in error_lower:
            return "服务器资源不足，文档处理暂停。请稍后重试。"

        # 空文档
        if "empty" in error_lower or "no text" in error_lower:
            return "文档内容为空，请检查文件是否包含可读文本。"

        # 不支持的格式
        if "unsupported" in error_lower or "format" in error_lower:
            return "文档格式暂不支持，请转换为 DOCX/PDF/TXT 格式后重试。"

        # 通用降级：保留原始错误但限制长度
        if len(error) > 200:
            return error[:197] + "..."

        return error

    async def enqueue_ingest(self, *, doc_id: str, task_id: str) -> str:
        logger.info("document.enqueue.start doc_id=%s task_id=%s stream=%s", doc_id, task_id, self._stream)
        stream_id = await self._redis.xadd(
            self._stream,
            {"type": "ingest", "doc_id": doc_id, "task_id": task_id},
        )
        logger.info("document.enqueue.done doc_id=%s task_id=%s stream_id=%s", doc_id, task_id, stream_id)
        return stream_id

    async def _ensure_group(self) -> None:
        try:
            await self._redis.xgroup_create(self._stream, self._group, id="0", mkstream=True)
        except ResponseError as ex:
            if "BUSYGROUP" not in str(ex):
                raise

    async def _loop(self) -> None:
        while self._active:
            try:
                messages = await self._redis.xreadgroup(
                    self._group,
                    self._consumer,
                    streams={self._stream: ">"},
                    count=1,
                    block=1000,
                )
                if not messages:
                    continue
                for _, entries in messages:
                    for message_id, fields in entries:
                        await self._handle_message(message_id, fields)
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                logger.error(f"Document worker loop error: {ex}")
                await asyncio.sleep(1)

    async def _handle_message(self, message_id: str, fields: Dict[str, Any]) -> None:
        task_id = str(fields.get("task_id", ""))
        doc_id = str(fields.get("doc_id", ""))
        logger.info(
            "document.worker.message_received message_id=%s type=%s doc_id=%s task_id=%s",
            message_id,
            fields.get("type"),
            doc_id,
            task_id,
        )
        try:
            if fields.get("type") != "ingest":
                raise ValueError(f"Unsupported job type: {fields.get('type')}")
            await self._process_ingest(doc_id=doc_id, task_id=task_id)
            logger.info(
                "document.worker.message_done message_id=%s doc_id=%s task_id=%s",
                message_id,
                doc_id,
                task_id,
            )
            await self._redis.xack(self._stream, self._group, message_id)
        except Exception as ex:
            logger.error(f"Document job failed: doc={doc_id} task={task_id} error={ex}")
            await self._retry_or_fail(message_id, doc_id, task_id, ex)

    async def _process_ingest(self, *, doc_id: str, task_id: str) -> None:
        doc = self._store.get_document(doc_id)
        if not doc:
            raise ValueError(f"Document not found: {doc_id}")

        logger.info(
            "document.worker.ingest_start doc_id=%s task_id=%s file_type=%s file_path=%s",
            doc_id,
            task_id,
            doc.get("file_type"),
            doc.get("file_path"),
        )
        self._store.update_task(
            task_id, status="running", progress=10, failed_stage=None, error_message=None, error_code=None,
        )
        self._store.update_document(
            doc_id, status="parsing", failed_stage=None, error_message=None, error_code=None,
        )

        self._store.update_task(task_id, failed_stage="parser")
        parsed_document = await self._read_document(doc)
        text = parsed_document.text
        logger.info(
            "document.worker.parser_done doc_id=%s task_id=%s chars=%s",
            doc_id,
            task_id,
            len(text),
        )
        self._store.update_task(task_id, failed_stage="content_validation")
        if not text.strip():
            raise DocumentParseError("DOCUMENT_EMPTY", "Document content is empty")

        if str(doc.get("file_type") or "").lower() == "xlsx":
            self._persist_workbook_artifact(doc, parsed_document)

        self._store.update_task(task_id, progress=35)
        self._store.update_document(doc_id, status="indexing")
        self._store.update_task(task_id, failed_stage="index")
        logger.info("document.worker.index_start doc_id=%s task_id=%s", doc_id, task_id)

        import os as _os
        structured = len(parsed_document.blocks) > 1 or str(doc["file_type"]).lower() in {
            "pdf", "docx", "pptx", "xlsx",
        }
        if structured:
            chunks = self._kb.index_parsed_document(
                doc_id=doc_id,
                title=str(doc["title"]),
                file_type=str(doc["file_type"]),
                parsed_document=parsed_document,
                user_id=str(doc.get("user_id") or "legacy"),
                tenant_id=str(doc.get("tenant_id") or "default"),
                conv_id="",
            )
        elif _os.getenv("SENTENCE_WINDOW_INDEXING_ENABLED", "0") == "1":
            chunks = await self._kb.index_document_sentence_window(
                doc_id=doc_id,
                title=str(doc["title"]),
                file_type=str(doc["file_type"]),
                text=text,
                user_id=str(doc.get("user_id") or "legacy"),
                tenant_id=str(doc.get("tenant_id") or "default"),
                conv_id="",
            )
        else:
            chunks = self._kb.index_document(
                doc_id=doc_id,
                title=str(doc["title"]),
                file_type=str(doc["file_type"]),
                text=text,
                user_id=str(doc.get("user_id") or "legacy"),
                tenant_id=str(doc.get("tenant_id") or "default"),
                conv_id="",
            )
        logger.info(
            "document.worker.chunker_done doc_id=%s task_id=%s chunks=%s",
            doc_id,
            task_id,
            len(chunks),
        )
        refresh_hybrid_index = getattr(self._skills, "refresh_hybrid_index", None)
        if callable(refresh_hybrid_index):
            refresh_hybrid_index()
        self._store.update_task(task_id, failed_stage="chunk_persist")
        self._store.add_chunks(doc_id, chunks)
        self._store.update_document(doc_id, chunk_count=len(chunks))
        logger.info("document.worker.chunks_persisted doc_id=%s task_id=%s chunks=%s", doc_id, task_id, len(chunks))

        sag_indexed = await self._publish_document_to_sag(doc)

        self._store.update_task(task_id, progress=70)
        self._store.update_task(task_id, failed_stage="post_process")
        summary, keywords = {}, {}
        try:
            summary = await self._skills.summarize_handler({"doc_id": doc_id}, None)
            keywords = await self._skills.keywords_handler({"doc_id": doc_id}, None)
        except Exception as ex:
            logger.warning(f"Document post-processing failed, continuing with index only: {ex}")

        self._store.update_document(
            doc_id,
            status="ready",
            summary=summary.get("summary") if isinstance(summary, dict) else None,
            keywords_json=json.dumps(keywords, ensure_ascii=False) if keywords else None,
            failed_stage=None,
            error_message=None,
            error_code=None,
        )
        self._store.update_task(
            task_id,
            status="success",
            progress=100,
            result_json={
                "chunks": len(chunks),
                "summary_ready": bool(summary),
                "keywords_ready": bool(keywords),
                "parser": parsed_document.parser_name,
                "parser_version": parsed_document.parser_version,
                "parser_warnings": list(parsed_document.warnings),
                "sag_indexed": sag_indexed,
            },
            failed_stage=None,
            error_message=None,
            error_code=None,
        )
        logger.info("document.worker.ingest_done doc_id=%s task_id=%s chunks=%s", doc_id, task_id, len(chunks))

    async def _publish_document_to_sag(self, doc: Dict[str, Any]) -> bool:
        """Publish exact canonical chunks; shadow failures remain rollback-safe."""
        sag_client = getattr(self._skills, "_sag_retrieval", None)
        config = getattr(sag_client, "config", None)
        if sag_client is None or getattr(config, "mode", "disabled") == "disabled":
            return False
        export = getattr(self._kb, "get_document_chunks_for_sag", None)
        if not callable(export):
            logger.warning("SAG indexing skipped: knowledge base cannot export canonical chunks")
            return False
        chunks = export(
            doc_id=str(doc["id"]),
            tenant_id=str(doc.get("tenant_id") or "default"),
            user_id=str(doc.get("user_id") or "legacy"),
        )
        if not chunks:
            logger.warning("SAG indexing skipped: no canonical chunks for doc_id=%s", doc.get("id"))
            return False
        try:
            result = await sag_client.index_document(
                tenant_id=str(doc.get("tenant_id") or "default"),
                user_id=str(doc.get("user_id") or "legacy"),
                doc_id=str(doc["id"]),
                title=str(doc.get("title") or doc["id"]),
                file_type=str(doc.get("file_type") or ""),
                chunks=chunks,
            )
            return int(result.get("chunk_count") or 0) == len(chunks)
        except Exception:
            required = os.getenv("SAG_RAG_INDEX_REQUIRED", "0").strip().lower() in {
                "1", "true", "yes", "on",
            }
            logger.warning(
                "SAG document indexing failed doc_id=%s required=%s",
                doc.get("id"),
                required,
                exc_info=True,
            )
            if required:
                raise
            return False

    async def _retry_or_fail(self, message_id: str, doc_id: str, task_id: str, error: Any) -> None:
        task = self._store.get_task(task_id) if task_id else None
        attempts = int(task.get("attempts", 0)) + 1 if task else 1
        failed_stage = str(task.get("failed_stage") or "worker") if task else "worker"
        error_text = str(error)
        error_code = str(getattr(error, "error_code", "") or "DOCUMENT_WORKER_FAILED")

        # 脱敏：ChromaDB / 系统级内部错误 → 用户友好提示
        safe_error = self._sanitize_error(error_text, failed_stage)

        retryable = self._is_retryable_error(error)
        if task_id and retryable and attempts < self._max_attempts:
            logger.info(
                "document.worker.retry doc_id=%s task_id=%s attempt=%s max_attempts=%s error=%s",
                doc_id,
                task_id,
                attempts,
                self._max_attempts,
                error_text,
            )
            self._store.update_task(
                task_id,
                status="retrying",
                attempts=attempts,
                failed_stage=failed_stage,
                error_message=safe_error,
                error_code=error_code,
            )
            await self._redis.xadd(self._stream, {"type": "ingest", "doc_id": doc_id, "task_id": task_id})
        else:
            logger.error(
                "document.worker.failed doc_id=%s task_id=%s attempts=%s error=%s",
                doc_id,
                task_id,
                attempts,
                error_text,
            )
            if task_id:
                self._store.update_task(
                    task_id,
                    status="failed",
                    attempts=attempts,
                    progress=0,
                    failed_stage=failed_stage,
                    error_message=safe_error,
                    error_code=error_code,
                )
            if doc_id:
                self._store.update_document(
                    doc_id,
                    status="failed",
                    failed_stage=failed_stage,
                    error_message=safe_error,
                    error_code=error_code,
                )

            # R-EH03: 清理 ChromaDB 中已写入的向量
            if doc_id:
                sag_client = getattr(self._skills, "_sag_retrieval", None)
                sag_config = getattr(sag_client, "config", None)
                if sag_client is not None and getattr(sag_config, "mode", "disabled") != "disabled":
                    doc = self._store.get_document(doc_id) or {}
                    try:
                        await sag_client.delete_document(
                            tenant_id=str(doc.get("tenant_id") or "default"),
                            doc_id=doc_id,
                        )
                    except Exception:
                        logger.error(
                            "SAG cleanup failed for terminal document ingest doc_id=%s",
                            doc_id,
                            exc_info=True,
                        )
                try:
                    deleted = self._kb.delete_document(doc_id)
                    logger.info(
                        "document.worker.cleanup doc_id=%s deleted_chunks=%s",
                        doc_id, deleted,
                    )
                except Exception as cleanup_ex:
                    logger.error("清理 ChromaDB 失败（不影响重试）: %s", cleanup_ex)
                delete_artifacts = getattr(self._store, "delete_document_artifacts", None)
                if callable(delete_artifacts):
                    try:
                        delete_artifacts(doc_id)
                    except Exception as cleanup_ex:
                        logger.error("清理工作簿制品失败: %s", cleanup_ex)

            await self._redis.xadd(self._dead_stream, {
                "type": "ingest",
                "doc_id": doc_id,
                "task_id": task_id,
                "error": error_text,
                "error_code": error_code,
            })

        await self._redis.xack(self._stream, self._group, message_id)

    @staticmethod
    def _is_retryable_error(error: Any) -> bool:
        """Parser validation failures are deterministic and must not consume retry capacity."""
        return not isinstance(error, DocumentParseError)

    async def _read_document(self, doc: Dict[str, Any]) -> ParsedDocument:
        path = Path(str(doc["file_path"]))
        return await extract_document_async(
            path,
            str(doc.get("file_type", "")),
            ocr_adapter=self._ocr_adapter,
        )

    def _persist_workbook_artifact(self, doc: Dict[str, Any], parsed_document: ParsedDocument) -> None:
        from storage.workbook_artifact import build_workbook_artifact

        upsert = getattr(self._store, "upsert_document_artifact", None)
        if not callable(upsert):
            return
        artifact = build_workbook_artifact(
            parsed_document=parsed_document,
            source_path=str(doc["file_path"]),
            doc_id=str(doc["id"]),
            tenant_id=str(doc.get("tenant_id") or "default"),
            user_id=str(doc.get("user_id") or "legacy"),
        )
        explicit_retention = os.getenv("DOCUMENT_ARTIFACT_RETENTION_UNTIL", "").strip()
        retention_until = explicit_retention or (
            datetime.now(timezone.utc)
            + timedelta(days=max(int(os.getenv("DOCUMENT_ARTIFACT_RETENTION_DAYS", "30")), 1))
        ).isoformat()
        upsert(
            doc_id=str(doc["id"]),
            artifact_type="workbook_mysql",
            tenant_id=str(doc.get("tenant_id") or "default"),
            owner_user_id=str(doc.get("user_id") or "legacy"),
            path=artifact["path"],
            checksum=artifact["checksum"],
            source_checksum=artifact["source_checksum"],
            schema_version=artifact["schema_version"],
            parser_version=artifact["parser_version"],
            retention_until=retention_until,
            encryption_key_id=os.getenv("DOCUMENT_ARTIFACT_ENCRYPTION_KEY_ID") or None,
        )

    # ── R-EH04: 死信队列消费 ─────────────────────────────────────────

    async def list_dead_letters(self, limit: int = 50) -> List[Dict[str, Any]]:
        """读取死信队列中的消息列表。"""
        try:
            messages = await self._redis.xrange(self._dead_stream, count=limit)
        except Exception:
            return []
        result = []
        for msg_id, fields in messages:
            result.append({
                "message_id": msg_id,
                "doc_id": fields.get("doc_id", ""),
                "task_id": fields.get("task_id", ""),
                "error": fields.get("error", ""),
            })
        return result

    async def replay_dead_message(self, message_id: str) -> bool:
        """重放单条死信消息。

        从 dead_stream 读取 → 重置状态 → 写入主 stream → ACK 死信。
        """
        messages = await self._redis.xrange(
            self._dead_stream, min=message_id, max=message_id, count=1,
        )
        if not messages:
            return False

        _, fields = messages[0]
        doc_id = str(fields.get("doc_id", ""))
        task_id = str(fields.get("task_id", ""))

        # 重置 task 状态
        if task_id:
            self._store.update_task(
                task_id,
                status="pending",
                attempts=0,
                progress=0,
                failed_stage=None,
                error_message=None,
            )

        # 写入主 Stream 重新处理
        await self._redis.xadd(
            self._stream,
            {"type": "ingest", "doc_id": doc_id, "task_id": task_id},
        )

        # 删除原死信消息（死信流无 consumer group，用 XDEL）
        await self._redis.xdel(self._dead_stream, message_id)
        logger.info("dead_letter.replayed message_id=%s doc_id=%s task_id=%s", message_id, doc_id, task_id)
        return True

    async def replay_all_dead_letters(self) -> int:
        """批量重放所有死信消息。返回重放成功的数量。"""
        dead = await self.list_dead_letters(limit=1000)
        count = 0
        for entry in dead:
            try:
                ok = await self.replay_dead_message(entry["message_id"])
                if ok:
                    count += 1
            except Exception as ex:
                logger.error("dead_letter.replay_failed message_id=%s error=%s", entry["message_id"], ex)
        logger.info("dead_letter.replay_all completed count=%s", count)
        return count
