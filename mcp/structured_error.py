"""R-TRE01: 结构化工具异常模型。

定义统一的工具异常数据结构 StructuredToolError，覆盖调用前、调用中、调用后三个阶段。
替换当前 ToolResult.error: Optional[str] 的纯字符串方案。

用法:
    from mcp.structured_error import StructuredToolError, ErrorPhase, SuggestedAction

    # 工厂方法创建
    err = StructuredToolError.pre_exec(
        error_type="policy_blocked",
        error_code="GUARDRAIL_TRIGGERED",
        suggested_action=SuggestedAction.ABORT,
        detail="guardrail=write_document_path_safety reason=Path traversal",
    )
    # 生成给 LLM 的 observation
    text = err.to_observation()
    # 生成结构化日志
    log_line = err.to_log()
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List


class ErrorPhase(str, Enum):
    """异常阶段"""
    PRE_EXECUTION = "pre_execution"
    EXECUTION = "execution"
    POST_EXECUTION = "post_execution"


class SuggestedAction(str, Enum):
    """建议的恢复动作"""
    RETRY = "retry"
    RETRY_WITH_BACKOFF = "retry_with_backoff"
    SWITCH_TOOL = "switch_tool"
    ASK_USER = "ask_user"
    ABORT = "abort"
    PROCEED_WITHOUT_TOOL = "proceed_without_tool"
    REDUCE_SCOPE = "reduce_scope"
    # R-DRS: 领域风险内容安全
    REFER_TO_PROFESSIONAL = "refer_to_professional"
    CONFIRM_WITH_USER = "confirm_with_user"


@dataclass
class StructuredToolError:
    """统一的工具异常数据结构。

    覆盖三个阶段：
      - pre_execution:  调用前异常（参数、权限、策略、审批）
      - execution:      调用中异常（超时、网络、限流、熔断）
      - post_execution: 调用后异常（空结果、格式错误、语义冲突）
    """
    phase: ErrorPhase
    error_type: str               # 如 "timeout", "permission_denied", "empty_result"
    error_code: str               # 如 "TOOL_TIMEOUT", "TOOL_PERMISSION_DENIED"
    retryable: bool
    suggested_action: SuggestedAction
    retry_attempted: int = 0
    retry_exhausted: bool = False
    detail: str = ""
    fallback_tools: List[str] = field(default_factory=list)
    context: Dict[str, Any] = field(default_factory=dict)

    # ── 序列化 ──────────────────────────────────────────────

    def to_observation(self) -> str:
        """生成给 LLM 的结构化 observation 文本（硬限制 ≤500 字符）。"""
        parts = [
            "[工具状态: 失败]",
            f"错误类型: {self.error_type}",
            f"错误码: {self.error_code}",
        ]
        if self.retryable:
            exhausted_mark = "，已耗尽" if self.retry_exhausted else ""
            parts.append(
                f"可重试: 是（已尝试 {self.retry_attempted} 次{exhausted_mark}）"
            )
        else:
            parts.append("可重试: 否")
        parts.append(f"建议动作: {self.suggested_action.value}")
        if self.fallback_tools:
            parts.append(f"可用备用工具: {', '.join(self.fallback_tools)}")
        if self.detail:
            detail_short = self.detail[:200] + "..." if len(self.detail) > 200 else self.detail
            parts.append(f"详情: {detail_short}")
        result = "\n".join(parts)
        # 硬截断保证 ≤500 字符
        if len(result) > 500:
            result = result[:497] + "..."
        return result

    def to_log(self) -> str:
        """生成结构化的日志行（key=value 格式，便于 grep）。"""
        return (
            "tool.error "
            f"phase={self.phase.value} "
            f"error_type={self.error_type} "
            f"error_code={self.error_code} "
            f"retryable={self.retryable} "
            f"retry_attempted={self.retry_attempted} "
            f"retry_exhausted={self.retry_exhausted} "
            f"suggested_action={self.suggested_action.value} "
            f'detail="{self.detail}"'
        )

    # ── 工厂方法：按阶段创建 ──────────────────────────────

    @classmethod
    def pre_exec(
        cls,
        error_type: str,
        error_code: str,
        suggested_action: SuggestedAction,
        detail: str = "",
        **kwargs,
    ) -> "StructuredToolError":
        """创建调用前异常（参数/权限/策略/审批）。"""
        return cls(
            phase=ErrorPhase.PRE_EXECUTION,
            error_type=error_type,
            error_code=error_code,
            retryable=False,
            suggested_action=suggested_action,
            detail=detail,
            **kwargs,
        )

    @classmethod
    def exec_error(
        cls,
        error_type: str,
        error_code: str,
        retryable: bool,
        suggested_action: SuggestedAction,
        retry_attempted: int = 0,
        retry_exhausted: bool = False,
        detail: str = "",
        **kwargs,
    ) -> "StructuredToolError":
        """创建调用中异常（超时/网络/限流/熔断）。"""
        return cls(
            phase=ErrorPhase.EXECUTION,
            error_type=error_type,
            error_code=error_code,
            retryable=retryable,
            suggested_action=suggested_action,
            retry_attempted=retry_attempted,
            retry_exhausted=retry_exhausted,
            detail=detail,
            **kwargs,
        )

    @classmethod
    def post_exec(
        cls,
        error_type: str,
        error_code: str,
        suggested_action: SuggestedAction,
        detail: str = "",
        **kwargs,
    ) -> "StructuredToolError":
        """创建调用后异常（空结果/格式错误/语义冲突/过期数据）。"""
        return cls(
            phase=ErrorPhase.POST_EXECUTION,
            error_type=error_type,
            error_code=error_code,
            retryable=False,
            suggested_action=suggested_action,
            detail=detail,
            **kwargs,
        )
