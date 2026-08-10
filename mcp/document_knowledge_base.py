from __future__ import annotations

import hashlib
import json as _json
import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

try:
    import chromadb
except ModuleNotFoundError:
    chromadb = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


def _format_video_ms(value: int) -> str:
    total_seconds = max(int(value), 0) // 1000
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def _assemble_window_context(
    *,
    redis_client,
    doc_id: str,
    parent_index: int,
    total_parents: int,
    window_size: int,
    index_data: Dict[str, str],
) -> str:
    """组装窗口上下文：命中父块 + 前后邻居父块，全量保留不截断。"""
    import json as _json

    if window_size <= 0 or total_parents <= 1:
        return ""

    from memory.namespace import redis_key
    cache_key = redis_key(f"doc:{doc_id}:parents")
    start = max(0, parent_index - window_size)
    end = min(total_parents - 1, parent_index + window_size)

    ordered_pids = []
    for idx in range(start, end + 1):
        pid = index_data.get(str(idx))
        if pid:
            ordered_pids.append(pid)

    if not ordered_pids:
        return ""

    try:
        raw_texts = redis_client.hmget(cache_key, ordered_pids)
    except Exception:
        return ""

    parts = []
    for raw in (raw_texts or []):
        if not raw:
            continue
        try:
            obj = _json.loads(raw)
            text = obj.get("text", "")
            if text:
                parts.append(text)
        except (_json.JSONDecodeError, TypeError):
            pass

    return "\n\n".join(parts).strip()


# ── R-KCR01: 元数据校验常量与辅助函数 ─────────────────────────────────

VALID_AUTHORITIES = {"official", "draft", "community", "archived", "unknown"}
VALID_STATUSES = {"active", "draft", "expired", "archived", "unknown"}

_DEFAULT_AUTHORITY_WEIGHTS: Dict[str, float] = {
    "official": 1.0,
    "draft": 0.7,
    "community": 0.6,
    "archived": 0.4,
    "unknown": 0.8,
}


def _load_authority_weights() -> Dict[str, float]:
    """从环境变量加载权威权重配置。"""
    raw = os.getenv("RAG_AUTHORITY_WEIGHTS", "")
    if not raw:
        return dict(_DEFAULT_AUTHORITY_WEIGHTS)
    try:
        custom = _json.loads(raw)
        merged = dict(_DEFAULT_AUTHORITY_WEIGHTS)
        merged.update(custom)
        return merged
    except (_json.JSONDecodeError, TypeError):
        logger.warning("invalid RAG_AUTHORITY_WEIGHTS, using defaults")
        return dict(_DEFAULT_AUTHORITY_WEIGHTS)


def _infer_authority(raw: str, *, from_upload_api: bool = False) -> str:
    """根据上下文推断 source_authority。

    推断规则（按优先级）：
    - 系统内置/预置文档（from_upload_api=False）→ "official"
    - 含"草稿"/"draft"关键字 → "draft"
    - 含"归档"/"archive"关键字 → "archived"
    - 其余 → "unknown"
    """
    if not from_upload_api:
        return "official"
    raw_lower = (raw or "").lower()
    if "草稿" in raw_lower or "draft" in raw_lower:
        return "draft"
    if "归档" in raw_lower or "archive" in raw_lower:
        return "archived"
    return "unknown"


def _validate_metadata_contract(
    *,
    doc_date: str,
    source_authority: str,
    version: str,
    status: str,
    from_upload_api: bool = False,
) -> tuple:
    """校验并规范化元数据字段。缺失时使用安全默认值并告警。

    Returns:
        (doc_date, source_authority, version, status) — 规范化后的四元组
    """
    warnings: Dict[str, str] = {}

    if not doc_date or doc_date == "unknown":
        doc_date = datetime.now().isoformat()
        warnings["doc_date"] = "missing, using current time"

    if source_authority not in VALID_AUTHORITIES:
        old = source_authority
        source_authority = _infer_authority(source_authority, from_upload_api=from_upload_api)
        warnings["source_authority"] = f"invalid '{old}', inferred '{source_authority}'"

    if status not in VALID_STATUSES:
        old = status
        status = "active"
        warnings["status"] = f"invalid '{old}', defaulting to 'active'"

    if warnings:
        logger.warning("metadata contract warnings: %s", warnings)

    return doc_date, source_authority, version or "unknown", status


def _apply_authority_boost(
    items: List[Dict[str, Any]],
    *,
    prefer_recent: bool = True,
) -> List[Dict[str, Any]]:
    """对检索结果应用权威性和时效性加权。

    加权公式: boosted_score = raw_similarity_score × authority_weight × recency_weight
    """
    if not items:
        return items

    authority_weights = _load_authority_weights()
    halflife_days = float(os.getenv("RAG_RECENCY_HALFLIFE_DAYS", "180"))
    min_recency = float(os.getenv("RAG_RECENCY_MIN_WEIGHT", "0.3"))

    now = datetime.now()
    for item in items:
        meta = item.get("metadata", {})

        # 1. 权威性权重
        authority = item.get("source_authority") or meta.get("source_authority", "unknown")
        auth_w = authority_weights.get(authority, authority_weights["unknown"])

        # 2. 时效性权重（指数衰减，半衰期可配置）
        recency_w = 1.0
        if prefer_recent:
            doc_date_str = item.get("doc_date") or meta.get("doc_date") or meta.get("created_at", "")
            if doc_date_str and doc_date_str != "unknown":
                try:
                    doc_date = datetime.fromisoformat(doc_date_str.replace("Z", "+00:00"))
                    if doc_date.tzinfo is not None:
                        doc_date = doc_date.replace(tzinfo=None)
                    days_old = max(0, (now - doc_date).days)
                    recency_w = max(min_recency, 0.5 ** (days_old / halflife_days))
                except (ValueError, TypeError):
                    recency_w = 1.0

        # 3. 计算 boosted_score
        base_score = float(item.get("raw_similarity_score", item.get("score", 0)))
        item["boosted_score"] = round(base_score * auth_w * recency_w, 6)
        item["authority_weight"] = round(auth_w, 3)
        item["recency_weight"] = round(recency_w, 3)

    return sorted(items, key=lambda x: x.get("boosted_score", 0), reverse=True)


