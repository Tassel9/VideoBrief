"""R-TRE01 单元测试 — StructuredToolError 数据模型。"""
import pytest
from mcp.structured_error import StructuredToolError, ErrorPhase, SuggestedAction
from mcp.tool_manager import ToolResult


class TestStructuredToolErrorFactories:
    """工厂方法测试"""

    def test_pre_exec_factory(self):
        err = StructuredToolError.pre_exec(
            error_type="policy_blocked",
            error_code="GUARDRAIL_TRIGGERED",
            suggested_action=SuggestedAction.ABORT,
            detail="guardrail=test reason=Path traversal",
        )
        assert err.phase == ErrorPhase.PRE_EXECUTION
        assert err.error_type == "policy_blocked"
        assert err.error_code == "GUARDRAIL_TRIGGERED"
        assert err.retryable is False
        assert err.suggested_action == SuggestedAction.ABORT
        assert err.retry_attempted == 0
        assert err.retry_exhausted is False

    def test_exec_factory(self):
        err = StructuredToolError.exec_error(
            error_type="timeout",
            error_code="TOOL_TIMEOUT",
            retryable=True,
            suggested_action=SuggestedAction.RETRY_WITH_BACKOFF,
            retry_attempted=2,
            retry_exhausted=True,
            detail="30s timeout",
        )
        assert err.phase == ErrorPhase.EXECUTION
        assert err.error_type == "timeout"
        assert err.error_code == "TOOL_TIMEOUT"
        assert err.retryable is True
        assert err.suggested_action == SuggestedAction.RETRY_WITH_BACKOFF
        assert err.retry_attempted == 2
        assert err.retry_exhausted is True

    def test_post_exec_factory(self):
        err = StructuredToolError.post_exec(
            error_type="empty_result",
            error_code="TOOL_DEGRADED_FAILED",
            suggested_action=SuggestedAction.ASK_USER,
            detail="both tool and fallback failed",
        )
        assert err.phase == ErrorPhase.POST_EXECUTION
        assert err.error_type == "empty_result"
        assert err.error_code == "TOOL_DEGRADED_FAILED"
        assert err.retryable is False
        assert err.suggested_action == SuggestedAction.ASK_USER

    def test_pre_exec_with_fallback_tools(self):
        err = StructuredToolError.pre_exec(
            error_type="permission_denied",
            error_code="TOOL_PERMISSION_DENIED",
            suggested_action=SuggestedAction.ABORT,
            fallback_tools=["doc_search"],
        )
        assert err.fallback_tools == ["doc_search"]


class TestToObservation:
    """to_observation() 序列化测试"""

    def test_output_contains_key_fields(self):
        err = StructuredToolError.exec_error(
            error_type="timeout",
            error_code="TOOL_TIMEOUT",
            retryable=True,
            suggested_action=SuggestedAction.SWITCH_TOOL,
            detail="30s timeout",
            fallback_tools=["knowledge_search"],
        )
        obs = err.to_observation()
        assert "错误类型: timeout" in obs
        assert "错误码: TOOL_TIMEOUT" in obs
        assert "建议动作: switch_tool" in obs
        assert "可用备用工具: knowledge_search" in obs

    def test_output_length_under_500_chars(self):
        err = StructuredToolError.exec_error(
            error_type="timeout",
            error_code="TOOL_TIMEOUT",
            retryable=True,
            suggested_action=SuggestedAction.SWITCH_TOOL,
            detail="A" * 1000,
            fallback_tools=["tool_a", "tool_b", "tool_c"],
            retry_attempted=5,
            retry_exhausted=True,
        )
        obs = err.to_observation()
        assert len(obs) <= 500

    def test_retryable_output_includes_exhausted(self):
        err = StructuredToolError.exec_error(
            error_type="timeout",
            error_code="TOOL_TIMEOUT",
            retryable=True,
            suggested_action=SuggestedAction.RETRY,
            retry_attempted=3,
            retry_exhausted=True,
        )
        obs = err.to_observation()
        assert "已耗尽" in obs
        assert "已尝试 3 次" in obs

    def test_non_retryable_output(self):
        err = StructuredToolError.pre_exec(
            error_type="permission_denied",
            error_code="TOOL_PERMISSION_DENIED",
            suggested_action=SuggestedAction.ABORT,
        )
        obs = err.to_observation()
        assert "可重试: 否" in obs

    def test_no_fallback_tools_output(self):
        err = StructuredToolError.pre_exec(
            error_type="policy_blocked",
            error_code="POLICY_DENIED",
            suggested_action=SuggestedAction.ABORT,
        )
        obs = err.to_observation()
        assert "可用备用工具" not in obs

    def test_detail_truncation(self):
        err = StructuredToolError.pre_exec(
            error_type="policy_blocked",
            error_code="POLICY_DENIED",
            suggested_action=SuggestedAction.ABORT,
            detail="X" * 300,
        )
        obs = err.to_observation()
        # detail 应被截断到 ≤200 字符（+ "..." = 203）
        assert "...详情:" not in obs  # "..." 只出现在 detail 值中
        # 整体应 ≤500
        assert len(obs) <= 500


class TestToLog:
    """to_log() 序列化测试"""

    def test_to_log_format(self):
        err = StructuredToolError.exec_error(
            error_type="timeout",
            error_code="TOOL_TIMEOUT",
            retryable=True,
            suggested_action=SuggestedAction.RETRY,
            detail="test log",
        )
        log = err.to_log()
        assert log.startswith("tool.error ")
        assert "phase=execution" in log
        assert "error_type=timeout" in log
        assert "error_code=TOOL_TIMEOUT" in log
        assert "retryable=True" in log
        assert "suggested_action=retry" in log
        assert 'detail="test log"' in log


class TestToolResultBackwardCompat:
    """向后兼容：structured_error=None 时行为不变"""

    def test_success_false_no_structured_error(self):
        result = ToolResult(
            success=False, data=None, tool_name="test_tool",
            error="something went wrong",
        )
        assert result.success is False
        assert result.error == "something went wrong"
        assert result.structured_error is None

    def test_success_true_no_structured_error(self):
        result = ToolResult(
            success=True, data={"key": "value"}, tool_name="test_tool",
        )
        assert result.success is True
        assert result.structured_error is None

    def test_with_structured_error(self):
        err = StructuredToolError.pre_exec(
            error_type="policy_blocked",
            error_code="POLICY_DENIED",
            suggested_action=SuggestedAction.ABORT,
        )
        result = ToolResult(
            success=False, data=None, tool_name="test_tool",
            error="blocked", structured_error=err,
        )
        assert result.structured_error is not None
        assert result.structured_error.error_code == "POLICY_DENIED"
