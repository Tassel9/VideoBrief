"""审批生命周期管理器

管理审批的超时、撤销和取消语义。

OA2-3 审批语义：
  - pending approval 超时自动拒绝
  - 未执行 pending approval 可撤销
  - queued/running task 可取消
  - 已执行动作默认不承诺通用回滚（只有工具提供 undo_plan 时才支持）
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class ApprovalRecord:
    """可超时管理的审批记录。"""
    approval_id: str
    tool_name: str
    risk_level: str
    params: Dict[str, Any]
    trace_id: str
    channel: str
    account_id: str
    sender_id: str
    agent_id: str
    conv_id: str
    approval_message: str
    context: Dict[str, Any] = field(default_factory=dict)
    status: str = "pending"  # pending / approved / denied / expired / revoked
    created_at: float = field(default_factory=time.time)
    timeout_seconds: int = 900
    decided_by: str = ""
    denied_reason: str = ""
    replay_callback: Optional[Callable] = None  # approved 后用于重播的回调

    @property
    def expires_at(self) -> float:
        return self.created_at + self.timeout_seconds

    @property
    def is_expired(self) -> bool:
        return self.status == "pending" and time.time() >= self.expires_at

    @property
    def is_terminal(self) -> bool:
        return self.status in ("approved", "denied", "expired", "revoked")


class ApprovalLifecycleManager:
    """管理审批的完整生命周期：创建、批准、拒绝、过期、撤销、取消。"""

    def __init__(
        self,
        *,
        default_timeout_seconds: int = 900,
        cleanup_interval_seconds: int = 60,
        audit_logger: Optional[Any] = None,  # ActionAuditLogger
    ):
        self._default_timeout = default_timeout_seconds
        self._cleanup_interval = cleanup_interval_seconds
        self._audit_logger = audit_logger
        self._pending: Dict[str, ApprovalRecord] = {}
        self._lock = asyncio.Lock()
        self._cleanup_task: Optional[asyncio.Task] = None

    # ── 生命周期操作 ──────────────────────────────────────────────────────

    async def request_approval(
        self,
        *,
        tool_name: str,
        risk_level: str,
        params: Dict[str, Any],
        trace_id: str = "",
        channel: str = "",
        account_id: str = "",
        sender_id: str = "",
        agent_id: str = "",
        conv_id: str = "",
        approval_message: str = "",
        context: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[int] = None,
        replay_callback: Optional[Callable] = None,
    ) -> ApprovalRecord:
        """创建审批请求。"""
        approval_id = f"appr_{uuid.uuid4().hex[:16]}"
        timeout = timeout_seconds or self._default_timeout
        record = ApprovalRecord(
            approval_id=approval_id,
            tool_name=tool_name,
            risk_level=risk_level,
            params=params,
            trace_id=trace_id,
            channel=channel,
            account_id=account_id,
            sender_id=sender_id,
            agent_id=agent_id,
            conv_id=conv_id,
            approval_message=approval_message,
            context=dict(context or {}),
            timeout_seconds=timeout,
            replay_callback=replay_callback,
        )
        async with self._lock:
            self._pending[approval_id] = record

        if self._audit_logger:
            self._audit_logger.record_approval_requested(
                approval_id=approval_id,
                tool_name=tool_name,
                risk_level=risk_level,
                params=params,
                trace_id=trace_id,
                channel=channel,
                account_id=account_id,
                sender_id=sender_id,
                agent_id=agent_id,
                conv_id=conv_id,
                approval_message=approval_message,
                timeout_seconds=timeout,
            )

        logger.info(
            "审批请求已创建 approval_id=%s tool=%s risk=%s timeout=%ds",
            approval_id, tool_name, risk_level, timeout,
        )
        return record

    async def approve(
        self,
        approval_id: str,
        *,
        decided_by: str = "user",
    ) -> Optional[ApprovalRecord]:
        """批准审批请求，并触发 replay_callback。"""
        async with self._lock:
            record = self._pending.get(approval_id)
            if record is None:
                logger.warning("审批记录不存在 approval_id=%s", approval_id)
                return None
            if record.status != "pending":
                logger.warning(
                    "审批记录状态异常 approval_id=%s status=%s",
                    approval_id, record.status,
                )
                return None
            record.status = "approved"
            record.decided_by = decided_by

        if self._audit_logger:
            self._audit_logger.record_approval_decision(
                approval_id=approval_id,
                decision="approved",
                tool_name=record.tool_name,
                risk_level=record.risk_level,
                trace_id=record.trace_id,
                channel=record.channel,
                account_id=record.account_id,
                sender_id=record.sender_id,
                agent_id=record.agent_id,
                conv_id=record.conv_id,
                decided_by=decided_by,
            )

        logger.info("审批已批准 approval_id=%s decided_by=%s", approval_id, decided_by)

        # 触发重播回调
        if record.replay_callback:
            try:
                if asyncio.iscoroutinefunction(record.replay_callback):
                    await record.replay_callback(record)
                else:
                    record.replay_callback(record)
            except Exception as e:
                logger.error("审批重播回调异常 approval_id=%s: %s", approval_id, e)

        return record

    async def approve_for(
        self,
        approval_id: str,
        *,
        user_id: str,
        tenant_id: str = "default",
        is_admin: bool = False,
        decided_by: str = "",
    ) -> Optional[ApprovalRecord]:
        record = self.get_record(approval_id)
        if record is None or not self._can_access(record, user_id=user_id, tenant_id=tenant_id, is_admin=is_admin):
            return None
        return await self.approve(approval_id, decided_by=decided_by or user_id)

    async def deny(
        self,
        approval_id: str,
        *,
        decided_by: str = "user",
        reason: str = "",
    ) -> Optional[ApprovalRecord]:
        """拒绝审批请求。"""
        async with self._lock:
            record = self._pending.get(approval_id)
            if record is None:
                return None
            if record.status != "pending":
                return None
            record.status = "denied"
            record.decided_by = decided_by
            record.denied_reason = reason

        if self._audit_logger:
            self._audit_logger.record_approval_decision(
                approval_id=approval_id,
                decision="denied",
                tool_name=record.tool_name,
                risk_level=record.risk_level,
                trace_id=record.trace_id,
                channel=record.channel,
                account_id=record.account_id,
                sender_id=record.sender_id,
                agent_id=record.agent_id,
                conv_id=record.conv_id,
                denied_reason=reason,
                decided_by=decided_by,
            )

        logger.info(
            "审批已拒绝 approval_id=%s decided_by=%s reason=%s",
            approval_id, decided_by, reason,
        )
        return record

    async def deny_for(
        self,
        approval_id: str,
        *,
        user_id: str,
        tenant_id: str = "default",
        is_admin: bool = False,
        reason: str = "",
        decided_by: str = "",
    ) -> Optional[ApprovalRecord]:
        record = self.get_record(approval_id)
        if record is None or not self._can_access(record, user_id=user_id, tenant_id=tenant_id, is_admin=is_admin):
            return None
        return await self.deny(approval_id, decided_by=decided_by or user_id, reason=reason)

    async def revoke(
        self,
        approval_id: str,
        *,
        revoked_by: str = "user",
    ) -> Optional[ApprovalRecord]:
        """撤销尚未处理的审批请求（只能撤销 pending 状态）。"""
        async with self._lock:
            record = self._pending.get(approval_id)
            if record is None:
                return None
            if record.status != "pending":
                logger.warning(
                    "无法撤销非 pending 审批 approval_id=%s status=%s",
                    approval_id, record.status,
                )
                return None
            record.status = "revoked"

        if self._audit_logger:
            self._audit_logger.record_revoked(
                approval_id=approval_id,
                tool_name=record.tool_name,
                risk_level=record.risk_level,
                trace_id=record.trace_id,
                channel=record.channel,
                account_id=record.account_id,
                sender_id=record.sender_id,
                agent_id=record.agent_id,
                conv_id=record.conv_id,
                revoked_by=revoked_by,
            )

        logger.info("审批已撤销 approval_id=%s revoked_by=%s", approval_id, revoked_by)
        return record

    async def revoke_for(
        self,
        approval_id: str,
        *,
        user_id: str,
        tenant_id: str = "default",
        is_admin: bool = False,
        revoked_by: str = "",
    ) -> Optional[ApprovalRecord]:
        record = self.get_record(approval_id)
        if record is None or not self._can_access(record, user_id=user_id, tenant_id=tenant_id, is_admin=is_admin):
            return None
        return await self.revoke(approval_id, revoked_by=revoked_by or user_id)

    # ── 超时处理 ──────────────────────────────────────────────────────────

    async def _expire_loop(self) -> None:
        """后台循环：定期检查并过期超时的 pending 审批。"""
        while True:
            await asyncio.sleep(self._cleanup_interval)
            await self._expire_timed_out()

    async def _expire_timed_out(self) -> int:
        """检查所有 pending 审批，将超时的标记为 expired。返回过期数量。"""
        expired_ids: List[str] = []
        async with self._lock:
            now = time.time()
            for approval_id, record in self._pending.items():
                if record.status == "pending" and now >= record.expires_at:
                    expired_ids.append(approval_id)

        count = 0
        for approval_id in expired_ids:
            async with self._lock:
                record = self._pending.get(approval_id)
                if record and record.status == "pending":
                    record.status = "expired"
                    count += 1
            if self._audit_logger and record:
                self._audit_logger.record_approval_decision(
                    approval_id=approval_id,
                    decision="expired",
                    tool_name=record.tool_name,
                    risk_level=record.risk_level,
                    trace_id=record.trace_id,
                    channel=record.channel,
                    account_id=record.account_id,
                    sender_id=record.sender_id,
                    agent_id=record.agent_id,
                    conv_id=record.conv_id,
                    decided_by="system",
                    denied_reason="approval timeout",
                )
            logger.info("审批已过期 approval_id=%s", approval_id)

        if count > 0:
            logger.info("过期审批已清理 count=%d", count)
        return count

    # ── 生命周期管理 ──────────────────────────────────────────────────────

    async def start(self) -> None:
        """启动后台过期清理循环。"""
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._expire_loop())
            logger.info("审批生命周期管理器已启动 timeout=%ds interval=%ds",
                        self._default_timeout, self._cleanup_interval)

    async def stop(self) -> None:
        """停止后台清理循环。"""
        if self._cleanup_task:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None
            logger.info("审批生命周期管理器已停止")

    def get_pending(self) -> List[ApprovalRecord]:
        """获取所有 pending 状态的审批记录。"""
        return [r for r in self._pending.values() if r.status == "pending"]

    def get_pending_for(
        self,
        *,
        user_id: str,
        tenant_id: str = "default",
        is_admin: bool = False,
    ) -> List[ApprovalRecord]:
        """获取当前 principal 有权查看的 pending 审批。"""
        return [
            record
            for record in self.get_pending()
            if self._can_access(record, user_id=user_id, tenant_id=tenant_id, is_admin=is_admin)
        ]

    def get_record(self, approval_id: str) -> Optional[ApprovalRecord]:
        """按 ID 获取审批记录（包括已终态的）。"""
        return self._pending.get(approval_id)

    def get_pending_count(self) -> int:
        """获取 pending 审批数量。"""
        return sum(1 for r in self._pending.values() if r.status == "pending")

    @staticmethod
    def _record_tenant_id(record: ApprovalRecord) -> str:
        return str(record.context.get("tenant_id") or record.context.get("account_id") or "default")

    @classmethod
    def _can_access(
        cls,
        record: ApprovalRecord,
        *,
        user_id: str,
        tenant_id: str = "default",
        is_admin: bool = False,
    ) -> bool:
        if is_admin:
            return True
        owner = str(record.context.get("user_id") or record.sender_id or "")
        if owner and owner != user_id:
            return False
        record_tenant = cls._record_tenant_id(record)
        if record_tenant and record_tenant != tenant_id:
            return False
        return bool(owner or record_tenant)


def approval_lifecycle_from_env(
    audit_logger: Optional[Any] = None,
) -> ApprovalLifecycleManager:
    """从环境变量创建 ApprovalLifecycleManager。"""
    return ApprovalLifecycleManager(
        default_timeout_seconds=int(os.getenv("APPROVAL_TIMEOUT_SECONDS", "900")),
        cleanup_interval_seconds=int(os.getenv("APPROVAL_CLEANUP_INTERVAL_SECONDS", "60")),
        audit_logger=audit_logger,
    )
