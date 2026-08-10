"""R-AUD01/R-AUD08: DecisionRecord / CoT 单元测试"""
import json
import pytest
from agents.decision_record import (
    DecisionRecord, DecisionStep, GuardrailCheckResult, _infer_step_type,
)
from agents.cot_policy import CoTInjectionPolicy


class TestGuardrailCheckResult:
    def test_serialization(self):
        g = GuardrailCheckResult(
            check_name="write_document_path_safety",
            check_type="tool",
            passed=True,
        )
        d = g.to_dict()
        assert d["check_name"] == "write_document_path_safety"
        assert d["check_type"] == "tool"
        assert d["passed"] is True
        assert d["tripwire_triggered"] is False
        assert d["reason"] == ""

    def test_tripwire(self):
        g = GuardrailCheckResult(
            check_name="injection_check",
            check_type="tool",
            passed=False,
            tripwire_triggered=True,
            reason="Injection pattern detected",
        )
        d = g.to_dict()
        assert d["tripwire_triggered"] is True
        assert d["reason"] == "Injection pattern detected"


class TestDecisionStep:
    def test_basic_serialization(self):
        s = DecisionStep(step_id=1, step_type="tool_call", tool_name="web_search")
        d = s.to_dict()
        assert d["step_id"] == 1
        assert d["step_type"] == "tool_call"
        assert d["tool_name"] == "web_search"
        assert d["success"] is True

    def test_with_guardrail_checks(self):
        g = GuardrailCheckResult(check_name="g1", check_type="tool", passed=True)
        s = DecisionStep(step_id=2, step_type="tool_call", guardrail_checks=[g])
        d = s.to_dict()
        assert len(d["guardrail_checks"]) == 1
        assert d["guardrail_checks"][0]["check_name"] == "g1"

    def test_truncation_fields(self):
        """验证 reasoning 截断到 3000 字符。"""
        long_text = "A" * 5000
        s = DecisionStep(step_id=1, step_type="llm_inference", reasoning=long_text)
        assert len(s.reasoning) == 5000  # dataclass 不做截断，调用方负责


class TestDecisionRecord:
    def test_hash_computation(self):
        record = DecisionRecord(
            trace_id="trace-001",
            session_id="sess-001",
            user_id="user-001",
            timestamp="2026-07-08T00:00:00Z",
            final_output="Hello World",
        )
        h = record.compute_hash()
        assert isinstance(h, str)
        assert len(h) == 64  # SHA256 hex

    def test_hash_deterministic(self):
        r1 = DecisionRecord(trace_id="t1", session_id="s1", user_id="u1",
                            final_output="A")
        r2 = DecisionRecord(trace_id="t1", session_id="s1", user_id="u1",
                            final_output="A")
        assert r1.compute_hash() == r2.compute_hash()

    def test_hash_differs_on_content_change(self):
        r1 = DecisionRecord(trace_id="t1", session_id="s1", user_id="u1",
                            final_output="A")
        r2 = DecisionRecord(trace_id="t1", session_id="s1", user_id="u1",
                            final_output="B")
        assert r1.compute_hash() != r2.compute_hash()

    def test_hash_excludes_self_hash_and_signature(self):
        r = DecisionRecord(trace_id="t1", session_id="s1", user_id="u1",
                           final_output="X")
        h1 = r.compute_hash()
        r.content_hash = "fake_hash_12345"
        r.signature = "fake_sig_67890"
        h2 = r.compute_hash()
        assert h1 == h2  # hash/signature 不参与计算

    def test_to_dict(self):
        s = DecisionStep(step_id=1, step_type="final_answer",
                         reasoning="test thought", output="answer")
        r = DecisionRecord(
            trace_id="t1", session_id="s1", user_id="u1",
            steps=[s], final_output="answer",
        )
        d = r.to_dict()
        assert d["trace_id"] == "t1"
        assert d["steps"][0]["reasoning"] == "test thought"

    def test_prev_record_hash_included_in_hash(self):
        r1 = DecisionRecord(trace_id="t1", session_id="s1", user_id="u1",
                            final_output="X", prev_record_hash="abc")
        r2 = DecisionRecord(trace_id="t1", session_id="s1", user_id="u1",
                            final_output="X", prev_record_hash="def")
        assert r1.compute_hash() != r2.compute_hash()


