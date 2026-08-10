from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

from core.relational_db import connect as relational_connect


class DocumentStore:
    """Relational store for document metadata and task state (MySQL in production)."""

    DOCUMENT_FIELDS = {
        "title",
        "original_filename",
        "file_type",
        "file_path",
        "status",
        "chunk_count",
        "summary",
        "keywords_json",
        "failed_stage",
        "error_message",
        "error_code",
        "user_id",
        "tenant_id",
    }
    TASK_FIELDS = {
        "status",
        "progress",
        "attempts",
        "result_json",
        "failed_stage",
        "error_message",
        "error_code",
    }

    def __init__(self, db_path: str = "./data/docflow/relational.db"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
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
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    original_filename TEXT NOT NULL,
                    file_type TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    user_id TEXT NOT NULL DEFAULT 'legacy',
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    conv_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    summary TEXT,
                    keywords_json TEXT,
                    failed_stage TEXT,
                    error_message TEXT,
                    error_code TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS document_chunks (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    chroma_id TEXT NOT NULL,
                    text_preview TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_document_chunks_doc
                    ON document_chunks(doc_id, chunk_index);

                CREATE TABLE IF NOT EXISTS document_artifacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id TEXT NOT NULL,
                    artifact_type TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    owner_user_id TEXT NOT NULL,
                    path TEXT NOT NULL,
                    checksum TEXT NOT NULL,
                    source_checksum TEXT NOT NULL,
                    schema_version TEXT NOT NULL,
                    parser_version TEXT NOT NULL,
                    retention_until TEXT,
                    encryption_key_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(doc_id, artifact_type),
                    FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_document_artifacts_tenant_doc
                    ON document_artifacts(tenant_id, doc_id);

                CREATE TABLE IF NOT EXISTS document_tasks (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    result_json TEXT,
                    failed_stage TEXT,
                    error_message TEXT,
                    error_code TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_document_tasks_doc
                    ON document_tasks(doc_id, created_at);

                CREATE TABLE IF NOT EXISTS document_session_links (
                    doc_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    conv_id TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'manual',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(doc_id, tenant_id, user_id, conv_id),
                    FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_document_session_links_scope
                    ON document_session_links(tenant_id, user_id, conv_id, created_at);

                CREATE TABLE IF NOT EXISTS skill_invocations (
                    id TEXT PRIMARY KEY,
                    task_id TEXT,
                    skill_name TEXT NOT NULL,
                    input_hash TEXT,
                    status TEXT NOT NULL,
                    latency_ms REAL NOT NULL DEFAULT 0,
                    error_message TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS react_tool_traces (
                    id TEXT PRIMARY KEY,
                    request_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    conv_id TEXT NOT NULL,
                    doc_id TEXT,
                    step_index INTEGER NOT NULL,
                    tool_name TEXT NOT NULL,
                    decision_reason TEXT,
                    params_json TEXT,
                    status TEXT NOT NULL,
                    observation TEXT,
                    result_json TEXT,
                    error_message TEXT,
                    latency_ms REAL NOT NULL DEFAULT 0,
                    cached INTEGER NOT NULL DEFAULT 0,
                    reranked INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_react_tool_traces_request
                    ON react_tool_traces(request_id, step_index);

                CREATE INDEX IF NOT EXISTS idx_react_tool_traces_conv
                    ON react_tool_traces(user_id, conv_id, created_at);

                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    doc_id TEXT,
                    summary TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                -- R-AUD01: 统一决策记录表
                CREATE TABLE IF NOT EXISTS decision_records (
                    trace_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    timestamp TEXT NOT NULL,
                    total_duration_ms REAL NOT NULL DEFAULT 0,
                    steps_json TEXT NOT NULL,
                    final_output TEXT NOT NULL DEFAULT '',
                    confidence_score REAL NOT NULL DEFAULT 0,
                    human_review_triggered INTEGER NOT NULL DEFAULT 0,
                    model_version TEXT NOT NULL DEFAULT '',
                    agent_type TEXT NOT NULL DEFAULT '',
                    guardrail_checks_json TEXT NOT NULL DEFAULT '[]',
                    compliance_flags_json TEXT NOT NULL DEFAULT '[]',
                    content_hash TEXT NOT NULL DEFAULT '',
                    prev_record_hash TEXT NOT NULL DEFAULT '',
                    signature TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'finalized',
                    created_at TEXT NOT NULL,
                    tier TEXT NOT NULL DEFAULT 'hot'
                );

                CREATE INDEX IF NOT EXISTS idx_decision_records_session
                    ON decision_records(session_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_decision_records_user
                    ON decision_records(user_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_decision_records_tier
                    ON decision_records(tier, created_at);
                CREATE INDEX IF NOT EXISTS idx_decision_records_hash
                    ON decision_records(content_hash);
                """
            )
            self._ensure_column(conn, "documents", "failed_stage", "TEXT")
            self._ensure_column(conn, "documents", "error_code", "TEXT")
            self._ensure_column(conn, "documents", "user_id", "TEXT NOT NULL DEFAULT 'legacy'")
            self._ensure_column(conn, "documents", "tenant_id", "TEXT NOT NULL DEFAULT 'default'")
            # Kept for old SQLite files only. New code stores conversation
            # membership in document_session_links so one document can appear
            # in many conversations.
            self._ensure_column(conn, "documents", "conv_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "document_tasks", "failed_stage", "TEXT")
            self._ensure_column(conn, "document_tasks", "error_code", "TEXT")
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_documents_owner
                    ON documents(tenant_id, user_id, created_at)
                """
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO document_session_links (
                    doc_id, user_id, tenant_id, conv_id, source, created_at
                )
                SELECT id, user_id, tenant_id, conv_id, 'legacy-conv', created_at
                FROM documents
                WHERE COALESCE(conv_id, '') <> ''
                """
            )

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, declaration: str) -> None:
        columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")

    def create_document(
        self,
        *,
        doc_id: str,
        title: str,
        original_filename: str,
        file_type: str,
        file_path: str,
        status: str = "uploaded",
        user_id: str = "legacy",
        tenant_id: str = "default",
        conv_id: str = "",
    ) -> Dict[str, Any]:
        now = self._now()
        clean_user_id = (user_id or "legacy").strip() or "legacy"
        clean_tenant_id = (tenant_id or "default").strip() or "default"
        clean_conv_id = (conv_id or "").strip()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO documents (
                    id, title, original_filename, file_type, file_path,
                    user_id, tenant_id, conv_id, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc_id,
                    title,
                    original_filename,
                    file_type,
                    file_path,
                    clean_user_id,
                    clean_tenant_id,
                    "",
                    status,
                    now,
                    now,
                ),
            )
            if clean_conv_id:
                self._link_document(
                    conn,
                    doc_id=doc_id,
                    user_id=clean_user_id,
                    tenant_id=clean_tenant_id,
                    conv_id=clean_conv_id,
                    source="upload",
                    created_at=now,
                )
        return self.get_document(doc_id)  # type: ignore[return-value]

    def get_document(self, doc_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return self._row_to_dict(row)

    def list_documents(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        conv_id: Optional[str] = None,
        scope: str = "session",
        include_legacy: bool = False,
    ) -> List[Dict[str, Any]]:
        clean_limit = min(200, max(1, int(limit)))
        clean_offset = max(0, int(offset))
        clean_scope = (scope or "session").strip().lower()
        clean_user_id = (user_id or "").strip()
        clean_tenant_id = (tenant_id or "").strip() or "default"
        clean_conv_id = (conv_id or "").strip()

        where: List[str] = []
        join_values: List[Any] = []
        where_values: List[Any] = []
        joins = ""

        if clean_user_id and clean_scope != "session":
            owner_clause = "(d.user_id = ? AND d.tenant_id = ?)"
            owner_values: List[Any] = [clean_user_id, clean_tenant_id]
            if include_legacy:
                owner_clause = f"({owner_clause} OR (d.user_id = 'legacy' AND d.tenant_id = 'default'))"
            where.append(owner_clause)
            where_values.extend(owner_values)

        if clean_scope == "session":
            if clean_conv_id:
                joins = """
                INNER JOIN document_session_links l
                    ON l.doc_id = d.id
                    AND l.user_id = ?
                    AND l.tenant_id = ?
                    AND l.conv_id = ?
                """
                join_values = [clean_user_id, clean_tenant_id, clean_conv_id]
            else:
                # 无 conv_id 时回退到 user scope，避免刷新后文档列表为空
                clean_scope = "user"
                if clean_user_id:
                    owner_clause = "(d.user_id = ? AND d.tenant_id = ?)"
                    owner_values = [clean_user_id, clean_tenant_id]
                    if include_legacy:
                        owner_clause = f"({owner_clause} OR (d.user_id = 'legacy' AND d.tenant_id = 'default'))"
                    where.append(owner_clause)
                    where_values.extend(owner_values)
        elif clean_scope == "user":
            pass
        elif clean_scope == "legacy":
            where.append("d.user_id = 'legacy'")
            where.append("d.tenant_id = 'default'")
        else:
            raise ValueError(f"unsupported document scope: {scope}")

        attached_select = "COALESCE(l.conv_id, '') AS attached_conv_id" if joins else "'' AS attached_conv_id"
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    d.id,
                    d.title,
                    d.original_filename,
                    d.file_type,
                    d.status,
                    d.chunk_count,
                    d.failed_stage,
                    d.error_message,
                    d.user_id,
                    d.tenant_id,
                    d.conv_id,
                    {attached_select},
                    d.created_at,
                    d.updated_at
                FROM documents d
                {joins}
                {clause}
                ORDER BY d.created_at DESC, d.id ASC
                LIMIT ? OFFSET ?
                """,
                [*join_values, *where_values, clean_limit, clean_offset],
            ).fetchall()
        return [dict(row) for row in rows]

    def list_session_document_ids(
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
                SELECT doc_id
                FROM document_session_links
                WHERE user_id = ? AND tenant_id = ? AND conv_id = ?
                ORDER BY created_at DESC, doc_id ASC
                """,
                (clean_user_id, clean_tenant_id, clean_conv_id),
            ).fetchall()
        return [str(row["doc_id"]) for row in rows]

    def link_document_to_session(
        self,
        *,
        doc_id: str,
        user_id: str,
        tenant_id: str = "default",
        conv_id: str,
        source: str = "manual",
    ) -> Optional[Dict[str, Any]]:
        doc = self.get_document(doc_id)
        if doc is None:
            return None
        now = self._now()
        with self._connect() as conn:
            self._link_document(
                conn,
                doc_id=doc_id,
                user_id=(user_id or "anonymous").strip() or "anonymous",
                tenant_id=(tenant_id or "default").strip() or "default",
                conv_id=(conv_id or "").strip(),
                source=(source or "manual").strip() or "manual",
                created_at=now,
            )
        return self.get_document(doc_id)

    def has_document_access(
        self,
        doc_id: str,
        *,
        user_id: str,
        tenant_id: str = "default",
        conv_id: Optional[str] = None,
        allow_legacy: bool = False,
        require_session_link: bool = False,
    ) -> bool:
        clean_user_id = (user_id or "").strip()
        clean_tenant_id = (tenant_id or "default").strip() or "default"
        clean_conv_id = (conv_id or "").strip()
        if not clean_user_id:
            return False
        with self._connect() as conn:
            doc = conn.execute(
                "SELECT user_id, tenant_id, conv_id FROM documents WHERE id = ?",
                (doc_id,),
            ).fetchone()
            if doc is None:
                return False
            owner_match = doc["user_id"] == clean_user_id and doc["tenant_id"] == clean_tenant_id
            legacy_match = allow_legacy and doc["user_id"] == "legacy" and doc["tenant_id"] == "default"
            if not require_session_link:
                return owner_match or legacy_match
            if not clean_conv_id:
                return False
            linked = conn.execute(
                """
                SELECT 1 FROM document_session_links
                WHERE doc_id = ? AND user_id = ? AND tenant_id = ? AND conv_id = ?
                LIMIT 1
                """,
                (doc_id, clean_user_id, clean_tenant_id, clean_conv_id),
            ).fetchone()
            return linked is not None

    def update_document(self, doc_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        clean = {k: v for k, v in fields.items() if k in self.DOCUMENT_FIELDS}
        if not clean:
            return self.get_document(doc_id)
        clean["updated_at"] = self._now()
        assignments = ", ".join(f"{k} = ?" for k in clean)
        values = list(clean.values()) + [doc_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE documents SET {assignments} WHERE id = ?", values)
        return self.get_document(doc_id)

    @staticmethod
    def _link_document(
        conn: sqlite3.Connection,
        *,
        doc_id: str,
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
            INSERT OR IGNORE INTO document_session_links (
                doc_id, user_id, tenant_id, conv_id, source, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                doc_id,
                (user_id or "anonymous").strip() or "anonymous",
                (tenant_id or "default").strip() or "default",
                clean_conv_id,
                (source or "manual").strip() or "manual",
                created_at,
            ),
        )

    def create_task(
        self,
        *,
        task_id: str,
        doc_id: str,
        task_type: str,
        status: str = "queued",
        progress: int = 0,
    ) -> Dict[str, Any]:
        now = self._now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO document_tasks (
                    id, doc_id, task_type, status, progress, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, doc_id, task_type, status, progress, now, now),
            )
        return self.get_task(task_id)  # type: ignore[return-value]

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM document_tasks WHERE id = ?", (task_id,)).fetchone()
        return self._row_to_dict(row)

    def update_task(self, task_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        clean = {k: v for k, v in fields.items() if k in self.TASK_FIELDS}
        if "result_json" in clean and not isinstance(clean["result_json"], str) and clean["result_json"] is not None:
            clean["result_json"] = json.dumps(clean["result_json"], ensure_ascii=False)
        if not clean:
            return self.get_task(task_id)
        clean["updated_at"] = self._now()
        assignments = ", ".join(f"{k} = ?" for k in clean)
        values = list(clean.values()) + [task_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE document_tasks SET {assignments} WHERE id = ?", values)
        return self.get_task(task_id)

    def add_chunks(self, doc_id: str, chunks: Iterable[Dict[str, Any]]) -> None:
        now = self._now()
        rows = [
            (
                item["id"],
                doc_id,
                int(item["chunk_index"]),
                item["chroma_id"],
                item.get("text_preview", ""),
                now,
            )
            for item in chunks
        ]
        with self._connect() as conn:
            conn.execute("DELETE FROM document_chunks WHERE doc_id = ?", (doc_id,))
            conn.executemany(
                """
                INSERT INTO document_chunks (
                    id, doc_id, chunk_index, chroma_id, text_preview, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

    def list_chunks(self, doc_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM document_chunks
                WHERE doc_id = ?
                ORDER BY chunk_index ASC
                """,
                (doc_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def upsert_document_artifact(
        self,
        *,
        doc_id: str,
        artifact_type: str,
        tenant_id: str,
        owner_user_id: str,
        path: str,
        checksum: str,
        source_checksum: str,
        schema_version: str,
        parser_version: str,
        retention_until: Optional[str] = None,
        encryption_key_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = self._now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO document_artifacts (
                    doc_id, artifact_type, tenant_id, owner_user_id, path,
                    checksum, source_checksum, schema_version, parser_version,
                    retention_until, encryption_key_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id, artifact_type) DO UPDATE SET
                    tenant_id=excluded.tenant_id,
                    owner_user_id=excluded.owner_user_id,
                    path=excluded.path,
                    checksum=excluded.checksum,
                    source_checksum=excluded.source_checksum,
                    schema_version=excluded.schema_version,
                    parser_version=excluded.parser_version,
                    retention_until=excluded.retention_until,
                    encryption_key_id=excluded.encryption_key_id,
                    updated_at=excluded.updated_at
                """,
                (
                    doc_id, artifact_type, tenant_id, owner_user_id, path,
                    checksum, source_checksum, schema_version, parser_version,
                    retention_until, encryption_key_id, now, now,
                ),
            )
        artifact = self.get_document_artifact(doc_id, artifact_type)
        if artifact is None:  # pragma: no cover - defensive database invariant
            raise RuntimeError("failed to persist document artifact")
        return artifact

    def get_document_artifact(self, doc_id: str, artifact_type: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM document_artifacts WHERE doc_id = ? AND artifact_type = ?",
                (doc_id, artifact_type),
            ).fetchone()
        return self._row_to_dict(row)

    def delete_document_artifacts(self, doc_id: str) -> int:
        from storage.workbook_artifact import delete_workbook_artifact

        doc = self.get_document(doc_id)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM document_artifacts WHERE doc_id = ?", (doc_id,)
            ).fetchall()
        deleted = 0
        for row in rows:
            artifact = dict(row)
            if artifact.get("artifact_type") == "workbook_mysql" and doc:
                if delete_workbook_artifact(str(artifact.get("path") or "")):
                    deleted += 1
        with self._connect() as conn:
            conn.execute("DELETE FROM document_artifacts WHERE doc_id = ?", (doc_id,))
        return deleted

    def delete_document(self, doc_id: str, *, delete_original: bool = False) -> bool:
        doc = self.get_document(doc_id)
        if not doc:
            return False
        self.delete_document_artifacts(doc_id)
        with self._connect() as conn:
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        if delete_original:
            from storage.document_paths import document_original_path, legacy_document_original_path

            original = Path(str(doc.get("file_path") or "")).resolve()
            expected = {
                document_original_path(
                    tenant_id=str(doc.get("tenant_id") or "default"),
                    doc_id=doc_id,
                    file_type=str(doc.get("file_type") or "bin"),
                ).resolve(),
                legacy_document_original_path(
                    doc_id=doc_id,
                    file_type=str(doc.get("file_type") or "bin"),
                ).resolve(),
            }
            if original in expected and original.is_file():
                original.unlink()
                try:
                    original.parent.rmdir()
                    original.parent.parent.rmdir()
                except OSError:
                    pass
        return True

    def purge_expired_document_artifacts(self, *, now: Optional[str] = None) -> int:
        """Delete expired server-owned artifacts without touching source documents."""
        from storage.workbook_artifact import delete_workbook_artifact

        cutoff = now or self._now()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT a.*, d.tenant_id AS document_tenant
                FROM document_artifacts a
                JOIN documents d ON d.id = a.doc_id
                WHERE a.retention_until IS NOT NULL AND a.retention_until <= ?
                """,
                (cutoff,),
            ).fetchall()
        purged = 0
        for row in rows:
            artifact = dict(row)
            if artifact.get("artifact_type") == "workbook_mysql":
                delete_workbook_artifact(str(artifact.get("path") or ""))
            with self._connect() as conn:
                cursor = conn.execute(
                    "DELETE FROM document_artifacts WHERE doc_id = ? AND artifact_type = ?",
                    (artifact["doc_id"], artifact["artifact_type"]),
                )
                purged += int(cursor.rowcount or 0)
        return purged

    def record_skill_invocation(
        self,
        *,
        invocation_id: str,
        skill_name: str,
        status: str,
        task_id: Optional[str] = None,
        input_hash: Optional[str] = None,
        latency_ms: float = 0.0,
        error_message: Optional[str] = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO skill_invocations (
                    id, task_id, skill_name, input_hash, status,
                    latency_ms, error_message, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    invocation_id,
                    task_id,
                    skill_name,
                    input_hash,
                    status,
                    latency_ms,
                    error_message,
                    self._now(),
                ),
            )

    def record_react_tool_trace(
        self,
        *,
        id: str,
        request_id: str,
        user_id: str,
        conv_id: str,
        step_index: int,
        tool_name: str,
        decision_reason: str,
        params: Dict[str, Any],
        success: bool,
        observation: str,
        result_data: Any = None,
        doc_id: Optional[str] = None,
        error: Optional[str] = None,
        latency_ms: float = 0.0,
        cached: bool = False,
        reranked: bool = False,
        **_: Any,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO react_tool_traces (
                    id, request_id, user_id, conv_id, doc_id, step_index,
                    tool_name, decision_reason, params_json, status,
                    observation, result_json, error_message, latency_ms,
                    cached, reranked, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    id,
                    request_id,
                    user_id,
                    conv_id,
                    doc_id,
                    int(step_index),
                    tool_name,
                    decision_reason,
                    json.dumps(params or {}, ensure_ascii=False, default=str),
                    "success" if success else "failed",
                    observation,
                    json.dumps(result_data, ensure_ascii=False, default=str) if result_data is not None else None,
                    error,
                    float(latency_ms),
                    1 if cached else 0,
                    1 if reranked else 0,
                    self._now(),
                ),
            )

    def list_react_tool_traces(
        self,
        *,
        request_id: Optional[str] = None,
        user_id: Optional[str] = None,
        conv_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        where, values = [], []
        if request_id:
            where.append("request_id = ?")
            values.append(request_id)
        if user_id:
            where.append("user_id = ?")
            values.append(user_id)
        if conv_id:
            where.append("conv_id = ?")
            values.append(conv_id)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        values.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM react_tool_traces
                {clause}
                ORDER BY created_at DESC, step_index ASC
                LIMIT ?
                """,
                values,
            ).fetchall()
        return [dict(row) for row in rows]

    # ── R-AUD01: DecisionRecord CRUD ──────────────────────────────────────

    def insert_decision_record(self, record: Any) -> None:
        """写入一条已 finalize 的决策记录。不可 UPDATE，不可 DELETE。"""
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT status FROM decision_records WHERE trace_id = ?",
                (record.trace_id,),
            ).fetchone()
            if existing and existing["status"] == "finalized":
                raise ValueError(
                    f"DecisionRecord {record.trace_id} 已 finalize，不可覆盖"
                )

            conn.execute(
                """INSERT OR REPLACE INTO decision_records
                (trace_id, session_id, user_id, tenant_id, timestamp,
                 total_duration_ms, steps_json, final_output, confidence_score,
                 human_review_triggered, model_version, agent_type,
                 guardrail_checks_json, compliance_flags_json,
                 content_hash, prev_record_hash, signature, status, created_at, tier)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record.trace_id,
                    record.session_id,
                    record.user_id,
                    record.tenant_id,
                    record.timestamp,
                    record.total_duration_ms,
                    json.dumps([s.to_dict() for s in record.steps], ensure_ascii=False, default=str),
                    record.final_output,
                    record.confidence_score,
                    1 if record.human_review_triggered else 0,
                    record.model_version,
                    record.agent_type,
                    json.dumps([g.to_dict() for g in record.guardrail_checks], ensure_ascii=False, default=str),
                    json.dumps(record.compliance_flags, ensure_ascii=False),
                    record.content_hash,
                    record.prev_record_hash,
                    record.signature,
                    "finalized",
                    self._now(),
                    "hot",
                ),
            )

    def get_decision_record(self, trace_id: str) -> Optional[Dict[str, Any]]:
        """按 trace_id 查询单条决策记录。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM decision_records WHERE trace_id = ?",
                (trace_id,),
            ).fetchone()
        if row is None:
            return None
        record = dict(row)
        record["steps"] = json.loads(record.get("steps_json", "[]"))
        record["guardrail_checks"] = json.loads(record.get("guardrail_checks_json", "[]"))
        record["compliance_flags"] = json.loads(record.get("compliance_flags_json", "[]"))
        record["human_review_triggered"] = bool(record.get("human_review_triggered", 0))
        return record

    def list_decision_records(
        self,
        *,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        tier: str = "hot",
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """按条件查询决策记录列表。"""
        where, values = [], []
        if user_id:
            where.append("user_id = ?")
            values.append(user_id)
        if session_id:
            where.append("session_id = ?")
            values.append(session_id)
        if date_from:
            where.append("created_at >= ?")
            values.append(date_from)
        if date_to:
            where.append("created_at <= ?")
            values.append(date_to)
        if tier:
            where.append("tier = ?")
            values.append(tier)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        values.extend([max(1, int(limit)), max(0, int(offset))])
        with self._connect() as conn:
            rows = conn.execute(
                f"""SELECT * FROM decision_records
                {clause}
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?""",
                values,
            ).fetchall()
        records = []
        for row in rows:
            record = dict(row)
            record["steps"] = json.loads(record.get("steps_json", "[]"))
            record["guardrail_checks"] = json.loads(record.get("guardrail_checks_json", "[]"))
            record["compliance_flags"] = json.loads(record.get("compliance_flags_json", "[]"))
            record["human_review_triggered"] = bool(record.get("human_review_triggered", 0))
            records.append(record)
        return records

    def get_prev_record_hash(self, before_trace_id: str) -> str:
        """获取指定 trace_id 之前的最新一条 finalized 记录的 content_hash。"""
        with self._connect() as conn:
            row = conn.execute(
                """SELECT content_hash FROM decision_records
                   WHERE created_at < (SELECT created_at FROM decision_records WHERE trace_id = ?)
                   AND status = 'finalized'
                   ORDER BY created_at DESC
                   LIMIT 1""",
                (before_trace_id,),
            ).fetchone()
        return row["content_hash"] if row else ""

    def is_record_finalized(self, trace_id: str) -> bool:
        """检查记录是否已 finalized。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT status FROM decision_records WHERE trace_id = ?",
                (trace_id,),
            ).fetchone()
        return row is not None and row["status"] == "finalized"

    def verify_hash_chain(self, from_trace_id: str, to_trace_id: str = "") -> Dict[str, Any]:
        """验证从 from 到 to 的哈希链完整性。"""
        target = to_trace_id or from_trace_id
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT trace_id, content_hash, prev_record_hash
                   FROM decision_records
                   WHERE created_at >= (SELECT created_at FROM decision_records WHERE trace_id = ?)
                     AND created_at <= (SELECT created_at FROM decision_records WHERE trace_id = ?)
                   ORDER BY created_at ASC""",
                (from_trace_id, target),
            ).fetchall()

        for i in range(1, len(rows)):
            current = rows[i]
            previous = rows[i - 1]
            if current["prev_record_hash"] != previous["content_hash"]:
                return {
                    "valid": False,
                    "broken_at": current["trace_id"],
                    "expected": previous["content_hash"],
                    "actual": current["prev_record_hash"],
                    "message": f"哈希链在 {current['trace_id']} 处断裂",
                }

        return {"valid": True, "chain_length": len(rows)}
