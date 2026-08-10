"""
SessionLog — 短期记忆关系型持久化存储

为 MemoryManager 提供消息的权威持久化存储，解决 Redis 单点问题。
Redis 降级为纯缓存层，生产 MySQL 为权威数据源。

设计原则：
  - 异步安全：通过 loop.run_in_executor 包装同步关系库访问，避免阻塞事件循环
  - 幂等写入：UNIQUE(user_id, conv_id, message_index) 保证重复写入不报错
  - 写入失败不阻塞：所有写操作 catch 异常，记录告警后静默跳过
  - 后端边界：生产使用 MySQL；SQLite 仅由显式测试适配器使用
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from core.relational_db import connect as relational_connect, relational_hint_path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class SessionLog:
    """短期记忆关系型持久化存储（生产 MySQL）。

    线程安全：所有 DB 操作通过 loop.run_in_executor 在默认线程池中执行。
    """

    _TABLE_DDL = """
        CREATE TABLE IF NOT EXISTS session_message_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_id TEXT NOT NULL DEFAULT 'default',
            user_id TEXT NOT NULL,
            conv_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            message_index INTEGER NOT NULL,
            content_hash TEXT NOT NULL,
            archived_status TEXT NOT NULL DEFAULT 'PENDING',
            created_at REAL NOT NULL,
            UNIQUE(user_id, conv_id, message_index)
        )
    """

    _INDEX_DDL = """
        CREATE INDEX IF NOT EXISTS idx_session_msg_lookup
            ON session_message_log(user_id, conv_id, message_index)
    """

    def __init__(self, db_path: str = ""):
        self._db_path = db_path or relational_hint_path()
        self._init_db()

    # ── 内部：数据库连接与初始化 ──────────────────────────────────────

    def _connect(self) -> sqlite3.Connection:
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = relational_connect(self._db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(self._TABLE_DDL)
                conn.execute(self._INDEX_DDL)
                conn.execute(self._CARDS_TABLE_DDL)
                conn.execute(self._CARDS_INDEX_DDL)
                conn.execute(self._ARCHIVE_JOB_TABLE_DDL)
                conn.execute(self._ARCHIVE_JOB_INDEX_DDL)

    @staticmethod
    def _content_hash(content: str) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]

    # ── 异步包装 ──────────────────────────────────────────────────────

    async def _run_in_executor(self, func, *args):
        """在默认线程池中执行同步关系库操作。"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, func, *args)

    # ── 写入 API ──────────────────────────────────────────────────────

    def _insert_sync(
        self,
        user_id: str,
        conv_id: str,
        role: str,
        content: str,
        message_index: int,
    ) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO session_message_log
                        (user_id, conv_id, role, content, message_index, content_hash, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id, conv_id, role, content, message_index,
                        self._content_hash(content), time.time(),
                    ),
                )

    async def insert_message(
        self,
        user_id: str,
        conv_id: str,
        role: str,
        content: str,
        message_index: int,
    ) -> None:
        """幂等写入一条消息。已存在的 (user_id, conv_id, message_index) 自动跳过。"""
        try:
            await self._run_in_executor(
                self._insert_sync, user_id, conv_id, role, content, message_index
            )
        except Exception as ex:
            logger.warning("session_log insert_message 失败（不影响请求）: %s", ex)

    # ── 读取 API ──────────────────────────────────────────────────────

    def _get_messages_sync(
        self, user_id: str, conv_id: str, limit: int = 100, offset: int = 0
    ) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT role, content, message_index, content_hash, archived_status, created_at
                FROM session_message_log
                WHERE user_id = ? AND conv_id = ?
                ORDER BY message_index ASC
                LIMIT ? OFFSET ?
                """,
                (user_id, conv_id, limit, offset),
            ).fetchall()
            return [dict(r) for r in rows]

    async def get_messages(
        self, user_id: str, conv_id: str, limit: int = 100, offset: int = 0
    ) -> List[Dict[str, Any]]:
        """按 message_index 升序读取消息。"""
        try:
            return await self._run_in_executor(
                self._get_messages_sync, user_id, conv_id, limit, offset
            )
        except Exception as ex:
            logger.warning("session_log get_messages 失败: %s", ex)
            return []

    def _get_message_range_sync(
        self, user_id: str, conv_id: str, start_index: int, end_index: int
    ) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT role, content, message_index, content_hash, created_at
                FROM session_message_log
                WHERE user_id = ? AND conv_id = ?
                  AND message_index >= ? AND message_index <= ?
                ORDER BY message_index ASC
                """,
                (user_id, conv_id, start_index, end_index),
            ).fetchall()
            return [dict(r) for r in rows]

    async def get_message_range(
        self, user_id: str, conv_id: str, start_index: int, end_index: int
    ) -> List[Dict[str, Any]]:
        """按 message_index 区间读取。用于从 ChromaDB range 引用恢复原文。"""
        try:
            return await self._run_in_executor(
                self._get_message_range_sync, user_id, conv_id, start_index, end_index
            )
        except Exception as ex:
            logger.warning("session_log get_message_range 失败: %s", ex)
            return []

    def _get_message_count_sync(self, user_id: str, conv_id: str) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) as cnt FROM session_message_log WHERE user_id = ? AND conv_id = ?",
                (user_id, conv_id),
            ).fetchone()
            return row["cnt"] if row else 0

    async def get_message_count(self, user_id: str, conv_id: str) -> int:
        """获取会话消息总数。"""
        try:
            return await self._run_in_executor(
                self._get_message_count_sync, user_id, conv_id
            )
        except Exception as ex:
            logger.warning("session_log get_message_count 失败: %s", ex)
            return 0

    # ── 归档标记 ──────────────────────────────────────────────────────

    def _mark_archived_sync(self, user_id: str, conv_id: str, message_index: int) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE session_message_log
                    SET archived_status = 'ARCHIVED'
                    WHERE user_id = ? AND conv_id = ? AND message_index = ?
                    """,
                    (user_id, conv_id, message_index),
                )

    async def mark_archived(
        self, user_id: str, conv_id: str, message_index: int
    ) -> None:
        """标记消息已归档。"""
        try:
            await self._run_in_executor(
                self._mark_archived_sync, user_id, conv_id, message_index
            )
        except Exception as ex:
            logger.warning("session_log mark_archived 失败: %s", ex)

    # ── 批量归档标记（Phase F: R-MDQ02）─────────────────────────────

    def _mark_archived_bulk_sync(
        self, user_id: str, conv_id: str, status: str
    ) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE session_message_log
                    SET archived_status = ?
                    WHERE user_id = ? AND conv_id = ?
                    """,
                    (status, user_id, conv_id),
                )

    async def mark_archived_bulk(
        self, user_id: str, conv_id: str, status: str
    ) -> None:
        """批量标记会话所有消息的归档状态。status: SUCCESS | SKIPPED | FAILED。"""
        try:
            await self._run_in_executor(
                self._mark_archived_bulk_sync, user_id, conv_id, status
            )
        except Exception as ex:
            logger.warning("session_log mark_archived_bulk 失败: %s", ex)

    def _get_archived_count_sync(self, user_id: str, conv_id: str) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) as cnt FROM session_message_log
                WHERE user_id = ? AND conv_id = ?
                  AND archived_status = 'SUCCESS'
                """,
                (user_id, conv_id),
            ).fetchone()
            return row["cnt"] if row else 0

    async def get_archived_count(self, user_id: str, conv_id: str) -> int:
        """检查会话是否已归档成功。返回 > 0 表示已归档。"""
        try:
            return await self._run_in_executor(
                self._get_archived_count_sync, user_id, conv_id
            )
        except Exception as ex:
            logger.warning("session_log get_archived_count 失败: %s", ex)
            return 0

    # ── 回合摘要（Phase G: R-MDQ03 session_cards）─────────────────────

    _CARDS_TABLE_DDL = """
        CREATE TABLE IF NOT EXISTS session_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            conv_id TEXT NOT NULL,
            card_type TEXT NOT NULL DEFAULT 'turn_summary',
            summary TEXT NOT NULL,
            message_count INTEGER NOT NULL,
            source_message_range TEXT NOT NULL,
            created_at REAL NOT NULL
        )
    """

    _CARDS_INDEX_DDL = """
        CREATE INDEX IF NOT EXISTS idx_session_cards_lookup
            ON session_cards(user_id, conv_id, created_at DESC)
    """

    async def get_latest_turn_summaries(
        self, user_id: str, conv_id: str, limit: int = 3,
    ) -> List[Dict[str, Any]]:
        """读取最近回合摘要（用于 get_context 恢复）。"""
        try:
            return await self._run_in_executor(
                self._get_latest_turn_summaries_sync, user_id, conv_id, limit,
            )
        except Exception as ex:
            logger.warning("session_log get_latest_turn_summaries 失败: %s", ex)
            return []

    def _insert_turn_summary_sync(
        self, user_id: str, conv_id: str, summary: str,
        message_count: int, source_message_range: str,
    ) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO session_cards
                        (user_id, conv_id, card_type, summary, message_count,
                         source_message_range, created_at)
                    VALUES (?, ?, 'turn_summary', ?, ?, ?, ?)
                    """,
                    (user_id, conv_id, summary, message_count,
                     source_message_range, time.time()),
                )

    async def insert_turn_summary(
        self, user_id: str, conv_id: str, summary: str,
        message_count: int, source_message_range: str,
    ) -> None:
        """写入回合摘要。"""
        try:
            await self._run_in_executor(
                self._insert_turn_summary_sync,
                user_id, conv_id, summary, message_count, source_message_range,
            )
        except Exception as ex:
            logger.warning("session_log insert_turn_summary 失败: %s", ex)

    def _has_turn_summary_sync(
        self, user_id: str, conv_id: str, message_count: int,
    ) -> bool:
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) as cnt FROM session_cards
                WHERE user_id = ? AND conv_id = ?
                  AND message_count = ?
                """,
                (user_id, conv_id, message_count),
            ).fetchone()
            return (row["cnt"] if row else 0) > 0

    async def has_turn_summary(
        self, user_id: str, conv_id: str, message_count: int,
    ) -> bool:
        """幂等检查：是否已有同 message_count 的回合摘要。"""
        try:
            return await self._run_in_executor(
                self._has_turn_summary_sync, user_id, conv_id, message_count,
            )
        except Exception as ex:
            logger.warning("session_log has_turn_summary 失败: %s", ex)
            return False

    def _get_latest_turn_summaries_sync(
        self, user_id: str, conv_id: str, limit: int = 3,
    ) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT summary, message_count, source_message_range, created_at
                FROM session_cards
                WHERE user_id = ? AND conv_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (user_id, conv_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    async def get_latest_turn_summaries(
        self, user_id: str, conv_id: str, limit: int = 3,
    ) -> List[Dict[str, Any]]:
        """读取最近回合摘要（用于 get_context 恢复）。"""
        try:
            return await self._run_in_executor(
                self._get_latest_turn_summaries_sync, user_id, conv_id, limit,
            )
        except Exception as ex:
            logger.warning("session_log get_latest_turn_summaries 失败: %s", ex)
            return []

    # ── 归档任务队列（Phase I: R-MDQ05 memory_archive_job）─────────────

    _ARCHIVE_JOB_TABLE_DDL = """
        CREATE TABLE IF NOT EXISTS memory_archive_job (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            conv_id TEXT NOT NULL,
            doc_id TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'PENDING',
            retry_count INTEGER NOT NULL DEFAULT 0,
            max_retries INTEGER NOT NULL DEFAULT 3,
            last_error TEXT DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
    """

    _ARCHIVE_JOB_INDEX_DDL = """
        CREATE INDEX IF NOT EXISTS idx_archive_job_status
            ON memory_archive_job(status, created_at)
    """

    def _init_archive_job_table(self) -> None:
        """在 _init_db 中追加调用。"""
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(self._ARCHIVE_JOB_TABLE_DDL)
                columns = {
                    str(row[1])
                    for row in conn.execute("PRAGMA table_info(memory_archive_job)").fetchall()
                }
                if "tenant_id" not in columns:
                    conn.execute(
                        "ALTER TABLE memory_archive_job "
                        "ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default'"
                    )
                conn.execute(self._ARCHIVE_JOB_INDEX_DDL)

    def _enqueue_archive_job_sync(
        self, tenant_id: str, user_id: str, conv_id: str, doc_id: str
    ) -> int:
        with closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    """
                    INSERT INTO memory_archive_job
                        (tenant_id, user_id, conv_id, doc_id, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (tenant_id, user_id, conv_id, doc_id, time.time(), time.time()),
                )
                return cur.lastrowid

    async def enqueue_archive_job(
        self,
        user_id: str,
        conv_id: str,
        doc_id: str = "",
        *,
        tenant_id: str = "default",
    ) -> int:
        """提交归档任务（返回 job_id）。"""
        try:
            return await self._run_in_executor(
                self._enqueue_archive_job_sync, tenant_id, user_id, conv_id, doc_id,
            )
        except Exception as ex:
            logger.warning("session_log enqueue_archive_job 失败: %s", ex)
            return -1

    def _fetch_pending_jobs_sync(self, limit: int = 10) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT id, tenant_id, user_id, conv_id, doc_id, retry_count
                FROM memory_archive_job
                WHERE status IN ('PENDING', 'FAILED')
                  AND retry_count < max_retries
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    async def fetch_pending_jobs(self, limit: int = 10) -> List[Dict[str, Any]]:
        """拉取待处理/失败状态的任务。"""
        try:
            return await self._run_in_executor(
                self._fetch_pending_jobs_sync, limit,
            )
        except Exception as ex:
            logger.warning("session_log fetch_pending_jobs 失败: %s", ex)
            return []

    def _mark_job_success_sync(self, job_id: int) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "UPDATE memory_archive_job SET status='SUCCESS', updated_at=? WHERE id=?",
                    (time.time(), job_id),
                )

    async def mark_job_success(self, job_id: int) -> None:
        """标记任务成功。"""
        try:
            await self._run_in_executor(self._mark_job_success_sync, job_id)
        except Exception as ex:
            logger.warning("session_log mark_job_success 失败: %s", ex)

    def _mark_job_failed_sync(self, job_id: int, error: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """UPDATE memory_archive_job
                       SET status='FAILED', retry_count=retry_count+1,
                           last_error=?, updated_at=?
                       WHERE id=?""",
                    (error[:500], time.time(), job_id),
                )

    async def mark_job_failed(self, job_id: int, error: str) -> None:
        """标记任务失败（retry_count++）。"""
        try:
            await self._run_in_executor(self._mark_job_failed_sync, job_id, error)
        except Exception as ex:
            logger.warning("session_log mark_job_failed 失败: %s", ex)

    def _mark_job_dead_sync(self, job_id: int, error: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """UPDATE memory_archive_job
                       SET status='DEAD', last_error=?, updated_at=?
                       WHERE id=?""",
                    (error[:500], time.time(), job_id),
                )

    async def mark_job_dead(self, job_id: int, error: str) -> None:
        """标记任务彻底失败（DEAD，不再重试）。"""
        try:
            await self._run_in_executor(self._mark_job_dead_sync, job_id, error)
        except Exception as ex:
            logger.warning("session_log mark_job_dead 失败: %s", ex)
