# agents/types.py — Agent 类型与策略枚举
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict


class AgentType(Enum):
    GENERAL   = "general"    # 文档问答/通用处理
    TECHNICAL = "technical"  # 文档分析/技术文档处理
    REVIEW    = "review"     # 文档审校/规则风险处理
    ESCALATION = "escalation" # 人工复核（占位）


# Phase 2 预置：执行策略枚举（ExecutionRouter 使用）
class Strategy(Enum):
    DIRECT_TOOL         = "direct"          # 直接工具调用（不调 Agent）
    BOUNDED_REACT       = "boundedReAct"    # 现有 ReAct + Agent 流程
    COLLABORATIVE       = "collaborative"   # EvidenceBoard 动态任务协作
    PLAN_AND_SOLVE      = "planAndSolve"    # Supervisor 任务分解 → DAG 执行



# Phase 1: Function Calling 数据结构
@dataclass
class ToolCall:
    """LLM 返回的工具调用请求（仅用于 ReAct 循环内部消息构建）。"""
    id: str
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)


# ── R-DL02: Agent 执行终止原因枚举 ──────────────────────────────────────────

class TerminationReason(str, Enum):
    """Agent 执行终止原因。"""
    TASK_COMPLETED = "task_completed"           # 正常完成
    TASK_PARTIAL = "task_partial"               # 部分完成（步数耗尽后 force LLM 生成）
    TASK_FAILED = "task_failed"                 # 执行失败
    INSUFFICIENT_INFO = "insufficient_info"     # 信息不足，需用户补充
    REPETITION_DETECTED = "repetition_detected" # 检测到重复模式
    MAX_STEPS_REACHED = "max_steps_reached"     # 达到步数上限
    CONTENT_FILTERED = "content_filtered"       # 内容被安全过滤
    CONTEXT_EXCEEDED = "context_exceeded"       # 上下文超限
    CIRCUIT_BREAKER = "circuit_breaker"         # 熔断
