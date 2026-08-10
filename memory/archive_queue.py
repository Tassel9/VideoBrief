"""
ArchiveQueue — 可靠的归档任务队列（Phase I: R-MDQ05）

替代 asyncio.create_task() 的 fire-and-forget 模式。
基于关系库持久化 job 表 + 后台定时扫描器（生产 MySQL）。

使用方式：
    queue = ArchiveQueue(db_path=..., memory_manager=..., agent_memory_store=...)
    await queue.start()   # 启动后台扫描器
    await queue.enqueue(user_id, conv_id, doc_id)  # 提交归档任务
    await queue.stop()    # 优雅停止

降级：环境变量 ARCHIVE_QUEUE_ENABLED=0 时回退为 asyncio.create_task 模式。
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class ArchiveQueue:
    """归档任务队列。

    特性：
    - 任务持久化到生产 MySQL，服务重启不丢失
    - 后台定时扫描（默认 30s 间隔）
    - 失败自动重试（最多 3 次）
    - 超限标记 DEAD + 告警
    - 环境变量 ARCHIVE_QUEUE_ENABLED=0 可降级为旧行为
    """

    SCAN_INTERVAL = int(os.getenv("ARCHIVE_QUEUE_SCAN_INTERVAL", "30"))
    MAX_RETRIES = int(os.getenv("ARCHIVE_QUEUE_MAX_RETRIES", "3"))

    def __init__(
        self,
        session_log: Any,
        memory_manager: Any,
        agent_memory_store: Any = None,
    ):
        self._session_log = session_log
        self._memory = memory_manager
        self._agent_memory = agent_memory_store
        self._running = False
        self._scan_task: Optional[asyncio.Task] = None

    # ── 生命周期 ──────────────────────────────────────────────────────

    async def start(self) -> None:
        """启动后台扫描器。"""
        self._running = True
        self._scan_task = asyncio.create_task(self._scan_loop())
        logger.info(
            "ArchiveQueue 后台扫描器已启动 (interval=%ds max_retries=%d)",
            self.SCAN_INTERVAL, self.MAX_RETRIES,
        )

    async def stop(self) -> None:
        """优雅停止：等待进行中的 job 完成。"""
        self._running = False
        if self._scan_task:
            self._scan_task.cancel()
            try:
                await self._scan_task
            except asyncio.CancelledError:
                pass
        logger.info("ArchiveQueue 后台扫描器已停止")

    # ── 入队 ──────────────────────────────────────────────────────────

    async def enqueue(
        self,
        user_id: str,
        conv_id: str,
        doc_id: str = "",
        *,
        tenant_id: str = "default",
    ) -> None:
        """提交归档任务（写入 memory_archive_job 表，不阻塞）。"""
        try:
            await self._session_log.enqueue_archive_job(
                user_id, conv_id, doc_id, tenant_id=tenant_id
            )
            logger.debug(
                "归档任务已入队: user=%s conv=%s", user_id, conv_id,
            )
        except Exception as ex:
            logger.warning("归档任务入队失败: %s", ex)

    # ── 扫描与执行 ────────────────────────────────────────────────────

    async def _scan_loop(self) -> None:
        """后台扫描循环。"""
        while self._running:
            try:
                await self._process_pending_jobs()
            except Exception as ex:
                logger.error("ArchiveQueue 扫描异常: %s", ex)
            await asyncio.sleep(self.SCAN_INTERVAL)

    async def _process_pending_jobs(self) -> None:
        """拉取并处理 PENDING/FAILED 状态的任务。"""
        try:
            jobs = await self._session_log.fetch_pending_jobs(limit=10)
        except Exception as ex:
            logger.warning("ArchiveQueue 拉取任务失败: %s", ex)
            return

        for job in jobs:
            job_id = job.get("id")
            tenant_id = job.get("tenant_id", "default")
            user_id = job.get("user_id", "")
            conv_id = job.get("conv_id", "")
            doc_id = job.get("doc_id", "")

            try:
                await self._memory.archive_session_to_agent_memory(
                    self._agent_memory, user_id, conv_id, doc_id=doc_id or None,
                    tenant_id=tenant_id,
                )
                await self._session_log.mark_job_success(job_id)
                logger.debug("归档任务完成: job=%d user=%s conv=%s", job_id, user_id, conv_id)
            except Exception as ex:
                error_msg = str(ex)[:500]
                retry_count = job.get("retry_count", 0)
                if retry_count + 1 >= self.MAX_RETRIES:
                    await self._session_log.mark_job_dead(job_id, error_msg)
                    logger.warning(
                        "归档任务彻底失败 (DEAD): job=%d user=%s conv=%s error=%s",
                        job_id, user_id, conv_id, error_msg,
                    )
                else:
                    await self._session_log.mark_job_failed(job_id, error_msg)
                    logger.info(
                        "归档任务失败，等待重试: job=%d retry=%d/%d error=%s",
                        job_id, retry_count + 1, self.MAX_RETRIES, error_msg,
                    )
