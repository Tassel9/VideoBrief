"""DecisionRecord / DecisionStep / GuardrailCheckResult — 统一决策记录数据模型（R-AUD01）

一次 Agent 交互的完整决策链路，聚合为单条结构化记录。
替代当前分散在 react_tool_traces / action_audit_logs / session_message_log 的碎片化存储。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class GuardrailCheckResult:
    """单次护栏检查的结果（R-AUD03）。"""

    check_name: str            # 护栏名称，如 "write_document_path_safety"
    check_type: str            # "input" | "output" | "tool"
    passed: bool               # 是否通过
    tripwire_triggered: bool = False   # 是否触发阻断
    reason: str = ""           # 未通过原因

    def to_dict(self) -> Dict[str, Any]:
        return {
            "check_name": self.check_name,
            "check_type": self.check_type,
            "passed": self.passed,
            "tripwire_triggered": self.tripwire_triggered,
            "reason": self.reason,
        }


@dataclass
class DecisionStep:
    """决策链路中的一个步骤。"""

    step_id: int
    step_type: str            # "llm_inference" | "tool_call" | "user_input" | "system_check" | "final_answer"
    input: str = ""           # 截断到 2000 字符（脱敏在 AuditAccessControl 访问时执行）
    reasoning: str = ""       # CoT 推理，截断到 3000 字符
    output: str = ""          # 截断到 2000 字符（脱敏在 AuditAccessControl 访问时执行）
    tool_name: str = ""
    tool_params: str = ""     # JSON，截断到 1000 字符（脱敏在 AuditAccessControl 访问时执行）
    tool_result: str = ""     # 截断到 2000 字符
    duration_ms: float = 0.0
    model_version: str = ""
    success: bool = True
    error: str = ""
    cached: bool = False
    guardrail_checks: List[GuardrailCheckResult] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_id": self.step_id,
            "step_type": self.step_type,
            "input": self.input,
            "reasoning": self.reasoning,
            "output": self.output,
            "tool_name": self.tool_name,
            "tool_params": self.tool_params,
            "tool_result": self.tool_result,
            "duration_ms": self.duration_ms,
            "model_version": self.model_version,
            "success": self.success,
            "error": self.error,
            "cached": self.cached,
            "guardrail_checks": [g.to_dict() for g in self.guardrail_checks],
        }


@dataclass
class DecisionRecord:
    """一次 Agent 交互的完整决策记录。

    包含从用户输入到最终输出的完整步骤序列、护栏检查结果和防篡改哈希链。
    """

    trace_id: str              # 唯一追踪 ID（= request_id）
    session_id: str            # 会话 ID（= conv_id）
    user_id: str               # 原始值（脱敏在 AuditAccessControl.filter_record() 访问时执行）
    tenant_id: str = "default"
    timestamp: str = ""        # ISO 8601
    total_duration_ms: float = 0.0
    steps: List[DecisionStep] = field(default_factory=list)
    final_output: str = ""
    confidence_score: float = 0.0
    human_review_triggered: bool = False
    model_version: str = ""
    agent_type: str = ""
    guardrail_checks: List[GuardrailCheckResult] = field(default_factory=list)
    compliance_flags: List[str] = field(default_factory=list)
    content_hash: str = ""
    prev_record_hash: str = ""
    signature: str = ""

    def compute_hash(self) -> str:
        """计算本记录的 SHA256 哈希（不含 hash 和 signature 字段自身）。"""
        payload = {
            "trace_id": self.trace_id,
            "session_id": self.session_id,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "timestamp": self.timestamp,
            "total_duration_ms": self.total_duration_ms,
            "steps": [s.to_dict() for s in self.steps],
            "final_output": self.final_output,
            "confidence_score": self.confidence_score,
            "human_review_triggered": self.human_review_triggered,
            "model_version": self.model_version,
            "agent_type": self.agent_type,
            "guardrail_checks": [g.to_dict() for g in self.guardrail_checks],
            "compliance_flags": self.compliance_flags,
            "prev_record_hash": self.prev_record_hash,
        }
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "session_id": self.session_id,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "timestamp": self.timestamp,
            "total_duration_ms": self.total_duration_ms,
            "steps": [s.to_dict() for s in self.steps],
            "final_output": self.final_output,
            "confidence_score": self.confidence_score,
            "human_review_triggered": self.human_review_triggered,
            "model_version": self.model_version,
            "agent_type": self.agent_type,
            "guardrail_checks": [g.to_dict() for g in self.guardrail_checks],
            "compliance_flags": self.compliance_flags,
            "content_hash": self.content_hash,
            "prev_record_hash": self.prev_record_hash,
            "signature": self.signature,
        }


def _infer_step_type(trace: Any) -> str:
    """从 ToolTrace 推断步骤类型。"""
    tool_name = getattr(trace, "tool_name", "") or ""
    decision_reason = getattr(trace, "decision_reason", "") or ""
    thought = getattr(trace, "thought", "") or ""

    if not tool_name and decision_reason == "final_answer":
        return "final_answer"
    if not tool_name and thought:
        return "llm_inference"
    if tool_name:
        return "tool_call"
    return "llm_inference"
