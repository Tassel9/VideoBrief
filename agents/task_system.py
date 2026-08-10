"""持久任务系统 (OA3-1, OA3-2, OA3-3)

MySQL-backed 生产任务存储，支持：
  - 任务状态: queued/running/blocked/succeeded/failed/cancelled/timed_out/dead_letter
  - 依赖关系: blocked_by
  - Worker lease / heartbeat 避免重复执行
  - 服务重启后可恢复
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.relational_db import (
    connect as relational_connect,
    operational_errors,
    relational_hint_path,
)

logger = logging.getLogger(__name__)


class TaskStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    BLOCKED = "blocked"
    PAUSED = "paused"           # R-LT06: 用户手动暂停
    WAITING_HUMAN = "waiting_human"
    PAUSING = "pausing"
    RESUMING = "resuming"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    DEAD_LETTER = "dead_letter"


# 终态集合（paused 非终态，可恢复）
TERMINAL_STATUSES = frozenset({
    TaskStatus.SUCCEEDED,
    TaskStatus.FAILED,
    TaskStatus.CANCELLED,
    TaskStatus.TIMED_OUT,
    TaskStatus.DEAD_LETTER,
})


class IdempotencyResult(str, Enum):
    """R-LT03: 步骤级幂等检查结果。"""
    SAFE_TO_EXECUTE = "safe_to_execute"
    ALREADY_COMPLETED = "already_completed"
    SAFE_TO_RETRY = "safe_to_retry"
    PARAMS_MISMATCH = "params_mismatch"
    NEEDS_CONFIRMATION = "needs_confirmation"


@dataclass
class AgentTaskStep:
    """R-LT01: 持久步骤记录——ReAct 循环中每步的状态。"""
    step_id: str
    task_id: str
    step_index: int
    thought: str = ""
    tool_name: str = ""
    tool_params: str = "{}"          # JSON string
    tool_params_hash: str = ""       # SHA256 哈希，幂等检查用
    tool_result: str = ""            # 工具返回结果 JSON
    observation: str = ""            # 观察摘要
    status: str = "pending"          # pending/running/succeeded/failed/skipped
    error: str = ""
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    retry_count: int = 0
    max_retries: int = 3

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_id": self.step_id,
            "task_id": self.task_id,
            "step_index": self.step_index,
            "thought": self.thought,
            "tool_name": self.tool_name,
            "tool_params": self.tool_params,
            "tool_params_hash": self.tool_params_hash,
            "tool_result": self.tool_result,
            "observation": self.observation,
            "status": self.status,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries,
        }


@dataclass
class ResumeContext:
    """R-LT02: 断点恢复上下文。"""
    last_succeeded_step_index: int = 0
    completed_steps: List[AgentTaskStep] = field(default_factory=list)
    pending_step: Optional[AgentTaskStep] = None   # 崩溃残留步骤（status=running）


@dataclass
class AgentTask:
    """持久任务记录。"""
    task_id: str
    parent_task_id: Optional[str]
    conv_id: str
    user_id: str
    agent_id: str
    channel: str
    session_key: str
    title: str
    description: str
    status: TaskStatus
    blocked_by: List[str]
    created_at: float
    updated_at: float
    started_at: Optional[float]
    finished_at: Optional[float]
    input_json: str
    output_json: str
    error: str
    trace_ids: List[str]
    worker_id: str
    lease_expires_at: float
    retry_count: int
    max_retries: int
    priority: int
    tenant_id: str = "default"  # Phase 5: tenant isolation
    paused_at_step: int = 0     # R-LT06: 暂停时所在步骤序号
    run_id: str = ""            # HITL durable run projection

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "parent_task_id": self.parent_task_id,
            "conv_id": self.conv_id,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "channel": self.channel,
            "session_key": self.session_key,
            "title": self.title,
            "description": self.description,
            "status": self.status.value,
            "blocked_by": self.blocked_by,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "input_json": self.input_json,
            "output_json": self.output_json,
            "error": self.error,
            "trace_ids": self.trace_ids,
            "worker_id": self.worker_id,
            "lease_expires_at": self.lease_expires_at,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries,
            "priority": self.priority,
            "paused_at_step": self.paused_at_step,
            "run_id": self.run_id,
        }


class TaskManager:
    """关系型持久任务管理器（生产 MySQL，测试可显式使用 SQLite）。

    特性：
      - worker lease/heartbeat 防重复执行
      - 依赖关系 (blocked_by) 自动解析
      - 失败重试 → dead_letter
      - 服务重启可恢复
    """

    def __init__(
        self,
        db_path: str,
        *,
        worker_id: Optional[str] = None,
        lease_seconds: int = 60,
        heartbeat_interval_seconds: int = 30,
        max_retries: int = 3,
        dead_letter_retries: int = 5,
    ):
        self._db_path = db_path
        self._worker_id = worker_id or f"worker_{uuid.uuid4().hex[:8]}"
        self._lease_seconds = lease_seconds
        self._heartbeat_interval = heartbeat_interval_seconds
        self._max_retries = max_retries
        self._dead_letter_retries = dead_letter_retries
        self._init_db()
        # Ensure the namespaced durable-run tables exist before lease recovery
        # performs run-aware filtering. This migration does not enable HITL.
        from agents.hitl.sqlite_store import HITLStore

        HITLStore(self._db_path)

    def _connect(self) -> sqlite3.Connection:
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = relational_connect(self._db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS agent_tasks (
                        task_id TEXT PRIMARY KEY,
                        parent_task_id TEXT,
                        conv_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        tenant_id TEXT NOT NULL DEFAULT 'default',
                        agent_id TEXT NOT NULL,
                        channel TEXT NOT NULL DEFAULT '',
                        session_key TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL DEFAULT '',
                        description TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'queued',
                        blocked_by TEXT NOT NULL DEFAULT '[]',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        started_at REAL,
                        finished_at REAL,
                        input_json TEXT NOT NULL DEFAULT '{}',
                        output_json TEXT NOT NULL DEFAULT '{}',
                        error TEXT NOT NULL DEFAULT '',
                        trace_ids TEXT NOT NULL DEFAULT '[]',
                        worker_id TEXT NOT NULL DEFAULT '',
                        lease_expires_at REAL NOT NULL DEFAULT 0.0,
                        retry_count INTEGER NOT NULL DEFAULT 0,
                        max_retries INTEGER NOT NULL DEFAULT 3,
                        priority INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_tasks_status ON agent_tasks(status)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_tasks_conv_id ON agent_tasks(conv_id)"
                )
                # Existing databases created before tenant isolation do not
                # have this column. Migrate it before creating the index;
                # otherwise startup fails before ALTER TABLE can run.
                try:
                    conn.execute("ALTER TABLE agent_tasks ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default'")
                except operational_errors():
                    pass  # column already exists
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_tasks_tenant_id ON agent_tasks(tenant_id)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_tasks_parent ON agent_tasks(parent_task_id)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_tasks_worker ON agent_tasks(worker_id)"
                )
                # R-LT01: 步骤级持久化表
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS agent_task_steps (
                        step_id         TEXT PRIMARY KEY,
                        task_id         TEXT NOT NULL,
                        step_index      INTEGER NOT NULL,
                        thought         TEXT NOT NULL DEFAULT '',
                        tool_name       TEXT NOT NULL DEFAULT '',
                        tool_params     TEXT NOT NULL DEFAULT '{}',
                        tool_params_hash TEXT NOT NULL DEFAULT '',
                        tool_result     TEXT NOT NULL DEFAULT '',
                        observation     TEXT NOT NULL DEFAULT '',
                        status          TEXT NOT NULL DEFAULT 'pending',
                        error           TEXT NOT NULL DEFAULT '',
                        started_at      REAL,
                        finished_at     REAL,
                        retry_count     INTEGER NOT NULL DEFAULT 0,
                        max_retries     INTEGER NOT NULL DEFAULT 3,
                        FOREIGN KEY (task_id) REFERENCES agent_tasks(task_id)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_steps_task_id ON agent_task_steps(task_id)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_steps_task_step ON agent_task_steps(task_id, step_index)"
                )
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_steps_unique ON agent_task_steps(task_id, step_index)"
                )
                # R-LT06: paused_at_step 列迁移
                try:
                    conn.execute("ALTER TABLE agent_tasks ADD COLUMN paused_at_step INTEGER NOT NULL DEFAULT 0")
                except operational_errors():
                    pass
                try:
                    conn.execute("ALTER TABLE agent_tasks ADD COLUMN run_id TEXT NOT NULL DEFAULT ''")
                except operational_errors():
                    pass
                conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_run_id ON agent_tasks(run_id)")

    # ── 任务 CRUD ──────────────────────────────────────────────────────────

    def create_task(
        self,
        *,
        conv_id: str,
        user_id: str,
        tenant_id: str = "default",
        agent_id: str = "general",
        channel: str = "",
        session_key: str = "",
        title: str = "",
        description: str = "",
        input_data: Optional[Dict[str, Any]] = None,
        parent_task_id: Optional[str] = None,
        blocked_by: Optional[List[str]] = None,
        priority: int = 0,
        max_retries: Optional[int] = None,
        run_id: str = "",
    ) -> AgentTask:
        """创建新任务。"""
        task_id = f"task_{uuid.uuid4().hex[:16]}"
        now = time.time()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """INSERT INTO agent_tasks
                    (task_id, parent_task_id, conv_id, user_id, tenant_id, agent_id, channel,
                     session_key, title, description, status, blocked_by,
                     created_at, updated_at, input_json, max_retries, priority, run_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        task_id,
                        parent_task_id,
                        conv_id,
                        user_id,
                        tenant_id,
                        agent_id,
                        channel,
                        session_key,
                        title,
                        description,
                        json.dumps(blocked_by or []),
                        now,
                        now,
                        json.dumps(input_data or {}, ensure_ascii=False),
                        max_retries if max_retries is not None else self._max_retries,
                        priority,
                        run_id,
                    ),
                )
        task = self.get_task(task_id)
        assert task is not None
        logger.info("任务已创建 task_id=%s title=%s", task_id, title)
        return task

    def get_task(self, task_id: str) -> Optional[AgentTask]:
        """获取单个任务。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM agent_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        return self._row_to_task(row) if row else None

    def query_tasks(
        self,
        *,
        conv_id: Optional[str] = None,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[AgentTask]:
        """多条件查询任务。"""
        conditions: List[str] = []
        params: List[Any] = []
        if conv_id:
            conditions.append("conv_id = ?")
            params.append(conv_id)
        if user_id:
            conditions.append("user_id = ?")
            params.append(user_id)
        if tenant_id:
            conditions.append("tenant_id = ?")
            params.append(tenant_id)
        if agent_id:
            conditions.append("agent_id = ?")
            params.append(agent_id)
        if status:
            conditions.append("status = ?")
            params.append(status)
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT * FROM agent_tasks {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def update_task_status(
        self,
        task_id: str,
        status: TaskStatus,
        *,
        output_data: Optional[Dict[str, Any]] = None,
        error: str = "",
        trace_id: str = "",
    ) -> Optional[AgentTask]:
        """更新任务状态。"""
        now = time.time()
        updates = ["status = ?", "updated_at = ?"]
        params: List[Any] = [status.value, now]
        if status == TaskStatus.RUNNING:
            updates.append("started_at = ?")
            params.append(now)
        elif status in TERMINAL_STATUSES:
            updates.append("finished_at = ?")
            params.append(now)
            if output_data is not None:
                updates.append("output_json = ?")
                params.append(json.dumps(output_data, ensure_ascii=False)[:10000])
            if error:
                updates.append("error = ?")
                params.append(error[:2000])
        if trace_id:
            with closing(self._connect()) as conn:
                existing = conn.execute(
                    "SELECT trace_ids FROM agent_tasks WHERE task_id = ?", (task_id,)
                ).fetchone()
            if existing:
                trace_ids = json.loads(existing["trace_ids"] or "[]")
                if trace_id not in trace_ids:
                    trace_ids.append(trace_id)
                updates.append("trace_ids = ?")
                params.append(json.dumps(trace_ids))

        params.append(task_id)
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    f"UPDATE agent_tasks SET {', '.join(updates)} WHERE task_id = ?",
                    params,
                )
        logger.info("任务状态更新 task_id=%s status=%s", task_id, status.value)
        return self.get_task(task_id)

    def cancel_task(self, task_id: str) -> Optional[AgentTask]:
        """取消任务（仅非终态可取消）。"""
        task = self.get_task(task_id)
        if task is None or task.status in TERMINAL_STATUSES:
            return task
        if task.run_id:
            controlled = self._control_hitl_run(task, "cancel")
            if controlled is not None:
                return controlled
        return self.update_task_status(task_id, TaskStatus.CANCELLED)

    def pause_task(self, task_id: str, at_step: int = 0) -> Optional[AgentTask]:
        """R-LT06: 暂停运行中的任务。"""
        task = self.get_task(task_id)
        if task is None or task.status != TaskStatus.RUNNING:
            return task
        if task.run_id:
            controlled = self._control_hitl_run(task, "pause")
            if controlled is not None:
                return controlled
        now = time.time()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """UPDATE agent_tasks SET status='paused', paused_at_step=?,
                       updated_at=?, lease_expires_at=0
                       WHERE task_id=? AND status='running'""",
                    (at_step, now, task_id),
                )
        logger.info("任务已暂停 task_id=%s at_step=%d", task_id, at_step)
        return self.get_task(task_id)

    def resume_task(self, task_id: str) -> Optional[AgentTask]:
        """R-LT06: 恢复暂停的任务。"""
        task = self.get_task(task_id)
        if task is None or task.status != TaskStatus.PAUSED:
            return task
        if task.run_id:
            controlled = self._control_hitl_run(task, "resume")
            if controlled is not None:
                return controlled
        now = time.time()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """UPDATE agent_tasks SET status='queued', updated_at=?,
                       worker_id='', lease_expires_at=0
                       WHERE task_id=? AND status='paused'""",
                    (now, task_id),
                )
        logger.info("任务已恢复 task_id=%s", task_id)
        return self.get_task(task_id)

    def retry_task(self, task_id: str) -> Optional[AgentTask]:
        """重试失败任务。"""
        task = self.get_task(task_id)
        if task is None:
            return None
        if task.status not in (TaskStatus.FAILED, TaskStatus.TIMED_OUT, TaskStatus.DEAD_LETTER):
            return task
        if task.retry_count >= task.max_retries:
            logger.warning("任务已达最大重试次数 task_id=%s retries=%d", task_id, task.retry_count)
            return task
        now = time.time()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """UPDATE agent_tasks SET status = 'queued', updated_at = ?,
                       retry_count = retry_count + 1, worker_id = '', lease_expires_at = 0,
                       started_at = NULL, finished_at = NULL, error = ''
                       WHERE task_id = ?""",
                    (now, task_id),
                )
        logger.info("任务已重新入队 task_id=%s retry_count=%d", task_id, task.retry_count + 1)
        return self.get_task(task_id)

    # ── Worker Lease 机制 ──────────────────────────────────────────────────

    def acquire_task(self, worker_id: Optional[str] = None) -> Optional[AgentTask]:
        """获取一个待执行任务（带 lease）。"""
        wid = worker_id or self._worker_id
        now = time.time()
        lease_expires = now + self._lease_seconds
        with closing(self._connect()) as conn:
            with conn:
                # 恢复超时 lease 的任务
                conn.execute(
                    """UPDATE agent_tasks SET status = 'queued', worker_id = '', lease_expires_at = 0
                       WHERE status = 'running' AND lease_expires_at < ? AND lease_expires_at > 0
                       AND (run_id='' OR NOT EXISTS (
                           SELECT 1 FROM agent_runs r WHERE r.run_id=agent_tasks.run_id
                           AND r.status IN ('waiting_human','pausing','paused','cancelling')
                       ))""",
                    (now,),
                )
                # 获取 queued 任务（优先高优先级，不拾取 paused 任务）
                row = conn.execute(
                    """SELECT * FROM agent_tasks
                       WHERE status = 'queued'
                       ORDER BY priority DESC, created_at ASC
                       LIMIT 1""",
                ).fetchone()
                if row is None:
                    return None
                task_id = row["task_id"]
                # 检查依赖
                blocked_by = json.loads(row["blocked_by"] or "[]")
                if blocked_by:
                    unresolved = conn.execute(
                        f"""SELECT task_id FROM agent_tasks
                           WHERE task_id IN ({','.join(['?']*len(blocked_by))})
                           AND status NOT IN ('succeeded', 'cancelled')""",
                        blocked_by,
                    ).fetchall()
                    if unresolved:
                        # 仍有未完成依赖 → 保持 blocked
                        conn.execute(
                            "UPDATE agent_tasks SET status='blocked', updated_at=? WHERE task_id=?",
                            (now, task_id),
                        )
                        return None
                # 获取 lease
                conn.execute(
                    """UPDATE agent_tasks
                       SET status='running', worker_id=?, lease_expires_at=?, started_at=?, updated_at=?
                       WHERE task_id=? AND status='queued'""",
                    (wid, lease_expires, now, now, task_id),
                )
        return self.get_task(task_id)

    def heartbeat(self, task_id: str) -> bool:
        """续租（防止被其他 worker 抢占）。"""
        now = time.time()
        lease_expires = now + self._lease_seconds
        with closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    """UPDATE agent_tasks SET lease_expires_at = ?, updated_at = ?
                       WHERE task_id = ? AND worker_id = ? AND status = 'running'""",
                    (lease_expires, now, task_id, self._worker_id),
                )
        return cur.rowcount > 0

    def release_task(self, task_id: str) -> None:
        """释放任务 lease（任务完成或失败后）。"""
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """UPDATE agent_tasks SET lease_expires_at = 0, updated_at = ?
                       WHERE task_id = ? AND worker_id = ?""",
                    (time.time(), task_id, self._worker_id),
                )

    # ── 恢复与死信 ────────────────────────────────────────────────────────

    def recover_after_restart(self) -> int:
        """服务重启后恢复：running 任务重新入队，paused 保持暂停，超时任务标记 failed。"""
        now = time.time()
        recovered = 0
        with closing(self._connect()) as conn:
            with conn:
                # lease 未过期的 running 任务 → 重新入队（原 worker 已不存在）
                # paused 任务保持 paused（用户主动暂停，不自动恢复）
                result = conn.execute(
                    """UPDATE agent_tasks SET status='queued', worker_id='',
                       lease_expires_at=0, updated_at=?
                       WHERE status='running' AND (run_id='' OR NOT EXISTS (
                           SELECT 1 FROM agent_runs r WHERE r.run_id=agent_tasks.run_id
                           AND r.status IN ('waiting_human','pausing','paused','cancelling')
                       ))""",
                    (now,),
                )
                recovered += result.rowcount
                # 将超重试次数的 failed 任务移到 dead_letter
                conn.execute(
                    f"""UPDATE agent_tasks SET status='dead_letter', updated_at=?
                       WHERE status='failed' AND retry_count >= max_retries
                       AND retry_count >= ?""",
                    (now, self._dead_letter_retries),
                )
        if recovered > 0:
            logger.info("服务重启后恢复任务 count=%d", recovered)
        return recovered

    # ── 工具方法 ──────────────────────────────────────────────────────────

    def _row_to_task(self, row: sqlite3.Row) -> AgentTask:
        return AgentTask(
            task_id=row["task_id"],
            parent_task_id=row["parent_task_id"],
            conv_id=row["conv_id"],
            user_id=row["user_id"],
            tenant_id=row["tenant_id"] if "tenant_id" in row.keys() else "default",
            agent_id=row["agent_id"],
            channel=row["channel"],
            session_key=row["session_key"],
            title=row["title"],
            description=row["description"],
            status=TaskStatus(row["status"]),
            blocked_by=json.loads(row["blocked_by"] or "[]"),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            input_json=row["input_json"],
            output_json=row["output_json"],
            error=row["error"],
            trace_ids=json.loads(row["trace_ids"] or "[]"),
            worker_id=row["worker_id"],
            lease_expires_at=row["lease_expires_at"],
            retry_count=row["retry_count"],
            max_retries=row["max_retries"],
            priority=row["priority"],
            paused_at_step=row["paused_at_step"] if "paused_at_step" in row.keys() else 0,
            run_id=row["run_id"] if "run_id" in row.keys() else "",
        )

    def bind_run(self, task_id: str, run_id: str) -> Optional[AgentTask]:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "UPDATE agent_tasks SET run_id=?,updated_at=? WHERE task_id=?",
                    (run_id, time.time(), task_id),
                )
        return self.get_task(task_id)

    def _control_hitl_run(self, task: AgentTask, command: str) -> Optional[AgentTask]:
        try:
            from agents.hitl.runtime import get_hitl_service
            from agents.hitl.types import new_id

            service = get_hitl_service()
            if service is None:
                return None
            run = service.store.get_run(task.run_id, tenant_id=task.tenant_id)
            controlled = service.store.control_run(
                control_request_id=new_id("control"),
                tenant_id=task.tenant_id,
                run_id=task.run_id,
                command=command,
                expected_run_version=run["run_version"],
                requested_by=task.user_id,
                reason_code=f"task_{command}",
            )
            projection = {
                "pausing": TaskStatus.PAUSING,
                "resuming": TaskStatus.RESUMING,
                "cancelling": TaskStatus.CANCELLING,
            }.get(controlled["status"])
            return self.update_task_status(task.task_id, projection) if projection else self.get_task(task.task_id)
        except Exception:
            logger.exception("HITL run control failed task_id=%s command=%s", task.task_id, command)
            return None

    def get_stats(self) -> Dict[str, int]:
        """获取各状态任务数量。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) as cnt FROM agent_tasks GROUP BY status"
            ).fetchall()
        return {row["status"]: row["cnt"] for row in rows}

    # ── R-LT01: 步骤 CRUD ──────────────────────────────────────────────────

    def create_step(
        self,
        *,
        task_id: str,
        step_index: int,
        thought: str = "",
        tool_name: str = "",
        tool_params: Optional[Dict[str, Any]] = None,
        status: str = "pending",
        max_retries: int = 3,
    ) -> AgentTaskStep:
        """创建步骤记录。"""
        step_id = f"step_{uuid.uuid4().hex[:12]}"
        now = time.time()
        params_str = json.dumps(tool_params or {}, ensure_ascii=False)
        params_hash = hashlib.sha256(params_str.encode()).hexdigest()[:16] if tool_name else ""
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """INSERT INTO agent_task_steps
                    (step_id, task_id, step_index, thought, tool_name, tool_params,
                     tool_params_hash, status, started_at, max_retries)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (step_id, task_id, step_index, thought, tool_name, params_str,
                     params_hash, status, now, max_retries),
                )
        return self.get_step(step_id)

    def get_step(self, step_id: str) -> AgentTaskStep:
        """获取单个步骤。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM agent_task_steps WHERE step_id = ?", (step_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"Step not found: {step_id}")
        return self._row_to_step(row)

    def update_step(
        self,
        step_id: str,
        *,
        status: Optional[str] = None,
        thought: Optional[str] = None,
        tool_name: Optional[str] = None,
        tool_params: Optional[str] = None,
        tool_params_hash: Optional[str] = None,
        tool_result: Optional[str] = None,
        observation: Optional[str] = None,
        error: Optional[str] = None,
        finished_at: Optional[float] = None,
        retry_count: Optional[int] = None,
    ) -> AgentTaskStep:
        """更新步骤字段。"""
        updates: List[str] = []
        params: List[Any] = []
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if thought is not None:
            updates.append("thought = ?")
            params.append(thought)
        if tool_name is not None:
            updates.append("tool_name = ?")
            params.append(tool_name)
        if tool_params is not None:
            updates.append("tool_params = ?")
            params.append(tool_params)
            if tool_name:
                params_hash = hashlib.sha256(tool_params.encode()).hexdigest()[:16]
                updates.append("tool_params_hash = ?")
                params.append(params_hash)
        if tool_params_hash is not None:
            updates.append("tool_params_hash = ?")
            params.append(tool_params_hash)
        if tool_result is not None:
            updates.append("tool_result = ?")
            params.append(tool_result)
        if observation is not None:
            updates.append("observation = ?")
            params.append(observation)
        if error is not None:
            updates.append("error = ?")
            params.append(error)
        if finished_at is not None:
            updates.append("finished_at = ?")
            params.append(finished_at)
        if retry_count is not None:
            updates.append("retry_count = ?")
            params.append(retry_count)
        if not updates:
            return self.get_step(step_id)
        params.append(step_id)
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    f"UPDATE agent_task_steps SET {', '.join(updates)} WHERE step_id = ?",
                    params,
                )
        return self.get_step(step_id)

    def get_steps_by_task(self, task_id: str) -> List[AgentTaskStep]:
        """获取任务的所有步骤（按 step_index 升序）。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM agent_task_steps WHERE task_id = ? ORDER BY step_index ASC",
                (task_id,),
            ).fetchall()
        return [self._row_to_step(r) for r in rows]

    def get_step_by_task_and_index(self, task_id: str, step_index: int) -> Optional[AgentTaskStep]:
        """按 task_id + step_index 精确查找步骤。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM agent_task_steps WHERE task_id = ? AND step_index = ?",
                (task_id, step_index),
            ).fetchone()
        return self._row_to_step(row) if row else None

    def get_last_succeeded_step(self, task_id: str) -> Optional[AgentTaskStep]:
        """获取任务最后一个成功步骤。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                """SELECT * FROM agent_task_steps
                   WHERE task_id = ? AND status = 'succeeded'
                   ORDER BY step_index DESC LIMIT 1""",
                (task_id,),
            ).fetchone()
        return self._row_to_step(row) if row else None

    # ── R-LT02: 断点恢复上下文 ──────────────────────────────────────────────

    def get_resume_context(self, task_id: str) -> ResumeContext:
        """获取断点恢复上下文。

        返回：
          - last_succeeded_step_index: 最后成功步骤序号（0 表示无）
          - completed_steps: 已完成步骤列表
          - pending_step: 崩溃残留步骤（status=running，最多一个）
        """
        steps = self.get_steps_by_task(task_id)
        last_succeeded = max(
            (s.step_index for s in steps if s.status == "succeeded"),
            default=0,
        )
        # 检查是否有 running 状态的残留步骤（崩溃时的最后一步）
        pending = next((s for s in steps if s.status == "running"), None)
        return ResumeContext(
            last_succeeded_step_index=last_succeeded,
            completed_steps=[s for s in steps if s.status == "succeeded"],
            pending_step=pending,
        )

    # ── 内部辅助 ──────────────────────────────────────────────────────────

    def _row_to_step(self, row: sqlite3.Row) -> AgentTaskStep:
        return AgentTaskStep(
            step_id=row["step_id"],
            task_id=row["task_id"],
            step_index=row["step_index"],
            thought=row["thought"],
            tool_name=row["tool_name"],
            tool_params=row["tool_params"],
            tool_params_hash=row["tool_params_hash"],
            tool_result=row["tool_result"],
            observation=row["observation"],
            status=row["status"],
            error=row["error"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            retry_count=row["retry_count"],
            max_retries=row["max_retries"],
        )


def task_manager_from_env() -> TaskManager:
    """从环境变量创建 TaskManager。"""
    return TaskManager(
        db_path=relational_hint_path(),
        lease_seconds=int(os.getenv("TASK_LEASE_SECONDS", "60")),
        heartbeat_interval_seconds=int(os.getenv("TASK_HEARTBEAT_INTERVAL", "30")),
        max_retries=int(os.getenv("TASK_MAX_RETRIES", "3")),
    )
