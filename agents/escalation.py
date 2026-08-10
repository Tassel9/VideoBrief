"""
人工接管升级模块。

当自动化恢复机制（重试 → 切换工具 → 降级）全部耗尽时，
生成 EscalationRequest 并通知人工处理。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class EscalationStatus(str, Enum):
    PENDING = "pending"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


@dataclass
class EscalationRequest:
    escalation_id: str
    request_id: str
    user_id: str
    conv_id: str
    created_at: str  # ISO 8601
    status: EscalationStatus = EscalationStatus.PENDING
    original_message: str = ""
    tool_traces_summary: List[Dict[str, Any]] = field(default_factory=list)
    failure_reason: str = ""
    suggested_action: str = ""
    partial_result: Optional[str] = None


class EscalationManager:
    """人工接管管理器（内存队列，后续可接入数据库持久化）。"""

    def __init__(self, max_queue_size: int = 1000):
        self._pending: List[EscalationRequest] = []
        self._max_queue_size = max_queue_size

    def escalate(self, request: EscalationRequest) -> str:
        """提交一个升级请求。返回升级 ID。"""
        if len(self._pending) >= self._max_queue_size:
            self._pending.pop(0)
        self._pending.append(request)
        return request.escalation_id

    def list_pending(self, user_id: Optional[str] = None) -> List[EscalationRequest]:
        """查询待处理的升级请求。"""
        if user_id:
            return [r for r in self._pending if r.user_id == user_id]
        return list(self._pending)

    def acknowledge(self, escalation_id: str) -> bool:
        """确认升级请求。"""
        for r in self._pending:
            if r.escalation_id == escalation_id:
                r.status = EscalationStatus.ACKNOWLEDGED
                return True
        return False

    def resolve(self, escalation_id: str) -> bool:
        """标记为已解决。"""
        for r in self._pending:
            if r.escalation_id == escalation_id:
                r.status = EscalationStatus.RESOLVED
                return True
        return False


# 全局单例
_escalation_manager: Optional[EscalationManager] = None


def get_escalation_manager() -> EscalationManager:
    global _escalation_manager
    if _escalation_manager is None:
        _escalation_manager = EscalationManager()
    return _escalation_manager