class DocumentKnowledgeBase:
    """ChromaDB index for uploaded document chunks."""

    COLLECTION_NAME = "documents"
    MEDIA_QUERY_KEYWORDS = (
        "媒体",
        "音频",
        "录音",
        "语音",
        "声音",
        "转写",
        "转录",
        "听到",
        "audio",
        "media",
        "voice",
        "speech",
        "transcript",
        "asr",
    )
    MODALITY_QUERY_KEYWORDS = {
        "audio": ("音频", "录音", "语音", "声音", "听到", "audio", "voice", "speech", "asr"),
        "image": (
            "图片", "图像", "截图", "照片", "image", "picture", "photo", "ocr",
            # MM-RAG04: 扩展图片/文档视觉类关键词
            "架构图", "流程图", "白板", "扫描件", "扫描件表格", "图片表格",
            "审批单", "图表", "示意图", "结构图", "架构", "拓扑图",
            "拍照", "相片", "样图", "示例图", "配图",
        ),
        "video": ("视频", "录像", "video", "movie"),
    }
    MEDIA_METADATA_FIELDS = (
        "source_type",
        "media_id",
        "extraction_id",
        "doc_id",
        "user_id",
        "tenant_id",
        "conv_id",
        "modality",
        "pipeline",
        "provider",
        "model",
        "filename",
        "start_ms",
        "end_ms",
        "timecode",
        "context_layer",
        "segment_index",
    )

    def __init__(
        self,
        chroma_host: str = "localhost",
        chroma_port: int = 8000,
        chroma_path: str = "./data/chroma",
    ):
        if chromadb is None:
            raise RuntimeError("chromadb is required to initialize DocumentKnowledgeBase")

        try:
            self._client = chromadb.HttpClient(
                host=chroma_host,
                port=chroma_port,
                settings=chromadb.Settings(anonymized_telemetry=False),
            )
            self._client.heartbeat()
            logger.info(f"Document ChromaDB connected: {chroma_host}:{chroma_port}")
        except Exception:
            logger.info(f"Document ChromaDB service unavailable, using local path: {chroma_path}")
            self._client = chromadb.PersistentClient(
                path=chroma_path,
                settings=chromadb.Settings(anonymized_telemetry=False),
            )

        # R-RAG03: 中文 Embedding 支持
        from core.embedding_factory import create_embedding_function
        _ef = create_embedding_function()

        from memory.namespace import collection_name
        self._collection = self._client.get_or_create_collection(
            name=collection_name(self.COLLECTION_NAME),
            metadata={"description": "DocFlow document chunks"},
            embedding_function=_ef,
        )

    # ── R-EH03: 事务性回滚 ──────────────────────────────────────────────

    def delete_document(self, doc_id: str) -> int:
        """删除指定文档的所有向量 chunk。

        幂等：若 doc_id 无对应向量，返回 0。
        index_document() 内部也复用此方法做前置清理。
        """
        try:
            results = self._collection.get(where={"doc_id": doc_id})
            ids = results.get("ids", [])
            if ids:
                self._collection.delete(ids=ids)
            return len(ids)
        except Exception:
            # ChromaDB 不可用时静默降级，不阻断主流程
            logger.warning("delete_document failed for %s", doc_id, exc_info=True)
            return 0

    # ── 文档索引 ─────────────────────────────────────────────────────────

    def index_document(
        self,
        *,
        doc_id: str,
        title: str,
        file_type: str,
        text: str,
        chunk_size: int = 600,
        chunk_overlap: int = 60,
        doc_date: Optional[str] = None,
        version: str = "unknown",
        status: str = "unknown",
        source_authority: str = "unknown",
        user_id: str = "legacy",
        tenant_id: str = "default",
        conv_id: str = "",
    ) -> List[Dict[str, Any]]:
        logger.info(
            "document.index.start doc_id=%s file_type=%s chars=%s chunk_size=%s",
            doc_id,
            file_type,
            len(text or ""),
            chunk_size,
        )
        chunks = self._chunk_text(text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        if not chunks:
            logger.warning("document.index.no_chunks doc_id=%s file_type=%s", doc_id, file_type)
            return []
        logger.info("document.index.chunked doc_id=%s chunks=%s", doc_id, len(chunks))

        # 前置清理（幂等，复用 delete_document）
        self.delete_document(doc_id)

        ids, docs, metas, records = [], [], [], []
        total = len(chunks)
        created_at = datetime.now().isoformat()

        # R-KCR01: 元数据校验与规范化
        doc_date, source_authority, version, status = _validate_metadata_contract(
            doc_date=doc_date or created_at,
            source_authority=source_authority,
            version=version,
            status=status,
            from_upload_api=True,
        )
        doc_metadata = self._metadata_contract(
            doc_id=doc_id,
            title=title,
            file_type=file_type,
            created_at=created_at,
            doc_date=doc_date or created_at,
            version=version,
            status=status,
            source_authority=source_authority,
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
        )

        for i, chunk in enumerate(chunks):
            digest = hashlib.md5(f"{doc_id}:{i}:{chunk[:80]}".encode("utf-8")).hexdigest()
            chroma_id = f"doc_{digest}"
            ids.append(chroma_id)
            docs.append(chunk)
            metadata = dict(doc_metadata)
            metadata.update({
                "source_type": "document_chunk",
                "chunk_index": i,
                "total_chunks": total,
            })
            metas.append(self._clean_metadata(metadata))
            records.append({
                "id": digest,
                "chroma_id": chroma_id,
                "chunk_index": i,
                "text_preview": chunk[:240],
            })

        self._collection.add(ids=ids, documents=docs, metadatas=metas)
        logger.info(f"Indexed document {doc_id}: {total} chunks")
        return records

    def index_parsed_document(
        self,
        *,
        doc_id: str,
        title: str,
        file_type: str,
        parsed_document: Any,
        chunk_size: int = 600,
        chunk_overlap: int = 60,
        user_id: str = "legacy",
        tenant_id: str = "default",
        conv_id: str = "",
    ) -> List[Dict[str, Any]]:
        """Index visible structured blocks while retaining their source locators."""
        structured_chunks: List[tuple[str, Any]] = []
        for block in getattr(parsed_document, "blocks", ()):
            if not getattr(block, "visible", True):
                continue
            text = str(getattr(block, "text", "") or "").strip()
            if not text:
                continue
            for chunk in self._chunk_text(text, chunk_size=chunk_size, chunk_overlap=chunk_overlap):
                structured_chunks.append((chunk, block))

        if not structured_chunks:
            logger.warning("document.index.no_structured_chunks doc_id=%s file_type=%s", doc_id, file_type)
            return []

        self.delete_document(doc_id)
        ids: List[str] = []
        docs: List[str] = []
        metas: List[Dict[str, Any]] = []
        records: List[Dict[str, Any]] = []
        total = len(structured_chunks)
        created_at = datetime.now().isoformat()
        doc_metadata = self._metadata_contract(
            doc_id=doc_id,
            title=title,
            file_type=file_type,
            created_at=created_at,
            doc_date=created_at,
            version="unknown",
            status="unknown",
            source_authority="unknown",
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
        )

        for index, (chunk, block) in enumerate(structured_chunks):
            block_id = str(getattr(block, "block_id", "") or f"block-{index}")
            digest = hashlib.md5(f"{doc_id}:{block_id}:{index}:{chunk[:80]}".encode("utf-8")).hexdigest()
            chroma_id = f"doc_{digest}"
            block_metadata = dict(getattr(block, "metadata", {}) or {})
            document_scope_id = f"doc:{doc_id}"
            table_index = block_metadata.get("table_index")
            row_index = block_metadata.get("row_index")
            sheet_index = block_metadata.get("sheet_index")
            sheet_name = getattr(block, "sheet_name", None)
            if table_index not in (None, ""):
                structure_scope_id = f"{document_scope_id}:table:{table_index}"
            elif sheet_name:
                structure_scope_id = f"{document_scope_id}:sheet:{sheet_name}"
            else:
                structure_scope_id = document_scope_id
            locator = {
                "block_id": block_id,
                "block_type": str(getattr(block, "block_type", "text") or "text"),
                "page_number": getattr(block, "page_number", None),
                "paragraph_index": getattr(block, "paragraph_index", None),
                "sheet_name": sheet_name,
                "cell_range": getattr(block, "cell_range", None),
                "table_index": table_index,
                "row_index": row_index,
                "sheet_index": sheet_index,
                "document_scope_id": document_scope_id,
                "structure_scope_id": structure_scope_id,
            }
            bbox = getattr(block, "bbox", None)
            if bbox is not None:
                locator["bbox"] = _json.dumps(list(bbox), ensure_ascii=False)
            metadata = dict(doc_metadata)
            metadata.update({
                "source_type": "document_chunk",
                "chunk_index": index,
                "total_chunks": total,
                **{key: value for key, value in locator.items() if value is not None},
            })
            ids.append(chroma_id)
            docs.append(chunk)
            metas.append(self._clean_metadata(metadata))
            records.append({
                "id": digest,
                "chroma_id": chroma_id,
                "chunk_index": index,
                "text_preview": chunk[:240],
                "locator": {key: value for key, value in locator.items() if value is not None},
            })

        self._collection.add(ids=ids, documents=docs, metadatas=metas)
        logger.info("Indexed structured document %s: %s chunks", doc_id, total)
        return records

    # ── Small-to-Big 句子窗口索引 (Phase S2B-2) ───────────────────────────

    async def index_document_sentence_window(
        self,
        *,
        doc_id: str,
        title: str,
        file_type: str,
        text: str,
        parent_max_chars: int = 500,
        user_id: str = "legacy",
        tenant_id: str = "default",
        conv_id: str = "",
    ) -> List[Dict[str, Any]]:
        """句子窗口模式入库：句子写 ChromaDB 索引，父块写 Redis 缓存。"""
        import json as _json
        from core.sentence_window_chunker import chunk_to_sentence_windows

        sentences, parent_chunks, s2p = chunk_to_sentence_windows(
            text,
            parent_max_chars=parent_max_chars,
        )
        if not sentences:
            logger.warning("document.index.no_sentences doc_id=%s", doc_id)
            return []

        # 前置清理
        self.delete_document(doc_id)

        # ── 写入父块到 Redis ──
        from memory.namespace import redis_key
        parent_cache_key = redis_key(f"doc:{doc_id}:parents")
        index_map_key = f"doc:{doc_id}:parent_index_map"
        try:
            import redis.asyncio as redis_async
            _redis = redis_async.from_url(
                os.getenv("REDIS_URL", "redis://localhost:6379"),
                decode_responses=True,
            )
            parent_map = {}
            index_map = {}
            for i, parent in enumerate(parent_chunks):
                parent_hash = hashlib.md5(parent[:80].encode("utf-8")).hexdigest()[:12]
                parent_map[parent_hash] = _json.dumps({
                    "text": parent,
                    "parent_index": i,
                    "total_parents": len(parent_chunks),
                })
                index_map[str(i)] = parent_hash
            if parent_map:
                await _redis.hset(parent_cache_key, mapping=parent_map)
            if index_map:
                await _redis.hset(index_map_key, mapping=index_map)
            parent_ttl = int(os.getenv("SENTENCE_WINDOW_PARENT_CACHE_TTL", str(86400 * 30)))
            await _redis.expire(parent_cache_key, parent_ttl)
            await _redis.expire(index_map_key, parent_ttl)
            await _redis.aclose()
        except Exception:
            logger.warning(
                "document.index.parent_cache_failed doc_id=%s, falling back to sentence-only",
                doc_id,
                exc_info=True,
            )

        # ── 写入句子到 ChromaDB ──
        created_at = datetime.now().isoformat()
        doc_metadata = self._metadata_contract(
            doc_id=doc_id, title=title, file_type=file_type,
            created_at=created_at, doc_date=created_at,
            version="unknown", status="unknown", source_authority="unknown",
            user_id=user_id, tenant_id=tenant_id, conv_id=conv_id,
        )

        ids, docs, metas, records = [], [], [], []
        total = len(sentences)

        for i, sent in enumerate(sentences):
            sent_hash = hashlib.md5(f"sent:{doc_id}:{i}:{sent[:80]}".encode("utf-8")).hexdigest()
            chroma_id = f"sent_{sent_hash}"
            ids.append(chroma_id)
            docs.append(sent)
            metadata = dict(doc_metadata)
            metadata.update({
                "source_type": "document_chunk",
                "indexing_mode": "sentence_window",
                "sentence_index": i,
                "total_sentences": total,
                "parent_chunk_id": s2p.get(
                    hashlib.md5(sent[:80].encode("utf-8")).hexdigest()[:12], ""
                ),
                "chunk_index": i,
                "total_chunks": len(parent_chunks),
            })
            metas.append(self._clean_metadata(metadata))
            records.append({
                "id": sent_hash,
                "chroma_id": chroma_id,
                "chunk_index": i,
                "sentence_index": i,
                "parent_chunk_id": metadata["parent_chunk_id"],
                "text_preview": sent[:240],
            })

        self._collection.add(ids=ids, documents=docs, metadatas=metas)
        logger.info("Indexed document %s (sentence_window): %s sentences in %s parents",
                    doc_id, total, len(parent_chunks))
        return records

    def index_media_extraction(
        self,
        *,
        media_id: str,
        extraction_id: str,
        doc_id: Optional[str],
        user_id: str,
        tenant_id: str = "default",
        conv_id: str = "",
        modality: str,
        pipeline: str,
        provider: str,
        model: str,
        filename: str,
        text: str,
        chunk_size: int = 600,
        chunk_overlap: int = 60,
        document_title: str = "",
    ) -> List[Dict[str, Any]]:
        """Index extracted media text without deleting document chunks for doc_id."""
        chunks = self._chunk_text(text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        if not chunks:
            return []

        try:
            self._collection.delete(where={"extraction_id": extraction_id})
        except Exception:
            pass

        ids, docs, metas, records = [], [], [], []
        total = len(chunks)
        created_at = datetime.now().isoformat()
        clean_doc_id = doc_id or ""
        title = filename or media_id
        doc_metadata = self._metadata_contract(
            doc_id=clean_doc_id,
            title=title,
            file_type=modality,
            created_at=created_at,
            doc_date=created_at,
            version="unknown",
            status="unknown",
            source_authority="unknown",
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
        )

        for i, chunk in enumerate(chunks):
            digest = hashlib.md5(f"media:{extraction_id}:{i}".encode("utf-8")).hexdigest()
            chroma_id = f"media_{digest}"
            metadata = dict(doc_metadata)
            metadata.update({
                "source_type": "media_extraction",
                "media_id": media_id,
                "extraction_id": extraction_id,
                "doc_id": clean_doc_id,
                "user_id": user_id,
                "tenant_id": tenant_id or "default",
                "conv_id": conv_id or "",
                "modality": modality,
                "pipeline": pipeline,
                "provider": provider,
                "model": model,
                "filename": filename,
                "title": title,
                "file_type": modality,
            "chunk_index": 0,
            "total_chunks": total,
            "document_title": document_title or title or filename or media_id,
            "created_at": created_at,
        })

        for i, chunk in enumerate(chunks):
            digest = hashlib.md5(f"media:{extraction_id}:{i}".encode("utf-8")).hexdigest()
            chroma_id = f"media_{digest}"
            chunk_meta = dict(metadata)
            chunk_meta.update({"chunk_index": i})
            # MM-RAG01: 媒体 chunk 上下文锚点（确定性 metadata 拼接，≤300 字符）
            prefix = self._build_media_chunk_prefix(chunk_meta, i + 1, total)
            chunk_text = prefix + chunk
            ids.append(chroma_id)
            docs.append(chunk_text)
            metas.append(self._clean_metadata(chunk_meta))
            records.append({
                "id": digest,
                "chroma_id": chroma_id,
                "chunk_index": i,
                "media_id": media_id,
                "extraction_id": extraction_id,
                "text_preview": chunk_text[:240],
            })

        self._collection.add(ids=ids, documents=docs, metadatas=metas)
        logger.info("Indexed media extraction %s for doc %s: %s chunks", extraction_id, clean_doc_id, total)
        return records

    def index_video_context(
        self,
        *,
        media_id: str,
        extraction_id: str,
        doc_id: Optional[str],
        user_id: str,
        tenant_id: str = "default",
        conv_id: str = "",
        pipeline: str,
        provider: str,
        model: str,
        filename: str,
        context: Dict[str, Any],
        document_title: str = "",
        chunk_size: int = 900,
    ) -> List[Dict[str, Any]]:
        """Index one video as timestamp-addressable semantic units."""
        segments = context.get("segments") if isinstance(context, dict) else None
        if not isinstance(segments, list):
            return []
        try:
            self._collection.delete(where={"extraction_id": extraction_id})
        except Exception:
            pass

        created_at = datetime.now().isoformat()
        clean_doc_id = doc_id or ""
        title = filename or media_id
        base_metadata = self._metadata_contract(
            doc_id=clean_doc_id,
            title=title,
            file_type="video",
            created_at=created_at,
            doc_date=created_at,
            version=str(context.get("pipeline_version") or "unknown"),
            status="ready",
            source_authority="video_context",
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
        )
        base_metadata.update({
            "source_type": "media_extraction",
            "media_id": media_id,
            "extraction_id": extraction_id,
            "doc_id": clean_doc_id,
            "user_id": user_id,
            "tenant_id": tenant_id or "default",
            "conv_id": conv_id or "",
            "modality": "video",
            "pipeline": pipeline,
            "provider": provider,
            "model": model,
            "filename": filename,
            "title": title,
            "file_type": "video",
            "document_title": document_title or title,
            "created_at": created_at,
        })

        semantic_units: List[tuple[str, Dict[str, Any]]] = []
        summary = str(context.get("summary") or "").strip()
        if summary:
            semantic_units.append((summary, {
                "context_layer": "global_summary",
                "start_ms": 0,
                "end_ms": int(context.get("duration_ms") or 0),
                "segment_index": -1,
                "timecode": "summary",
                "frame_refs_json": "[]",
            }))
        for segment_index, raw_segment in enumerate(segments):
            if not isinstance(raw_segment, dict):
                continue
            start_ms = max(int(raw_segment.get("start_ms") or 0), 0)
            end_ms = max(int(raw_segment.get("end_ms") or start_ms), start_ms)
            transcript = str(raw_segment.get("transcript") or "").strip()
            ocr_texts = [str(value).strip() for value in (raw_segment.get("ocr_texts") or []) if str(value).strip()]
            captions = [str(value).strip() for value in (raw_segment.get("captions") or []) if str(value).strip()]
            parts = []
            if transcript:
                parts.append(f"[ASR] {transcript}")
            if ocr_texts:
                parts.append("[OCR] " + "；".join(ocr_texts))
            if captions:
                parts.append("[画面] " + "；".join(captions))
            text = "\n".join(parts).strip()
            if not text:
                continue
            frame_refs = [str(value) for value in (raw_segment.get("frame_refs") or []) if str(value)]
            for part_index, chunk in enumerate(self._chunk_text(text, chunk_size=chunk_size, chunk_overlap=0)):
                semantic_units.append((chunk, {
                    "context_layer": "semantic_recall",
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "segment_index": segment_index,
                    "segment_part": part_index,
                    "timecode": f"{_format_video_ms(start_ms)}-{_format_video_ms(end_ms)}",
                    "frame_refs_json": _json.dumps(frame_refs, ensure_ascii=False),
                }))

        if not semantic_units:
            return []
        ids: List[str] = []
        documents: List[str] = []
        metadatas: List[Dict[str, Any]] = []
        records: List[Dict[str, Any]] = []
        total = len(semantic_units)
        for index, (text, video_metadata) in enumerate(semantic_units):
            digest = hashlib.md5(f"video:{extraction_id}:{index}".encode("utf-8")).hexdigest()
            chroma_id = f"media_{digest}"
            metadata = dict(base_metadata)
            metadata.update(video_metadata)
            metadata.update({"chunk_index": index, "total_chunks": total})
            prefix = f"[video_context][{metadata['timecode']}][chunk {index + 1}/{total}]\n\n"
            ids.append(chroma_id)
            documents.append(prefix + text)
            metadatas.append(self._clean_metadata(metadata))
            records.append({
                "id": digest,
                "chroma_id": chroma_id,
                "chunk_index": index,
                "media_id": media_id,
                "extraction_id": extraction_id,
                "start_ms": metadata["start_ms"],
                "end_ms": metadata["end_ms"],
                "timecode": metadata["timecode"],
                "text_preview": (prefix + text)[:240],
            })
        self._collection.add(ids=ids, documents=documents, metadatas=metadatas)
        logger.info("Indexed video context %s: %s timestamp chunks", extraction_id, total)
        return records

    # ── MM-RAG01: 媒体 chunk 上下文锚点 ─────────────────────────────────

    def _build_media_chunk_prefix(
        self,
        metadata: dict,
        chunk_index: int,
        total_chunks: int,
    ) -> str:
        """为媒体 chunk 构建确定性上下文前缀。

        规则：纯 metadata 拼接，不调用 LLM。最终前缀 ≤300 字符。
        """
        def _field(name: str, default: str = "unknown", limit: int = 80) -> str:
            value = " ".join(str(metadata.get(name) or default).split())
            return value[:limit]

        doc_title = _field("document_title", metadata.get("title") or metadata.get("filename") or "未知文档", 100)
        modality_val = _field("modality", "unknown", 30)
        pipeline_val = _field("pipeline", "unknown", 40)
        provider_val = _field("provider", "unknown", 40)
        filename_val = _field("filename", "unknown", 100)
        created_at_val = _field("created_at", "", 40)

        prefix = (
            f"[文档: {doc_title}]\n"
            f"[来源: media_extraction, 模态: {modality_val}, 引擎: {pipeline_val}/{provider_val}]\n"
            f"[原始文件: {filename_val}"
        )
        if created_at_val:
            prefix += f", 时间: {created_at_val}"
        prefix += f"]\n[chunk {chunk_index}/{total_chunks}]\n\n"

        if len(prefix) > 300:
            prefix = (
                f"[文档: {doc_title[:80]}]\n"
                f"[模态: {modality_val}, {pipeline_val}]\n"
                f"[{filename_val[:80]}][{chunk_index}/{total_chunks}]\n\n"
            )
        if len(prefix) > 300:
            prefix = prefix[:298] + "\n\n"
        return prefix

    def search(
        self,
        query: str,
        top_k: int = 5,
        doc_id: Optional[str] = None,
        min_score: float = 0.3,
        expand_to_parent: bool = True,
        window_size: int = 1,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        conv_id: Optional[str] = None,
        allowed_doc_ids: Optional[List[str]] = None,
        allowed_media_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        allowed_doc_set = {str(item).strip() for item in (allowed_doc_ids or []) if str(item).strip()}
        allowed_media_set = {str(item).strip() for item in (allowed_media_ids or []) if str(item).strip()}
        # MM-RAG03: 媒体作用域是否启用（None=legacy direct 调用，[]=会话内无媒体）
        media_scope_enforced = allowed_media_ids is not None
        where = self._scope_where(
            doc_id=doc_id,
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=None if allowed_doc_set or allowed_media_set else conv_id,
        )
        requested_top_k = max(int(top_k or 5), 1)
        recall_k = self._recall_size(query, requested_top_k)

        import os as _os
        threshold = min_score if min_score != 0.3 else float(_os.getenv("RAG_MIN_SIMILARITY_SCORE", "0.3"))

        if not doc_id and (allowed_doc_set or allowed_media_set):
            if not allowed_doc_set and not allowed_media_set:
                return []
            scoped_items: List[Dict[str, Any]] = []
            per_scope_recall = min(max(recall_k, requested_top_k), 30)
            for allowed_doc_id in sorted(allowed_doc_set):
                doc_items = self._query_items(
                    query=query,
                    n_results=per_scope_recall,
                    where={"doc_id": allowed_doc_id},
                    threshold=threshold,
                )
                scoped_items.extend(self._filter_media_items_by_whitelist(
                    doc_items,
                    allowed_media_ids,
                    enforce_media_scope=media_scope_enforced,
                ))
            for allowed_media_id in sorted(allowed_media_set):
                scoped_items.extend(self._query_items(
                    query=query,
                    n_results=per_scope_recall,
                    where={"media_id": allowed_media_id},
                    threshold=threshold,
                ))
            ordered_items = self._prioritize_media_results(query, scoped_items)
            items = self._dedupe_results(ordered_items)[:requested_top_k]
            if expand_to_parent and _os.getenv("SENTENCE_WINDOW_SEARCH_ENABLED", "0") == "1":
                items = self._expand_to_parent_chunks(items, window_size=window_size, top_k=requested_top_k)
            return items

        kwargs: Dict[str, Any] = {
            "query_texts": [query],
            "n_results": recall_k,
        }
        if where:
            kwargs["where"] = where

        results = self._collection.query(**kwargs)
        items = self._items_from_results(results, threshold=threshold)
        # MM-RAG03: 标准路径媒体白名单过滤
        items = self._filter_media_items_by_whitelist(
            items,
            allowed_media_ids,
            enforce_media_scope=media_scope_enforced,
        )
        ordered_items = self._prioritize_media_results(query, items)
        items = self._dedupe_results(ordered_items)[:requested_top_k]

        # ── Phase S2B-3/4: 父块展开 + 窗口扩展 ──
        if expand_to_parent and _os.getenv("SENTENCE_WINDOW_SEARCH_ENABLED", "0") == "1":
            items = self._expand_to_parent_chunks(items, window_size=window_size, top_k=requested_top_k)

        # ── R-KCR02: 权威性 + 时效性加权 ──
        if _os.getenv("RAG_AUTHORITY_BOOST_ENABLED", "true").lower() != "false":
            try:
                items = _apply_authority_boost(items, prefer_recent=True)
            except Exception:
                logger.warning("authority boost failed, falling back to original order", exc_info=True)

        # Authority sorting must not undo an explicit media/modality query intent.
        items = self._prioritize_media_results(query, items)

        return items

    def _query_items(
        self,
        *,
        query: str,
        n_results: int,
        where: Dict[str, Any],
        threshold: float,
    ) -> List[Dict[str, Any]]:
        results = self._collection.query(
            query_texts=[query],
            n_results=n_results,
            where=where,
        )
        return self._items_from_results(results, threshold=threshold)

    def _items_from_results(self, results: Dict[str, Any], *, threshold: float) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        filtered_count = 0
        if not results["documents"] or not results["documents"][0]:
            return items

        for doc, meta, dist in zip(
            results["documents"][0],
            results["metadatas"][0],
            results["distances"][0],
        ):
            score = self._distance_to_similarity(dist)
            if score < threshold:
                filtered_count += 1
                continue
            meta = self._metadata_with_defaults(meta or {})
            item = {
                "doc_id": meta.get("doc_id"),
                "title": meta.get("title", ""),
                "file_type": meta.get("file_type", ""),
                "content": doc,
                "score": score,
                "raw_similarity_score": score,
                "retrieval_mode": "vector",
                "chunk": meta.get("chunk_index", 0),
                "metadata": dict(meta),
                "source_authority": meta.get("source_authority", "unknown"),
                "doc_date": meta.get("doc_date", meta.get("created_at", "")),
                "version": meta.get("version", "unknown"),
                "status": meta.get("status", "unknown"),
                "source_type": meta.get("source_type", "document_chunk"),
            }
            locator = {
                "block_id": meta.get("block_id"),
                "block_type": meta.get("block_type"),
                "page_number": meta.get("page_number"),
                "paragraph_index": meta.get("paragraph_index"),
                "sheet_name": meta.get("sheet_name"),
                "cell_range": meta.get("cell_range"),
                "table_index": meta.get("table_index"),
                "row_index": meta.get("row_index"),
                "sheet_index": meta.get("sheet_index"),
                "document_scope_id": meta.get("document_scope_id"),
                "structure_scope_id": meta.get("structure_scope_id"),
                "bbox": meta.get("bbox"),
            }
            item["locator"] = {key: value for key, value in locator.items() if value not in (None, "")}
            if meta.get("source_type") == "media_extraction":
                for field in self.MEDIA_METADATA_FIELDS:
                    item[field] = meta.get(field, "")
            items.append(item)

        if filtered_count:
            logger.info(f"文档检索过滤: {filtered_count} 条低于阈值 {threshold}（共召回 {len(items) + filtered_count} 条）")

        return items

    # ── Small-to-Big 父块展开 + 窗口上下文 (Phase S2B-3/4/4.5) ─────────────

    def _expand_to_parent_chunks(
        self,
        items: List[Dict[str, Any]],
        window_size: int = 0,
        top_k: int = 5,
    ) -> List[Dict[str, Any]]:
        """将句子窗口检索结果展开为父块。父块全量保留不做截断。"""
        import json as _json

        expanded: List[Dict[str, Any]] = []
        sentence_items: List[Dict[str, Any]] = []

        for item in items:
            meta = item.get("metadata", {})
            if meta.get("indexing_mode") == "sentence_window":
                sentence_items.append(item)
            else:
                expanded.append(item)

        if not sentence_items:
            return expanded

        # 按 parent_chunk_id 去重，保留最高分
        parent_best: Dict[str, Dict[str, Any]] = {}
        for item in sentence_items:
            meta = item.get("metadata", {})
            pid = meta.get("parent_chunk_id", "")
            doc_id = meta.get("doc_id", "")
            if not pid:
                expanded.append(item)
                continue
            key = f"{doc_id}:{pid}"
            if key not in parent_best or item.get("score", 0) > parent_best[key].get("score", 0):
                parent_best[key] = item

        # 批量查 Redis 取父块
        from collections import defaultdict
        doc_parents: Dict[str, List[str]] = defaultdict(list)
        for key, item in parent_best.items():
            doc_id = item.get("metadata", {}).get("doc_id", "")
            pid = item.get("metadata", {}).get("parent_chunk_id", "")
            doc_parents[doc_id].append(pid)

        try:
            import redis
            _redis = redis.from_url(
                os.getenv("REDIS_URL", "redis://localhost:6379"),
                decode_responses=True,
            )

            for doc_id, pid_list in doc_parents.items():
                from memory.namespace import redis_key
                cache_key = redis_key(f"doc:{doc_id}:parents")
                index_key = f"doc:{doc_id}:parent_index_map"
                try:
                    parent_data = _redis.hmget(cache_key, pid_list)
                    index_data = _redis.hgetall(index_key) if window_size > 0 else {}
                except Exception:
                    parent_data = [None] * len(pid_list)
                    index_data = {}

                for pid, raw in zip(pid_list, parent_data):
                    key = f"{doc_id}:{pid}"
                    item = parent_best[key]
                    if not raw:
                        expanded.append(item)
                        continue

                    try:
                        parent_obj = _json.loads(raw)
                        parent_text = parent_obj.get("text", "")
                        parent_index = parent_obj.get("parent_index", 0)
                        total_parents = parent_obj.get("total_parents", 0)
                    except (_json.JSONDecodeError, TypeError):
                        expanded.append(item)
                        continue

                    if not parent_text:
                        expanded.append(item)
                        continue

                    # 窗口上下文组装（全量保留，不做截断）
                    if window_size > 0 and index_data:
                        window_text = _assemble_window_context(
                            redis_client=_redis,
                            doc_id=doc_id,
                            parent_index=parent_index,
                            total_parents=total_parents,
                            window_size=window_size,
                            index_data=index_data,
                        )
                        combined = window_text if window_text else parent_text
                    else:
                        combined = parent_text

                    item["content"] = combined
                    item["metadata"]["expanded_from_sentence"] = True
                    item["metadata"]["parent_index"] = parent_index
                    item["metadata"]["total_parents"] = total_parents
                    expanded.append(item)

            _redis.close()
        except Exception:
            logger.warning("Parent chunk expansion failed, falling back", exc_info=True)
            expanded.extend(sentence_items)

        # 按 score 降序排序
        expanded.sort(
            key=lambda x: x.get("raw_similarity_score", x.get("score", 0)),
            reverse=True,
        )
        return expanded

    @property
    def doc_count(self) -> int:
        return self._collection.count()

    def get_all_documents(self, doc_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return stored document chunks for BM25 index construction."""
        try:
            kwargs: Dict[str, Any] = {}
            if doc_id:
                kwargs["where"] = {"doc_id": doc_id}
            results = self._collection.get(**kwargs)
        except Exception:
            logger.warning("document.get_all_documents failed", exc_info=True)
            return []

        docs: List[Dict[str, Any]] = []
        for doc, meta in zip(results.get("documents") or [], results.get("metadatas") or []):
            docs.append({
                "content": doc,
                "metadata": self._metadata_with_defaults(meta or {}),
            })
        return docs

    def get_document_chunks_for_sag(
        self,
        *,
        doc_id: str,
        tenant_id: str,
        user_id: str,
    ) -> List[Dict[str, Any]]:
        """Export the exact already-chunked evidence set for SAG ingestion.

        SAG must never parse or re-chunk the source independently because the
        returned identifiers are later hydrated back to these Chroma records.
        """
        results = self._collection.get(where={"doc_id": str(doc_id)})
        rows: List[Dict[str, Any]] = []
        ids = results.get("ids") or []
        documents = results.get("documents") or []
        metadatas = results.get("metadatas") or []
        for source_chunk_id, content, raw_metadata in zip(ids, documents, metadatas):
            metadata = self._metadata_with_defaults(raw_metadata or {})
            if str(metadata.get("tenant_id") or "") != str(tenant_id):
                continue
            if user_id and str(metadata.get("user_id") or "") != str(user_id):
                continue
            rows.append({
                "source_chunk_id": str(source_chunk_id),
                "content": str(content or ""),
                "heading": str(metadata.get("title") or ""),
                "rank": int(metadata.get("chunk_index") or 0),
                "metadata": metadata,
            })
        rows.sort(key=lambda item: item["rank"])
        return rows

    def get_media_chunks_for_sag(
        self,
        *,
        extraction_id: str,
        tenant_id: str,
        user_id: str,
    ) -> List[Dict[str, Any]]:
        """Export one canonical media extraction without re-chunking it."""
        results = self._collection.get(where={"extraction_id": str(extraction_id)})
        rows: List[Dict[str, Any]] = []
        for source_chunk_id, content, raw_metadata in zip(
            results.get("ids") or [],
            results.get("documents") or [],
            results.get("metadatas") or [],
        ):
            metadata = self._metadata_with_defaults(raw_metadata or {})
            if str(metadata.get("tenant_id") or "") != str(tenant_id):
                continue
            if user_id and str(metadata.get("user_id") or "") != str(user_id):
                continue
            rows.append({
                "source_chunk_id": str(source_chunk_id),
                "content": str(content or ""),
                "heading": str(metadata.get("document_title") or metadata.get("title") or ""),
                "rank": int(metadata.get("chunk_index") or 0),
                "metadata": metadata,
            })
        rows.sort(key=lambda item: item["rank"])
        return rows

    def hydrate_sag_results(
        self,
        items: List[Dict[str, Any]],
        *,
        tenant_id: str,
        user_id: Optional[str] = None,
        explicit_doc_id: Optional[str] = None,
        allowed_doc_ids: Optional[List[str]] = None,
        allowed_media_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Replace SAG-derived text with the canonical DocFlow chunk content."""
        requested_ids = [
            str((item.get("metadata") or {}).get("source_chunk_id") or "").strip()
            for item in items
        ]
        requested_ids = [item for item in requested_ids if item]
        if not requested_ids:
            return []
        stored = self._collection.get(ids=requested_ids)
        stored_map = {
            str(chunk_id): (str(document or ""), self._metadata_with_defaults(metadata or {}))
            for chunk_id, document, metadata in zip(
                stored.get("ids") or [],
                stored.get("documents") or [],
                stored.get("metadatas") or [],
            )
        }
        clean_tenant = str(tenant_id or "").strip()
        clean_user = str(user_id or "").strip()
        explicit_doc = str(explicit_doc_id or "").strip()
        doc_allowlist = {str(value) for value in (allowed_doc_ids or []) if str(value)}
        media_allowlist = {str(value) for value in (allowed_media_ids or []) if str(value)}
        hydrated: List[Dict[str, Any]] = []
        for item in items:
            source_chunk_id = str(
                (item.get("metadata") or {}).get("source_chunk_id") or ""
            ).strip()
            canonical = stored_map.get(source_chunk_id)
            if canonical is None:
                raise ValueError("SAG candidate has no canonical DocFlow chunk")
            content, metadata = canonical
            doc_value = str(metadata.get("doc_id") or "")
            media_value = str(metadata.get("media_id") or "")
            if str(metadata.get("tenant_id") or "") != clean_tenant:
                raise ValueError("SAG candidate tenant does not match canonical chunk")
            if clean_user and str(metadata.get("user_id") or "") != clean_user:
                raise ValueError("SAG candidate user does not match canonical chunk")
            if explicit_doc and doc_value != explicit_doc:
                raise ValueError("SAG candidate document is outside explicit scope")
            if doc_allowlist or media_allowlist:
                if doc_value not in doc_allowlist and media_value not in media_allowlist:
                    raise ValueError("SAG candidate is outside the canonical allowlist")
            score = float(item.get("score") or 0.0)
            hydrated.append({
                "content": content,
                "metadata": metadata,
                "score": score,
                "raw_similarity_score": float(item.get("raw_similarity_score", score) or 0.0),
                "retrieval_mode": str(item.get("retrieval_mode") or "sag"),
            })
        return hydrated

    async def search_with_scores(
        self,
        query: str,
        top_k: int = 10,
        doc_id: Optional[str] = None,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        conv_id: Optional[str] = None,
        allowed_doc_ids: Optional[List[str]] = None,
        allowed_media_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Vector search in HybridRetriever-compatible shape."""
        items = self.search(
            query=query,
            top_k=top_k,
            doc_id=doc_id,
            min_score=0.0,
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
            allowed_doc_ids=allowed_doc_ids,
            allowed_media_ids=allowed_media_ids,
        )
        return [
            {
                "content": item["content"],
                "metadata": item.get("metadata") or {
                    "doc_id": item.get("doc_id", ""),
                    "title": item.get("title", ""),
                    "chunk_index": item.get("chunk", 0),
                },
                "score": item["score"],
                "raw_similarity_score": item.get("raw_similarity_score", item["score"]),
                "retrieval_mode": item.get("retrieval_mode", "vector"),
            }
            for item in items
        ]

    @staticmethod
    def _distance_to_similarity(distance: Any) -> float:
        """Convert Chroma distance to a bounded similarity score.

        Some embedding functions return L2-style distances greater than 1.0,
        where ``1 - distance`` becomes negative and wrongly filters every hit.
        """
        try:
            dist = float(distance)
        except (TypeError, ValueError):
            return 0.0
        if dist <= 0:
            return 1.0
        return round(1.0 / (1.0 + dist), 4)

    @staticmethod
    def _chunk_text(text: str, chunk_size: int = 600, chunk_overlap: int = 60) -> List[str]:
        # 已迁移到 core/chunk_utils.chunk_text，保留方法签名用于向后兼容
        from core.chunk_utils import chunk_text as _ct
        return _ct(text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)

    @staticmethod
    def _clean_metadata(metadata: Dict[str, Any]) -> Dict[str, Any]:
        cleaned: Dict[str, Any] = {}
        for key, value in metadata.items():
            if value is None:
                cleaned[key] = ""
            elif isinstance(value, (str, int, float, bool)):
                cleaned[key] = value
            else:
                cleaned[key] = str(value)
        return cleaned

    @staticmethod
    def _metadata_contract(
        *,
        doc_id: str,
        title: str,
        file_type: str,
        created_at: str,
        doc_date: str,
        version: str,
        status: str,
        source_authority: str,
        user_id: str = "legacy",
        tenant_id: str = "default",
        conv_id: str = "",
    ) -> Dict[str, Any]:
        return {
            "doc_id": doc_id,
            "title": title,
            "file_type": file_type,
            "user_id": user_id or "legacy",
            "tenant_id": tenant_id or "default",
            "conv_id": conv_id or "",
            "created_at": created_at,
            "doc_date": doc_date or created_at,
            "version": version or "unknown",
            "status": status or "unknown",
            "source_authority": source_authority or "unknown",
        }

    @classmethod
    def _metadata_with_defaults(cls, metadata: Dict[str, Any]) -> Dict[str, Any]:
        meta = dict(metadata or {})
        created_at = str(meta.get("created_at") or "")
        meta.setdefault("doc_id", "")
        meta.setdefault("title", "")
        meta.setdefault("file_type", "")
        meta.setdefault("user_id", "")
        meta.setdefault("tenant_id", "default")
        meta.setdefault("conv_id", "")
        meta.setdefault("created_at", created_at)
        meta.setdefault("doc_date", created_at or "unknown")
        meta.setdefault("version", "unknown")
        meta.setdefault("status", "unknown")
        meta.setdefault("source_authority", "unknown")
        meta.setdefault("source_type", "document_chunk")
        return cls._clean_metadata(meta)

    @staticmethod
    def _scope_where(
        *,
        doc_id: Optional[str] = None,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        conv_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        # Phase 1 (R-MI01): 强制隔离 — 显式 doc_id 时也需叠加 user_id/tenant_id
        clean_doc_id = (doc_id or "").strip()
        clean_user_id = (user_id or "").strip()
        clean_tenant_id = (tenant_id or "").strip()
        clean_conv_id = (conv_id or "").strip()

        if clean_doc_id:
            filters: List[Dict[str, Any]] = [{"doc_id": clean_doc_id}]
            if clean_user_id:
                filters.append({"user_id": clean_user_id})
            if clean_tenant_id:
                filters.append({"tenant_id": clean_tenant_id})
            if len(filters) == 1:
                return filters[0]
            return {"$and": filters}

        # 无 doc_id 时需要至少一个隔离维度
        filters = []
        if clean_user_id:
            filters.append({"user_id": clean_user_id})
        if clean_tenant_id:
            filters.append({"tenant_id": clean_tenant_id})
        if clean_conv_id:
            filters.append({"conv_id": clean_conv_id})
        if not filters:
            # Phase 1 (R-MI01): 不再返回 None（无过滤），改为强制要求 user_id
            if os.getenv("MEMORY_STRICT_ISOLATION", "1").strip() not in ("0", "false", "no", "off"):
                raise ValueError("user_id or tenant_id is required for document search scope")
            return None
        if len(filters) == 1:
            return filters[0]
        return {"$and": filters}

    @classmethod
    def _recall_size(cls, query: str, top_k: int) -> int:
        if cls._is_media_query(query):
            return min(max(top_k * 4, top_k + 12), 50)
        return top_k

    # ── MM-RAG03: 媒体白名单过滤 ──────────────────────────────────────

    def _filter_media_items_by_whitelist(
        self,
        items: List[Dict[str, Any]],
        allowed_media_ids: Optional[List[str]],
        *,
        enforce_media_scope: bool,
    ) -> List[Dict[str, Any]]:
        """对 source_type=media_extraction 的 item 执行会话媒体白名单过滤。"""
        if not enforce_media_scope:
            return items

        allowed = {
            str(item).strip()
            for item in (allowed_media_ids or [])
            if str(item).strip()
        }
        filtered: List[Dict[str, Any]] = []
        for item in items:
            meta = item.get("metadata") or {}
            source_type = item.get("source_type") or meta.get("source_type")
            if source_type != "media_extraction":
                filtered.append(item)
                continue

            media_id = str(item.get("media_id") or meta.get("media_id") or "")
            if media_id in allowed:
                filtered.append(item)
        return filtered

    @classmethod
    def _prioritize_media_results(cls, query: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not cls._is_media_query(query):
            return items

        target_modality = cls._target_modality(query)

        def priority(index_and_item: tuple[int, Dict[str, Any]]) -> tuple[int, int]:
            index, item = index_and_item
            if item.get("source_type") != "media_extraction":
                return (2, index)
            if target_modality and str(item.get("modality") or "").lower() != target_modality:
                return (1, index)
            return (0, index)

        return [item for _, item in sorted(enumerate(items), key=priority)]

    @staticmethod
    def _dedupe_results(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        deduped: List[Dict[str, Any]] = []
        seen = set()
        for item in items:
            if item.get("source_type") == "media_extraction":
                content = " ".join(str(item.get("content") or "").split())
                key = (
                    "media_extraction",
                    item.get("modality") or "",
                    item.get("filename") or item.get("title") or "",
                    content[:500],
                )
            else:
                key = (
                    item.get("source_type") or "document",
                    item.get("doc_id") or "",
                    item.get("chunk") or "",
                    item.get("title") or "",
                )
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
        return deduped

    @staticmethod
    def _item_allowed_by_session(
        item: Dict[str, Any],
        *,
        allowed_doc_ids: set[str],
        allowed_media_ids: set[str],
    ) -> bool:
        doc_id = str(item.get("doc_id") or "")
        media_id = str(item.get("media_id") or "")
        return bool((doc_id and doc_id in allowed_doc_ids) or (media_id and media_id in allowed_media_ids))

    @classmethod
    def _target_modality(cls, query: str) -> Optional[str]:
        lower = (query or "").lower()
        for modality, keywords in cls.MODALITY_QUERY_KEYWORDS.items():
            if any(keyword.lower() in lower for keyword in keywords):
                return modality
        return None

    @classmethod
    def _is_media_query(cls, query: str) -> bool:
        """判断查询是否涉及媒体内容（MM-RAG04：命中通用媒体词 OR 任一 modality 关键词）。"""
        lower = (query or "").lower()
        if any(keyword.lower() in lower for keyword in cls.MEDIA_QUERY_KEYWORDS):
            return True
        for modality_keywords in cls.MODALITY_QUERY_KEYWORDS.values():
            if any(keyword.lower() in lower for keyword in modality_keywords):
                return True
        return False
