"""测试 TerminationReason 枚举和 AgentResponse 向后兼容性（R-DL02）"""
import pytest
from agents.types import TerminationReason, AgentType
from agents.base import AgentResponse


class TestTerminationReasonEnum:
    """R-DL02: TerminationReason 枚举定义"""

    def test_all_nine_values_defined(self):
        """9 个枚举值全部定义"""
        values = list(TerminationReason)
        assert len(values) == 9
        names = {v.name for v in values}
        expected = {
            "TASK_COMPLETED", "TASK_PARTIAL", "TASK_FAILED",
            "INSUFFICIENT_INFO", "REPETITION_DETECTED", "MAX_STEPS_REACHED",
            "CONTENT_FILTERED", "CONTEXT_EXCEEDED", "CIRCUIT_BREAKER",
        }
        assert names == expected

    def test_str_inheritance(self):
        """继承 str，值可做字符串比较"""
        assert TerminationReason.TASK_COMPLETED == "task_completed"
        assert TerminationReason.REPETITION_DETECTED == "repetition_detected"


class TestAgentResponseBackwardCompat:
    """R-DL02: AgentResponse 向后兼容性"""

    def test_success_true_auto_derives_task_completed(self):
        resp = AgentResponse(
            agent_type=AgentType.GENERAL,
            content="test",
            success=True,
        )
        assert resp.termination_reason == TerminationReason.TASK_COMPLETED

    def test_success_false_auto_derives_task_failed(self):
        resp = AgentResponse(
            agent_type=AgentType.GENERAL,
            content="error",
            success=False,
        )
        assert resp.termination_reason == TerminationReason.TASK_FAILED

    def test_explicit_reason_overrides_auto_derive(self):
        resp = AgentResponse(
            agent_type=AgentType.GENERAL,
            content="partial",
            success=True,
            termination_reason=TerminationReason.TASK_PARTIAL,
        )
        assert resp.termination_reason == TerminationReason.TASK_PARTIAL

    def test_none_reason_triggers_auto_derive(self):
        resp = AgentResponse(
            agent_type=AgentType.GENERAL,
            content="test",
            success=True,
            termination_reason=None,
        )
        assert resp.termination_reason == TerminationReason.TASK_COMPLETED


class TestTerminationReasonScenarios:
    """R-DL02: 各终止场景"""

    def test_task_partial(self):
        resp = AgentResponse(
            agent_type=AgentType.GENERAL,
            content="partial answer",
            success=True,
            termination_reason=TerminationReason.TASK_PARTIAL,
        )
        assert resp.success is True
        assert resp.termination_reason == TerminationReason.TASK_PARTIAL

    def test_max_steps_reached(self):
        resp = AgentResponse(
            agent_type=AgentType.GENERAL,
            content="timeout",
            success=False,
            termination_reason=TerminationReason.MAX_STEPS_REACHED,
        )
        assert resp.termination_reason == TerminationReason.MAX_STEPS_REACHED

    def test_repetition_detected(self):
        resp = AgentResponse(
            agent_type=AgentType.GENERAL,
            content="detected repetition",
            success=False,
            termination_reason=TerminationReason.REPETITION_DETECTED,
        )
        assert resp.termination_reason == TerminationReason.REPETITION_DETECTED

    def test_circuit_breaker(self):
        resp = AgentResponse(
            agent_type=AgentType.GENERAL,
            content="circuit open",
            success=False,
            escalate=True,
            termination_reason=TerminationReason.CIRCUIT_BREAKER,
        )
        assert resp.termination_reason == TerminationReason.CIRCUIT_BREAKER
        assert resp.escalate is True
