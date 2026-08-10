"""主动调度系统 (OA6-1)

支持 heartbeat、cron 和一次性定时任务。
- heartbeat: 周期性检查未完成任务、提醒、归档需求（不创建任务记录）
- cron: 精确定时任务（创建 task record）
- one-shot: 一次性延迟提醒
"""
from __future__ import annotations

import asyncio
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
from typing import Any, Awaitable, Callable, Dict, List, Optional

from core.relational_db import connect as relational_connect, relational_hint_path

logger = logging.getLogger(__name__)


class ScheduleType(str, Enum):
    HEARTBEAT = "heartbeat"
    CRON = "cron"
    ONE_SHOT = "one_shot"


@dataclass
class ScheduleEntry:
    """调度条目。"""
    schedule_id: str
    schedule_type: ScheduleType
    name: str
    agent_id: str
    conv_id: str
    user_id: str
    channel: str
    session_key: str
    cron_expression: str      # cron 表达式或 heartbeat 间隔秒数
    message: str              # 触发时发送给 agent 的消息
    enabled: bool
    created_at: float
    last_run_at: Optional[float]
    next_run_at: Optional[float]


class Scheduler:
    """主动调度器。

    heartbeat: 周期性检查，有具体事项才通知
    cron: 精确定时，创建任务记录
    one-shot: 一次性延时任务
    """

    def __init__(
        self,
        db_path: str,
        *,
        heartbeat_interval_seconds: int = 300,
        poll_interval_seconds: float = 5.0,
        trigger_callback: Optional[Callable[[ScheduleEntry], Awaitable[None]]] = None,
    ):
        self._db_path = db_path
        self._heartbeat_interval = heartbeat_interval_seconds
        self._poll_interval = poll_interval_seconds
        self._trigger_callback = trigger_callback
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = relational_connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schedules (
                        schedule_id TEXT PRIMARY KEY,
                        schedule_type TEXT NOT NULL,
                        name TEXT NOT NULL,
                        agent_id TEXT NOT NULL,
                        conv_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        channel TEXT NOT NULL DEFAULT '',
                        session_key TEXT NOT NULL DEFAULT '',
                        cron_expression TEXT NOT NULL,
                        message TEXT NOT NULL,
                        enabled INTEGER NOT NULL DEFAULT 1,
                        created_at REAL NOT NULL,
                        last_run_at REAL,
                        next_run_at REAL
                    )
                    """
                )

    # ── CRUD ───────────────────────────────────────────────────────────────

    def add_schedule(
        self,
        *,
        schedule_type: ScheduleType,
        name: str,
        agent_id: str,
        conv_id: str,
        user_id: str,
        channel: str = "",
        session_key: str = "",
        cron_expression: str = "",
        message: str = "",
    ) -> ScheduleEntry:
        """添加调度条目。"""
        schedule_id = f"sched_{uuid.uuid4().hex[:12]}"
        now = time.time()
        next_run = self._compute_next_run(schedule_type, cron_expression, now)
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """INSERT INTO schedules
                    (schedule_id, schedule_type, name, agent_id, conv_id, user_id,
                     channel, session_key, cron_expression, message, enabled,
                     created_at, next_run_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                    (
                        schedule_id, schedule_type.value, name, agent_id, conv_id,
                        user_id, channel, session_key, cron_expression, message,
                        now, next_run,
                    ),
                )
        logger.info("调度已添加 schedule_id=%s type=%s name=%s", schedule_id, schedule_type.value, name)
        return self.get_schedule(schedule_id)

    def get_schedule(self, schedule_id: str) -> ScheduleEntry:
        """获取调度条目。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM schedules WHERE schedule_id = ?", (schedule_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"Schedule not found: {schedule_id}")
        return self._row_to_entry(row)

    def list_schedules(
        self,
        *,
        enabled_only: bool = True,
        schedule_type: Optional[ScheduleType] = None,
    ) -> List[ScheduleEntry]:
        """列出调度条目。"""
        conditions: List[str] = []
        params: List[Any] = []
        if enabled_only:
            conditions.append("enabled = 1")
        if schedule_type:
            conditions.append("schedule_type = ?")
            params.append(schedule_type.value)
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT * FROM schedules {where} ORDER BY next_run_at ASC",
                params,
            ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def enable_schedule(self, schedule_id: str) -> None:
        self._update_field(schedule_id, "enabled", 1)

    def disable_schedule(self, schedule_id: str) -> None:
        self._update_field(schedule_id, "enabled", 0)

    def delete_schedule(self, schedule_id: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM schedules WHERE schedule_id = ?", (schedule_id,))
        logger.info("调度已删除 schedule_id=%s", schedule_id)

    def _update_field(self, schedule_id: str, field: str, value: Any) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    f"UPDATE schedules SET {field} = ? WHERE schedule_id = ?",
                    (value, schedule_id),
                )

    # ── 执行循环 ──────────────────────────────────────────────────────────

    async def start(self) -> None:
        """启动调度循环。"""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("调度器已启动 heartbeat_interval=%ds", self._heartbeat_interval)

    async def stop(self) -> None:
        """停止调度循环。"""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("调度器已停止")

    async def _run_loop(self) -> None:
        while self._running:
            try:
                await self._check_and_trigger()
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("调度循环异常: %s", e)
                await asyncio.sleep(self._poll_interval)

    async def _check_and_trigger(self) -> None:
        """检查并触发到期的调度条目。"""
        now = time.time()
        due = self._get_due_schedules(now)
        for entry in due:
            try:
                await self._trigger(entry, now)
            except Exception as e:
                logger.error("调度触发异常 schedule_id=%s: %s", entry.schedule_id, e)

    def _get_due_schedules(self, now: float) -> List[ScheduleEntry]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """SELECT * FROM schedules
                   WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ?
                   ORDER BY next_run_at ASC""",
                (now,),
            ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    async def _trigger(self, entry: ScheduleEntry, now: float) -> None:
        """触发调度条目。"""
        logger.info("调度触发 schedule_id=%s name=%s type=%s", entry.schedule_id, entry.name, entry.schedule_type)

        # ONE_SHOT 只执行一次：触发后直接禁用
        if entry.schedule_type == ScheduleType.ONE_SHOT:
            with closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """UPDATE schedules SET last_run_at = ?, next_run_at = NULL, enabled = 0
                           WHERE schedule_id = ?""",
                        (now, entry.schedule_id),
                    )
            if self._trigger_callback:
                await self._trigger_callback(entry)
            return

        next_run = self._compute_next_run(entry.schedule_type, entry.cron_expression, now)
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """UPDATE schedules SET last_run_at = ?, next_run_at = ?
                       WHERE schedule_id = ?""",
                    (now, next_run, entry.schedule_id),
                )

        # heartbeat 不创建任务记录，只通过 callback 通知
        if entry.schedule_type == ScheduleType.HEARTBEAT:
            if self._trigger_callback:
                await self._trigger_callback(entry)
            return

        # cron 触发 callback
        if self._trigger_callback:
            await self._trigger_callback(entry)

    # ── 工具方法 ──────────────────────────────────────────────────────────

    @staticmethod
    def _compute_next_run(
        schedule_type: ScheduleType,
        cron_expression: str,
        from_time: float,
    ) -> Optional[float]:
        """计算下次运行时间。"""
        if schedule_type == ScheduleType.ONE_SHOT:
            # 一次性任务：立即执行（设为当前时间，下次判定时到期）
            return from_time
        elif schedule_type == ScheduleType.HEARTBEAT:
            try:
                interval = int(cron_expression) if cron_expression else 300
            except ValueError:
                interval = 300
            return from_time + interval
        elif schedule_type == ScheduleType.CRON:
            # 简化 cron 支持：每分钟/每小时/每天
            return Scheduler._simple_cron_next(cron_expression, from_time)
        return None

    @staticmethod
    def _simple_cron_next(expression: str, from_time: float) -> float:
        """简化 cron 解析。支持格式: @every 5m / @every 1h / @daily 09:00"""
        if expression.startswith("@every "):
            parts = expression.split()
            if len(parts) >= 2:
                amount_str = parts[1]
                unit = "m"
                if len(parts) >= 3:
                    unit = parts[2]
                try:
                    amount = int(amount_str)
                except ValueError:
                    amount = 30
                multipliers = {"s": 1, "m": 60, "h": 3600, "d": 86400}
                return from_time + amount * multipliers.get(unit, 60)
        elif expression.startswith("@daily "):
            # @daily 09:00 → 今天或明天的 09:00
            time_str = expression.split()[1] if len(expression.split()) > 1 else "09:00"
            try:
                h, m = map(int, time_str.split(":"))
            except ValueError:
                h, m = 9, 0
            from_struct = time.localtime(from_time)
            target = time.mktime((
                from_struct.tm_year, from_struct.tm_mon, from_struct.tm_mday,
                h, m, 0, 0, 0, from_struct.tm_isdst,
            ))
            if target <= from_time:
                target += 86400  # 明天
            return target
        # 默认: 每小时
        return from_time + 3600

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> ScheduleEntry:
        return ScheduleEntry(
            schedule_id=row["schedule_id"],
            schedule_type=ScheduleType(row["schedule_type"]),
            name=row["name"],
            agent_id=row["agent_id"],
            conv_id=row["conv_id"],
            user_id=row["user_id"],
            channel=row["channel"],
            session_key=row["session_key"],
            cron_expression=row["cron_expression"],
            message=row["message"],
            enabled=bool(row["enabled"]),
            created_at=row["created_at"],
            last_run_at=row["last_run_at"],
            next_run_at=row["next_run_at"],
        )


def scheduler_from_env(
    trigger_callback: Optional[Callable[[ScheduleEntry], Awaitable[None]]] = None,
) -> Scheduler:
    """从环境变量创建 Scheduler。"""
    return Scheduler(
        db_path=relational_hint_path(),
        heartbeat_interval_seconds=int(os.getenv("SCHEDULER_HEARTBEAT_INTERVAL", "300")),
        poll_interval_seconds=float(os.getenv("SCHEDULER_POLL_INTERVAL", "5.0")),
        trigger_callback=trigger_callback,
    )
