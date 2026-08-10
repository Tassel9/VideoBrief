from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Dict, Iterator, List, Optional

from core.relational_db import connect as relational_connect, integrity_errors
from core.video_context import VideoContext


MEDIA_TASK_STATUSES = {
    "queued",
    "processing",
    "retrying",
    "completed",
    "failed",
    "cancelled",
}

MEDIA_TASK_STAGES = {
    "queued",
    "probing",
    "multimodal",
    "asr",
    "frames",
    "merging",
    "indexing",
    "analyzing",
    "evaluating",
    "completed",
    "failed",
    "cancelled",
}


class MediaStore:
    """Relational media/extraction audit store (MySQL in production)."""

    def __init__(
        self,
        db_path: str = "./data/docflow/relational.db",
        media_root: str = "./data/media",
    ) -> None:
        self.db_path = Path(db_path)
        self.media_root = Path(media_root)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.media_root.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = relational_connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _now() -> str:
        return datetime.now().isoformat()

    @staticmethod
    def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        return dict(row) if row is not None else None

    def init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS media_assets (
                    media_id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    content_type TEXT,
                    modality TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    digest TEXT NOT NULL,
                    storage_path TEXT NOT NULL,
                    object_uri TEXT NOT NULL DEFAULT '',
                    doc_id TEXT,
                    user_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    -- Legacy compatibility only. New code stores conversation
                    -- membership in media_session_links.
                    conv_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_media_assets_digest
                    ON media_assets(digest);

                CREATE INDEX IF NOT EXISTS idx_media_assets_doc_user
                    ON media_assets(doc_id, user_id);
                """
            )
            self._ensure_column(conn, "media_assets", "tenant_id", "TEXT NOT NULL DEFAULT 'default'")
            self._ensure_column(conn, "media_assets", "conv_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "media_assets", "object_uri", "TEXT NOT NULL DEFAULT ''")
            conn.executescript(
                """
                CREATE INDEX IF NOT EXISTS idx_media_assets_scope
                    ON media_assets(tenant_id, user_id, created_at);

                CREATE TABLE IF NOT EXISTS media_session_links (
                    media_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    conv_id TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'upload',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(media_id, tenant_id, user_id, conv_id),
                    FOREIGN KEY(media_id) REFERENCES media_assets(media_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_media_session_links_scope
                    ON media_session_links(tenant_id, user_id, conv_id, created_at);

                CREATE TABLE IF NOT EXISTS media_extractions (
                    extraction_id TEXT PRIMARY KEY,
                    media_id TEXT NOT NULL,
                    pipeline TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT,
                    status TEXT NOT NULL,
                    text TEXT,
                    confidence REAL,
                    metadata_json TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(media_id) REFERENCES media_assets(media_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_media_extractions_media_created
                    ON media_extractions(media_id, created_at);

                CREATE TABLE IF NOT EXISTS media_tasks (
                    task_id TEXT PRIMARY KEY,
                    media_id TEXT NOT NULL,
                    task_type TEXT NOT NULL DEFAULT 'video_ingest',
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    progress REAL NOT NULL DEFAULT 0,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    idempotency_key TEXT NOT NULL,
                    worker_id TEXT NOT NULL DEFAULT '',
                    checkpoint_json TEXT NOT NULL DEFAULT '{}',
                    result_extraction_id TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(idempotency_key),
                    FOREIGN KEY(media_id) REFERENCES media_assets(media_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_media_tasks_media_created
                    ON media_tasks(media_id, created_at);

                CREATE INDEX IF NOT EXISTS idx_media_tasks_status_updated
                    ON media_tasks(status, updated_at);

                CREATE TABLE IF NOT EXISTS video_contexts (
                    context_id TEXT PRIMARY KEY,
                    media_id TEXT NOT NULL,
                    extraction_id TEXT,
                    pipeline_version TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    context_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(media_id) REFERENCES media_assets(media_id) ON DELETE CASCADE,
                    FOREIGN KEY(extraction_id) REFERENCES media_extractions(extraction_id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_video_contexts_media_created
                    ON video_contexts(media_id, created_at);

                CREATE TABLE IF NOT EXISTS video_segments (
                    segment_id TEXT PRIMARY KEY,
                    context_id TEXT NOT NULL,
                    media_id TEXT NOT NULL,
                    segment_index INTEGER NOT NULL,
                    start_ms INTEGER NOT NULL,
                    end_ms INTEGER NOT NULL,
                    transcript TEXT NOT NULL DEFAULT '',
                    ocr_json TEXT NOT NULL DEFAULT '[]',
                    captions_json TEXT NOT NULL DEFAULT '[]',
                    frame_refs_json TEXT NOT NULL DEFAULT '[]',
                    evidence_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    UNIQUE(context_id, segment_index),
                    FOREIGN KEY(context_id) REFERENCES video_contexts(context_id) ON DELETE CASCADE,
                    FOREIGN KEY(media_id) REFERENCES media_assets(media_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_video_segments_media_timeline
                    ON video_segments(media_id, start_ms, end_ms);
                """
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO media_session_links (
                    media_id, user_id, tenant_id, conv_id, source, created_at
                )
                SELECT media_id, user_id, tenant_id, conv_id, 'legacy-conv', created_at
                FROM media_assets
                WHERE COALESCE(conv_id, '') <> ''
                """
            )

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, declaration: str) -> None:
        columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")

    def save_original(
        self,
        *,
        filename: str,
        content_type: str = "",
        modality: str,
        content: bytes,
        doc_id: Optional[str] = None,
        user_id: str = "anonymous",
        tenant_id: str = "default",
        conv_id: str = "",
        media_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_media_id = self._media_id(media_id)
        suffix = self._safe_suffix(filename=filename, content_type=content_type)
        media_dir = self.media_root / clean_media_id
        media_dir.mkdir(parents=True, exist_ok=False)
        storage_path = media_dir / f"original{suffix}"
        storage_path.write_bytes(content or b"")

        return self.create_media_asset(
            media_id=clean_media_id,
            filename=filename or "upload",
            content_type=content_type or "",
            modality=modality,
            size_bytes=len(content or b""),
            digest=self._digest(content or b""),
            storage_path=str(storage_path),
            doc_id=doc_id,
            user_id=user_id or "anonymous",
            tenant_id=tenant_id or "default",
            conv_id=conv_id or "",
        )

    def save_original_stream(
        self,
        *,
        filename: str,
        content_type: str,
        modality: str,
        stream: BinaryIO,
        size_bytes: int,
        digest: str,
        doc_id: Optional[str] = None,
        user_id: str = "anonymous",
        tenant_id: str = "default",
        conv_id: str = "",
        media_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_media_id = self._media_id(media_id)
        suffix = self._safe_suffix(filename=filename, content_type=content_type)
        media_dir = self.media_root / clean_media_id
        media_dir.mkdir(parents=True, exist_ok=False)
        storage_path = media_dir / f"original{suffix}"
        original_position = stream.tell()
        try:
            stream.seek(0)
            with storage_path.open("wb") as target:
                shutil.copyfileobj(stream, target, length=1024 * 1024)
        except Exception:
            storage_path.unlink(missing_ok=True)
            media_dir.rmdir()
            raise
        finally:
            stream.seek(original_position)
        if storage_path.stat().st_size != int(size_bytes):
            storage_path.unlink(missing_ok=True)
            media_dir.rmdir()
            raise ValueError("persisted media size does not match the validated upload")
        return self.create_media_asset(
            media_id=clean_media_id,
            filename=filename or "upload",
            content_type=content_type or "",
            modality=modality,
            size_bytes=size_bytes,
            digest=digest,
            storage_path=str(storage_path),
            doc_id=doc_id,
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
        )

    def create_media_asset(
        self,
        *,
        media_id: str,
        filename: str,
        content_type: str,
        modality: str,
        size_bytes: int,
        digest: str,
        storage_path: str,
        object_uri: str = "",
        doc_id: Optional[str] = None,
        user_id: str = "anonymous",
        tenant_id: str = "default",
        conv_id: str = "",
    ) -> Dict[str, Any]:
        now = self._now()
        clean_user_id = (user_id or "anonymous").strip() or "anonymous"
        clean_tenant_id = (tenant_id or "default").strip() or "default"
        clean_conv_id = (conv_id or "").strip()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO media_assets (
                    media_id, filename, content_type, modality, size_bytes,
                    digest, storage_path, object_uri, doc_id, user_id, tenant_id, conv_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    media_id,
                    filename,
                    content_type,
                    modality,
                    int(size_bytes),
                    digest,
                    storage_path,
                    object_uri or "",
                    doc_id,
                    clean_user_id,
                    clean_tenant_id,
                    "",
                    now,
                ),
            )
            if clean_conv_id:
                self._link_media(
                    conn,
                    media_id=media_id,
                    user_id=clean_user_id,
                    tenant_id=clean_tenant_id,
                    conv_id=clean_conv_id,
                    source="upload",
                    created_at=now,
                )
        return self.get_media_asset(media_id)  # type: ignore[return-value]

    def set_media_object_uri(self, media_id: str, object_uri: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE media_assets SET object_uri = ? WHERE media_id = ?",
                ((object_uri or "").strip(), media_id),
            )
            if int(getattr(cursor, "rowcount", 0)) != 1:
                return None
        return self.get_media_asset(media_id)

    def delete_media_asset(self, media_id: str) -> Optional[Dict[str, Any]]:
        asset = self.get_media_asset(media_id)
        if asset is None:
            return None
        with self._connect() as conn:
            conn.execute("DELETE FROM media_assets WHERE media_id = ?", (media_id,))
        return asset

    def get_media_asset(self, media_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM media_assets WHERE media_id = ?",
                (media_id,),
            ).fetchone()
        return self._row_to_dict(row)

    def find_media_by_digest(
        self,
        digest: str,
        *,
        user_id: str,
        tenant_id: str = "default",
        modality: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        sql = """
            SELECT * FROM media_assets
            WHERE digest = ? AND user_id = ? AND tenant_id = ?
        """
        params: List[Any] = [digest, user_id, tenant_id or "default"]
        if modality:
            sql += " AND modality = ?"
            params.append(modality)
        sql += " ORDER BY created_at DESC LIMIT 1"
        with self._connect() as conn:
            row = conn.execute(sql, tuple(params)).fetchone()
        return self._row_to_dict(row)

    def list_media_assets(
        self,
        *,
        user_id: str,
        tenant_id: str = "default",
        conv_id: Optional[str] = None,
        modality: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        clean_user_id = (user_id or "").strip()
        clean_tenant_id = (tenant_id or "default").strip() or "default"
        if not clean_user_id:
            return []
        params: List[Any] = [clean_user_id, clean_tenant_id]
        if (conv_id or "").strip():
            sql = """
                SELECT DISTINCT a.*
                FROM media_assets a
                JOIN media_session_links l ON l.media_id = a.media_id
                WHERE l.user_id = ? AND l.tenant_id = ? AND l.conv_id = ?
            """
            params.append(str(conv_id).strip())
        else:
            sql = "SELECT a.* FROM media_assets a WHERE a.user_id = ? AND a.tenant_id = ?"
        if modality:
            sql += " AND a.modality = ?"
            params.append(modality)
        sql += " ORDER BY a.created_at DESC, a.media_id ASC LIMIT ? OFFSET ?"
        params.extend([max(int(limit), 1), max(int(offset), 0)])
        with self._connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            extractions = self.list_media_extractions(str(item["media_id"]))
            tasks = self.list_media_tasks(media_id=str(item["media_id"]), limit=1)
            item["latest_extraction"] = extractions[0] if extractions else None
            item["latest_task"] = tasks[0] if tasks else None
            items.append(item)
        return items

    def link_media_to_session(
        self,
        *,
        media_id: str,
        user_id: str,
        tenant_id: str = "default",
        conv_id: str,
        source: str = "manual",
    ) -> Optional[Dict[str, Any]]:
        asset = self.get_media_asset(media_id)
        if asset is None:
            return None
        now = self._now()
        with self._connect() as conn:
            self._link_media(
                conn,
                media_id=media_id,
                user_id=(user_id or "anonymous").strip() or "anonymous",
                tenant_id=(tenant_id or "default").strip() or "default",
                conv_id=(conv_id or "").strip(),
                source=(source or "manual").strip() or "manual",
                created_at=now,
            )
        return self.get_media_asset(media_id)

    def has_media_access(
        self,
        media_id: str,
        *,
        user_id: str,
        tenant_id: str = "default",
        conv_id: Optional[str] = None,
        require_session_link: bool = False,
    ) -> bool:
        clean_user_id = (user_id or "").strip()
        clean_tenant_id = (tenant_id or "default").strip() or "default"
        clean_conv_id = (conv_id or "").strip()
        if not clean_user_id:
            return False
        with self._connect() as conn:
            asset = conn.execute(
                "SELECT user_id, tenant_id FROM media_assets WHERE media_id = ?",
                (media_id,),
            ).fetchone()
            if asset is None:
                return False
            owner_match = asset["user_id"] == clean_user_id and asset["tenant_id"] == clean_tenant_id
            if not require_session_link:
                return owner_match
            if not clean_conv_id:
                return False
            linked = conn.execute(
                """
                SELECT 1 FROM media_session_links
                WHERE media_id = ? AND user_id = ? AND tenant_id = ? AND conv_id = ?
                LIMIT 1
                """,
                (media_id, clean_user_id, clean_tenant_id, clean_conv_id),
            ).fetchone()
            return linked is not None

    def list_session_media_ids(
        self,
        *,
        user_id: str,
        tenant_id: str = "default",
        conv_id: str,
    ) -> List[str]:
        clean_user_id = (user_id or "").strip()
        clean_tenant_id = (tenant_id or "default").strip() or "default"
        clean_conv_id = (conv_id or "").strip()
        if not clean_user_id or not clean_conv_id:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT media_id
                FROM media_session_links
                WHERE user_id = ? AND tenant_id = ? AND conv_id = ?
                ORDER BY created_at DESC, media_id ASC
                """,
                (clean_user_id, clean_tenant_id, clean_conv_id),
            ).fetchall()
        return [str(row["media_id"]) for row in rows]

    @staticmethod
    def _link_media(
        conn: sqlite3.Connection,
        *,
        media_id: str,
        user_id: str,
        tenant_id: str,
        conv_id: str,
        source: str,
        created_at: str,
    ) -> None:
        clean_conv_id = (conv_id or "").strip()
        if not clean_conv_id:
            return
        conn.execute(
            """
            INSERT OR IGNORE INTO media_session_links (
                media_id, user_id, tenant_id, conv_id, source, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                media_id,
                (user_id or "anonymous").strip() or "anonymous",
                (tenant_id or "default").strip() or "default",
                clean_conv_id,
                (source or "manual").strip() or "manual",
                created_at,
            ),
        )

    def record_extraction(
        self,
        *,
        media_id: str,
        pipeline: str,
        provider: str,
        model: str = "",
        status: str,
        text: str = "",
        confidence: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
        error: str = "",
        extraction_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_extraction_id = self._media_id(extraction_id)
        metadata_json = json.dumps(metadata or {}, ensure_ascii=False, default=str)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO media_extractions (
                    extraction_id, media_id, pipeline, provider, model,
                    status, text, confidence, metadata_json, error, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_extraction_id,
                    media_id,
                    pipeline,
                    provider,
                    model or "",
                    status,
                    text or "",
                    confidence,
                    metadata_json,
                    error or "",
                    self._now(),
                ),
            )
        return self.get_extraction(clean_extraction_id)  # type: ignore[return-value]

    def get_extraction(self, extraction_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM media_extractions WHERE extraction_id = ?",
                (extraction_id,),
            ).fetchone()
        return self._row_to_dict(row)

    def list_media_extractions(self, media_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM media_extractions
                WHERE media_id = ?
                ORDER BY created_at DESC, extraction_id ASC
                """,
                (media_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def create_media_task(
        self,
        *,
        media_id: str,
        idempotency_key: str,
        task_type: str = "video_ingest",
        max_attempts: int = 3,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_key = (idempotency_key or "").strip()
        if not clean_key:
            raise ValueError("idempotency_key is required")
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        clean_task_id = self._media_id(task_id)
        now = self._now()
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO media_tasks (
                        task_id, media_id, task_type, status, stage, progress,
                        attempt_count, max_attempts, idempotency_key, worker_id,
                        checkpoint_json, result_extraction_id, error, created_at, updated_at
                    ) VALUES (?, ?, ?, 'queued', 'queued', 0, 0, ?, ?, '', '{}', NULL, '', ?, ?)
                    """,
                    (
                        clean_task_id,
                        media_id,
                        (task_type or "video_ingest").strip() or "video_ingest",
                        int(max_attempts),
                        clean_key,
                        now,
                        now,
                    ),
                )
        except integrity_errors():
            existing = self.get_media_task_by_idempotency(clean_key)
            if existing is None:
                raise
            return existing
        return self.get_media_task(clean_task_id)  # type: ignore[return-value]

    def get_media_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM media_tasks WHERE task_id = ?", (task_id,)).fetchone()
        return self._decode_task(row)

    def get_media_task_by_idempotency(self, idempotency_key: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM media_tasks WHERE idempotency_key = ?",
                ((idempotency_key or "").strip(),),
            ).fetchone()
        return self._decode_task(row)

    def list_media_tasks(
        self,
        *,
        media_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if media_id:
            clauses.append("media_id = ?")
            params.append(media_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        params.append(max(int(limit), 1))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM media_tasks{where} ORDER BY created_at DESC, task_id ASC LIMIT ?",
                tuple(params),
            ).fetchall()
        return [self._decode_task(row) or {} for row in rows]

    def claim_media_task(self, task_id: str, *, worker_id: str) -> Optional[Dict[str, Any]]:
        clean_worker = (worker_id or "").strip()
        if not clean_worker:
            raise ValueError("worker_id is required")
        now = self._now()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE media_tasks
                SET status='processing', stage=CASE WHEN stage='queued' THEN 'probing' ELSE stage END,
                    worker_id=?, attempt_count=attempt_count+1, updated_at=?
                WHERE task_id=? AND status IN ('queued', 'retrying') AND attempt_count < max_attempts
                """,
                (clean_worker, now, task_id),
            )
            if int(getattr(cursor, "rowcount", 0)) != 1:
                return None
        return self.get_media_task(task_id)

    def update_media_task(
        self,
        task_id: str,
        *,
        status: Optional[str] = None,
        stage: Optional[str] = None,
        progress: Optional[float] = None,
        checkpoint: Optional[Dict[str, Any]] = None,
        result_extraction_id: Optional[str] = None,
        error: Optional[str] = None,
        worker_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        if status is not None and status not in MEDIA_TASK_STATUSES:
            raise ValueError(f"unsupported media task status: {status}")
        if stage is not None and stage not in MEDIA_TASK_STAGES:
            raise ValueError(f"unsupported media task stage: {stage}")
        fields = []
        params: List[Any] = []
        for name, value in (("status", status), ("stage", stage), ("worker_id", worker_id)):
            if value is not None:
                fields.append(f"{name} = ?")
                params.append(value)
        if progress is not None:
            fields.append("progress = ?")
            params.append(max(0.0, min(float(progress), 1.0)))
        if checkpoint is not None:
            fields.append("checkpoint_json = ?")
            params.append(json.dumps(checkpoint, ensure_ascii=False, default=str))
        if result_extraction_id is not None:
            fields.append("result_extraction_id = ?")
            params.append(result_extraction_id or None)
        if error is not None:
            fields.append("error = ?")
            params.append(str(error)[:4000])
        if not fields:
            return self.get_media_task(task_id)
        fields.append("updated_at = ?")
        params.extend([self._now(), task_id])
        with self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE media_tasks SET {', '.join(fields)} WHERE task_id = ?",
                tuple(params),
            )
            if int(getattr(cursor, "rowcount", 0)) != 1:
                return None
        return self.get_media_task(task_id)

    def retry_media_task(self, task_id: str, *, error: str) -> Optional[Dict[str, Any]]:
        task = self.get_media_task(task_id)
        if task is None:
            return None
        exhausted = int(task["attempt_count"]) >= int(task["max_attempts"])
        return self.update_media_task(
            task_id,
            status="failed" if exhausted else "retrying",
            stage="failed" if exhausted else str(task.get("stage") or "queued"),
            error=error,
            worker_id="",
        )

    def save_video_context(
        self,
        context: VideoContext,
        *,
        extraction_id: Optional[str] = None,
        context_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_context_id = self._media_id(context_id)
        now = self._now()
        context_json = json.dumps(context.to_dict(), ensure_ascii=False, default=str)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO video_contexts (
                    context_id, media_id, extraction_id, pipeline_version,
                    duration_ms, summary, context_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_context_id,
                    context.media_id,
                    extraction_id,
                    context.pipeline_version,
                    context.duration_ms,
                    context.summary,
                    context_json,
                    now,
                ),
            )
            for index, segment in enumerate(context.segments):
                payload = segment.to_dict()
                conn.execute(
                    """
                    INSERT INTO video_segments (
                        segment_id, context_id, media_id, segment_index, start_ms, end_ms,
                        transcript, ocr_json, captions_json, frame_refs_json, evidence_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"{clean_context_id}_{index}",
                        clean_context_id,
                        context.media_id,
                        index,
                        segment.start_ms,
                        segment.end_ms,
                        segment.transcript,
                        json.dumps(payload["ocr_texts"], ensure_ascii=False),
                        json.dumps(payload["captions"], ensure_ascii=False),
                        json.dumps(payload["frame_refs"], ensure_ascii=False),
                        json.dumps(payload["evidence"], ensure_ascii=False),
                        now,
                    ),
                )
        return self.get_video_context(clean_context_id)  # type: ignore[return-value]

    def get_video_context(self, context_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM video_contexts WHERE context_id = ?", (context_id,)).fetchone()
        return self._decode_context(row)

    def get_latest_video_context(self, media_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM video_contexts
                WHERE media_id = ?
                ORDER BY created_at DESC, context_id DESC LIMIT 1
                """,
                (media_id,),
            ).fetchone()
        return self._decode_context(row)

    def list_video_segments(self, context_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM video_segments WHERE context_id = ? ORDER BY segment_index",
                (context_id,),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            for source, target in (
                ("ocr_json", "ocr_texts"),
                ("captions_json", "captions"),
                ("frame_refs_json", "frame_refs"),
                ("evidence_json", "evidence"),
            ):
                item[target] = json.loads(item.pop(source) or "[]")
            result.append(item)
        return result

    @staticmethod
    def _decode_task(row: Any) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        item = dict(row)
        try:
            item["checkpoint"] = json.loads(item.pop("checkpoint_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            item["checkpoint"] = {}
        return item

    @staticmethod
    def _decode_context(row: Any) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        item = dict(row)
        try:
            item["context"] = json.loads(item.pop("context_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            item["context"] = {}
        return item

    @staticmethod
    def _digest(content: bytes) -> str:
        return hashlib.sha256(content or b"").hexdigest()

    @classmethod
    def digest_bytes(cls, content: bytes) -> str:
        return cls._digest(content)

    @staticmethod
    def _media_id(value: Optional[str]) -> str:
        media_id = (value or str(uuid.uuid4())).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", media_id):
            raise ValueError("media_id contains unsupported characters")
        return media_id

    @classmethod
    def _safe_suffix(cls, *, filename: str, content_type: str = "") -> str:
        suffix = Path(filename or "").suffix.lower()
        if cls._is_safe_suffix(suffix):
            return suffix
        guessed = mimetypes.guess_extension((content_type or "").split(";")[0].strip())
        return guessed.lower() if cls._is_safe_suffix(guessed or "") else ""

    @staticmethod
    def _is_safe_suffix(suffix: str) -> bool:
        return bool(re.fullmatch(r"\.[a-z0-9]{1,12}", suffix or ""))
