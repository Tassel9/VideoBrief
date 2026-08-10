from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.relational_db import connect as relational_connect


class ActionAuditLogger:
    """持久审计日志：记录工具执行的完整生命周期。

    状态包括：
      - 执行生命周期: started / completed / failed
      - 审批生命周期: approval_requested / approved / denied / expired
      - 撤销/取消:      revoked / cancelled / rollback_requested / rollback_done
    """

    def __init__(self, db_path: str):
        self._db_path = db_path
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
                    CREATE TABLE IF NOT EXISTS action_audit_logs (
                        audit_id TEXT PRIMARY KEY,
                        trace_id TEXT,
                        channel TEXT,
                        account_id TEXT,
                        sender_id TEXT,
                        agent_id TEXT,
                        conv_id TEXT,
                        tool_name TEXT NOT NULL,
                        risk_level TEXT,
                        params_summary TEXT,
                        approval_id TEXT,
                        approval_status TEXT,
                        status TEXT NOT NULL,
                        started_at REAL,
                        finished_at REAL,
                        result_summary TEXT,
                        error TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_audit_approval_id
                    ON action_audit_logs(approval_id)
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_audit_conv_id
                    ON action_audit_logs(conv_id)
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_audit_agent_id
                    ON action_audit_logs(agent_id)
                    """
                )

    # ── 通用记录方法 ──────────────────────────────────────────────────────

    def record(
        self,
        *,
        trace_id: str = "",
        channel: str = "",
        account_id: str = "",
        sender_id: str = "",
        agent_id: str = "",
        conv_id: str = "",
        tool_name: str,
        risk_level: str = "",
        params: Optional[Dict[str, Any]] = None,
        approval_id: str = "",
        approval_status: str = "",
        status: str,
        started_at: Optional[float] = None,
        finished_at: Optional[float] = None,
        result_summary: str = "",
        error: str = "",
    ) -> str:
        audit_id = f"audit_{uuid.uuid4().hex[:16]}"
        started = started_at or time.time()
        finished = finished_at or time.time()
        params_summary = json.dumps(params or {}, ensure_ascii=False, default=str)[:1000]
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO action_audit_logs
                    (audit_id, trace_id, channel, account_id, sender_id, agent_id,
                     conv_id, tool_name, risk_level, params_summary, approval_id,
                     approval_status, status, started_at, finished_at,
                     result_summary, error)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        audit_id,
                        trace_id,
                        channel,
                        account_id,
                        sender_id,
                        agent_id,
                        conv_id,
                        tool_name,
                        risk_level,
                        params_summary,
                        approval_id,
                        approval_status,
                        status,
                        started,
                        finished,
                        result_summary[:1000],
                        error[:1000],
                    ),
                )
        return audit_id

    # ── 审批生命周期方法 ──────────────────────────────────────────────────

    def record_approval_requested(
        self,
        *,
        approval_id: str,
        tool_name: str,
        risk_level: str = "",
        params: Optional[Dict[str, Any]] = None,
        trace_id: str = "",
        channel: str = "",
        account_id: str = "",
        sender_id: str = "",
        agent_id: str = "",
        conv_id: str = "",
        approval_message: str = "",
        timeout_seconds: int = 0,
    ) -> str:
        """记录审批请求已创建。"""
        return self.record(
            tool_name=tool_name,
            risk_level=risk_level,
            params=params,
            approval_id=approval_id,
            approval_status="pending",
            status="approval_requested",
            trace_id=trace_id,
            channel=channel,
            account_id=account_id,
            sender_id=sender_id,
            agent_id=agent_id,
            conv_id=conv_id,
            result_summary=json.dumps(
                {"approval_message": approval_message, "timeout_seconds": timeout_seconds},
                ensure_ascii=False,
            ),
        )

    def record_approval_decision(
        self,
        *,
        approval_id: str,
        decision: str,  # "approved" | "denied" | "expired"
        tool_name: str,
        risk_level: str = "",
        trace_id: str = "",
        channel: str = "",
        account_id: str = "",
        sender_id: str = "",
        agent_id: str = "",
        conv_id: str = "",
        denied_reason: str = "",
        decided_by: str = "",
    ) -> str:
        """记录审批决定（批准/拒绝/过期）。"""
        return self.record(
            tool_name=tool_name,
            risk_level=risk_level,
            approval_id=approval_id,
            approval_status=decision,
            status=f"approval_{decision}",
            trace_id=trace_id,
            channel=channel,
            account_id=account_id,
            sender_id=sender_id,
            agent_id=agent_id,
            conv_id=conv_id,
            result_summary=json.dumps(
                {"decided_by": decided_by, "denied_reason": denied_reason},
                ensure_ascii=False,
            ),
        )

    def record_revoked(
        self,
        *,
        approval_id: str,
        tool_name: str,
        risk_level: str = "",
        trace_id: str = "",
        channel: str = "",
        account_id: str = "",
        sender_id: str = "",
        agent_id: str = "",
        conv_id: str = "",
        revoked_by: str = "",
    ) -> str:
        """记录审批被撤销（在未被处理前）。"""
        return self.record(
            tool_name=tool_name,
            risk_level=risk_level,
            approval_id=approval_id,
            approval_status="revoked",
            status="revoked",
            trace_id=trace_id,
            channel=channel,
            account_id=account_id,
            sender_id=sender_id,
            agent_id=agent_id,
            conv_id=conv_id,
            result_summary=json.dumps({"revoked_by": revoked_by}, ensure_ascii=False),
        )

    def record_cancelled(
        self,
        *,
        tool_name: str,
        risk_level: str = "",
        trace_id: str = "",
        channel: str = "",
        account_id: str = "",
        sender_id: str = "",
        agent_id: str = "",
        conv_id: str = "",
        cancelled_by: str = "",
        reason: str = "",
    ) -> str:
        """记录任务/操作被取消。"""
        return self.record(
            tool_name=tool_name,
            risk_level=risk_level,
            status="cancelled",
            trace_id=trace_id,
            channel=channel,
            account_id=account_id,
            sender_id=sender_id,
            agent_id=agent_id,
            conv_id=conv_id,
            result_summary=json.dumps(
                {"cancelled_by": cancelled_by, "reason": reason},
                ensure_ascii=False,
            ),
        )

    # ── 查询方法 ──────────────────────────────────────────────────────────

    def query_by_conv_id(
        self,
        conv_id: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """按会话 ID 查询审计日志。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """SELECT * FROM action_audit_logs
                   WHERE conv_id = ?
                   ORDER BY started_at DESC
                   LIMIT ? OFFSET ?""",
                (conv_id, limit, offset),
            ).fetchall()
        return [dict(r) for r in rows]

    def query_by_agent_id(
        self,
        agent_id: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """按 Agent ID 查询审计日志。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """SELECT * FROM action_audit_logs
                   WHERE agent_id = ?
                   ORDER BY started_at DESC
                   LIMIT ? OFFSET ?""",
                (agent_id, limit, offset),
            ).fetchall()
        return [dict(r) for r in rows]

    def query_by_tool_name(
        self,
        tool_name: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """按工具名查询审计日志。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """SELECT * FROM action_audit_logs
                   WHERE tool_name = ?
                   ORDER BY started_at DESC
                   LIMIT ? OFFSET ?""",
                (tool_name, limit, offset),
            ).fetchall()
        return [dict(r) for r in rows]

    def query_by_approval_id(self, approval_id: str) -> List[Dict[str, Any]]:
        """按审批 ID 查询相关审计日志。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """SELECT * FROM action_audit_logs
                   WHERE approval_id = ?
                   ORDER BY started_at ASC""",
                (approval_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def query_by_status(
        self,
        status: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """按状态查询审计日志。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """SELECT * FROM action_audit_logs
                   WHERE status = ?
                   ORDER BY started_at DESC
                   LIMIT ? OFFSET ?""",
                (status, limit, offset),
            ).fetchall()
        return [dict(r) for r in rows]

    def query_recent(
        self,
        *,
        limit: int = 50,
        hours: float = 24.0,
    ) -> List[Dict[str, Any]]:
        """查询最近 N 小时内的审计日志。"""
        cutoff = time.time() - hours * 3600
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """SELECT * FROM action_audit_logs
                   WHERE started_at >= ?
                   ORDER BY started_at DESC
                   LIMIT ?""",
                (cutoff, limit),
            ).fetchall()
        return [dict(r) for r in rows]
