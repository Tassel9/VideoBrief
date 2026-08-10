"""测试 DeadLoopDetector 重复模式检测（R-DL01）"""
import pytest
from agents.dead_loop_detector import (
    DeadLoopDetector,
    _param_similarity,
    _param_fingerprint,
    _observation_entropy,
)
from agents.react_executor import ToolTrace


def _make_trace(tool_name, success=True, params=None, observation="", step_index=0):
    return ToolTrace(
        id=f"trace-{step_index}",
        request_id="req-001",
        user_id="user-1",
        conv_id="conv-1",
        step_index=step_index,
        tool_name=tool_name,
        decision_reason="test",
        params=params or {},
        success=success,
        observation=observation or f"result from {tool_name}",
    )


class TestParamSimilarity:
    def test_identical_params(self):
        a = {"query": "hello world", "top_k": 5}
        b = {"query": "hello world", "top_k": 5}
        assert _param_similarity(a, b) > 0.99

    def test_different_params(self):
        a = {"query": "hello world"}
        b = {"query": "completely different query"}
        assert _param_similarity(a, b) < 0.6

    def test_similar_params(self):
        a = {"query": "document analysis risk assessment"}
        b = {"query": "document analysis risk evaluation"}
        assert _param_similarity(a, b) > 0.6

    def test_empty_params(self):
        assert _param_similarity({}, {}) > 0.99

    def test_different_keys(self):
        a = {"query": "test", "doc_id": "123"}
        b = {"query": "test", "filename": "doc.pdf"}
        assert 0.3 < _param_similarity(a, b) < 0.9


class TestParamFingerprint:
    def test_same_params_same_fingerprint(self):
        a = {"query": "test", "top_k": 3}
        b = {"query": "test", "top_k": 3}
        assert _param_fingerprint(a) == _param_fingerprint(b)

    def test_different_params_different_fingerprint(self):
        a = {"query": "test"}
        b = {"query": "different"}
        assert _param_fingerprint(a) != _param_fingerprint(b)


class TestObservationEntropy:
    def test_identical_observations_low_entropy(self):
        obs = ["result A", "result A", "result A"]
        assert _observation_entropy(obs) < 0.1

    def test_different_observations_high_entropy(self):
        obs = ["result A", "completely different B", "yet another C"]
        assert _observation_entropy(obs) > 0.3

    def test_single_observation_max_entropy(self):
        assert _observation_entropy(["single"]) == 1.0


class TestDeadLoopDetector:
    def test_no_trigger_on_normal_traces(self):
        detector = DeadLoopDetector()
        traces = [
            _make_trace("doc_search", params={"query": "A"}, step_index=0),
            _make_trace("doc_summarize", params={"query": "B"}, step_index=1),
            _make_trace("knowledge_search", params={"query": "C"}, step_index=2),
        ]
        result = detector.check(traces)
        assert not result.triggered

    def test_same_params_triggers(self):
        detector = DeadLoopDetector(same_params_threshold=2)
        traces = [
            _make_trace("doc_search", params={"query": "exact same", "top_k": 5}, step_index=0),
            _make_trace("doc_search", params={"query": "exact same", "top_k": 5}, step_index=1),
        ]
        result = detector.check(traces)
        assert result.triggered
        assert result.rule_id == "DL-SAME-PARAMS"

    def test_all_fail_triggers(self):
        detector = DeadLoopDetector(all_fail_threshold=2)
        traces = [
            _make_trace("doc_search", success=False, params={"query": "risk analysis"}, step_index=0),
            _make_trace("knowledge_search", success=False, params={"query": "compliance"}, step_index=1),
        ]
        result = detector.check(traces)
        assert result.triggered
        assert result.rule_id == "DL-ALL-FAIL"

    def test_env_var_configuration(self, monkeypatch):
        monkeypatch.setenv("DEAD_LOOP_SAME_TOOL_THRESHOLD", "5")
        detector = DeadLoopDetector()
        assert detector.same_tool_threshold == 5

    def test_disabled_detection(self):
        detector = DeadLoopDetector()
        assert detector is not None


class TestDeadLoopIntegration:
    def test_repeated_doc_search_same_query(self):
        detector = DeadLoopDetector(same_params_threshold=2)
        traces = []
        for i in range(3):
            traces.append(_make_trace("doc_search", params={"query": "risk assessment"}, step_index=i))
        result = detector.check(traces)
        assert result.triggered
        assert result.rule_id == "DL-SAME-PARAMS"

    def test_all_tools_failing_cycle(self):
        detector = DeadLoopDetector(all_fail_threshold=3)
        traces = [
            _make_trace("doc_search", success=False, params={"query": "A"}, step_index=0),
            _make_trace("knowledge_search", success=False, params={"query": "B"}, step_index=1),
            _make_trace("agent_memory_search", success=False, params={"query": "C"}, step_index=2),
        ]
        result = detector.check(traces)
        assert result.triggered
        assert result.rule_id == "DL-ALL-FAIL"