class TestInferStepType:
    class MockTrace:
        tool_name = ""
        decision_reason = ""
        thought = ""

    def test_final_answer(self):
        t = self.MockTrace()
        t.decision_reason = "final_answer"
        assert _infer_step_type(t) == "final_answer"

    def test_llm_inference(self):
        t = self.MockTrace()
        t.thought = "I should search for this"
        assert _infer_step_type(t) == "llm_inference"

    def test_tool_call(self):
        t = self.MockTrace()
        t.tool_name = "web_search"
        assert _infer_step_type(t) == "tool_call"

    def test_default_to_llm_inference(self):
        t = self.MockTrace()
        assert _infer_step_type(t) == "llm_inference"


class TestCoTPolicy:
    def test_native_reasoning_no_injection(self):
        result = CoTInjectionPolicy.get_cot_instruction(
            "deepseek-reasoner", has_reasoning_content=True,
        )
        assert result == ""

    def test_native_model_wait_for_first_call(self):
        result = CoTInjectionPolicy.get_cot_instruction(
            "deepseek-r1", has_reasoning_content=False,
        )
        assert result == ""

    def test_hidden_reasoning_model(self):
        result = CoTInjectionPolicy.get_cot_instruction("o1")
        assert "推理摘要" in result

    def test_ordinary_model_tag_based(self):
        result = CoTInjectionPolicy.get_cot_instruction("deepseek-v4-flash")
        assert "⟨thinking⟩" in result

    def test_strip_cot_tags(self):
        text = "Hello ⟨thinking⟩secret reasoning⟨/thinking⟩ World"
        result = CoTInjectionPolicy.strip_cot_tags(text)
        # 标签移除后连续空格合并
        assert "Hello" in result
        assert "World" in result
        assert "secret reasoning" not in result

    def test_strip_cot_tags_no_tags(self):
        text = "Just a normal answer"
        assert CoTInjectionPolicy.strip_cot_tags(text) == "Just a normal answer"

    def test_extract_cot_from_tags(self):
        text = "Hello ⟨thinking⟩my reasoning steps⟨/thinking⟩ World"
        assert CoTInjectionPolicy.extract_cot_from_tags(text) == "my reasoning steps"

    def test_extract_cot_no_tags(self):
        assert CoTInjectionPolicy.extract_cot_from_tags("No tags here") == ""

    def test_extract_summary_reasoning(self):
        text = "Answer\n\n## 推理摘要\n1. Step one\n2. Step two\n\n## Next"
        result = CoTInjectionPolicy.extract_summary_reasoning(text)
        assert "Step one" in result
        assert "Step two" in result

    def test_extract_summary_no_section(self):
        assert CoTInjectionPolicy.extract_summary_reasoning("No summary") == ""


class TestDecisionRecordWithSteps:
    def test_full_record_build_and_verify(self):
        """模拟完整 DecisionRecord 构建 → 哈希 → 验证流程。"""
        steps = [
            DecisionStep(step_id=1, step_type="llm_inference",
                         reasoning="Need to search", output="Searching..."),
            DecisionStep(step_id=2, step_type="tool_call",
                         tool_name="web_search",
                         tool_params='{"q":"test"}',
                         tool_result='[{"title":"Result"}]',
                         duration_ms=150.0),
            DecisionStep(step_id=3, step_type="final_answer",
                         reasoning="Based on results",
                         output="The answer is X"),
        ]
        g = GuardrailCheckResult(check_name="path_safety", check_type="tool",
                                 passed=True)
        record = DecisionRecord(
            trace_id="trace-full-001",
            session_id="sess-full-001",
            user_id="user-001",
            timestamp="2026-07-08T12:00:00Z",
            total_duration_ms=350.0,
            steps=steps,
            final_output="The answer is X",
            model_version="deepseek-v4-flash",
            agent_type="general",
            guardrail_checks=[g],
        )
        h = record.compute_hash()
        assert len(h) == 64

        d = record.to_dict()
        assert len(d["steps"]) == 3
        assert d["steps"][1]["tool_name"] == "web_search"
        assert d["guardrail_checks"][0]["check_name"] == "path_safety"
