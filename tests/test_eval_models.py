# tests/test_eval_models.py — 评测数据模型单元测试
"""
覆盖 EvalCase、EvalCaseResult、BaselineReport 的：
- 构建与默认值
- to_dict / from_dict 序列化往返
- 边界情况
"""
import json
from dataclasses import asdict

import pytest

from evaluation.eval_models import BaselineReport, EvalCase, EvalCaseResult


class TestEvalCase:
    """EvalCase 数据模型测试。"""

    def test_defaults(self):
        """默认值应正确。"""
        case = EvalCase(case_id="test", category="precise_recall",
                        difficulty="easy", question="?")
        assert case.case_id == "test"
        assert case.document_ids == []
        assert case.media_file is None
        assert case.expected_answer_keywords == []
        assert case.expected_tools == []
        assert case.forbidden_tools == []
        assert case.expected_strategy is None
        assert case.max_expected_steps == 3
        assert case.min_expected_steps == 1
        assert case.requires_media is False
        assert case.description == ""

    def test_full_fields(self):
        """所有字段可正常赋值。"""
        case = EvalCase(
            case_id="eval_001",
            category="precise_recall",
            difficulty="hard",
            question="什么是AI?",
            document_ids=["doc_1", "doc_2"],
            media_file="audio/sample.mp3",
            expected_answer_keywords=["AI", "人工智能"],
            expected_tools=["doc_search"],
            forbidden_tools=["knowledge_search"],
            expected_strategy="DIRECT_TOOL",
            max_expected_steps=2,
            min_expected_steps=1,
            requires_media=True,
            description="AI定义查询",
        )
        assert case.document_ids == ["doc_1", "doc_2"]
        assert case.media_file == "audio/sample.mp3"
        assert case.expected_strategy == "DIRECT_TOOL"
        assert case.max_expected_steps == 2
        assert case.requires_media is True

    def test_to_dict(self):
        """to_dict 输出可 JSON 序列化。"""
        case = EvalCase(
            case_id="eval_x",
            category="simple_direct",
            difficulty="easy",
            question="hello",
            expected_tools=[],
            expected_strategy="DIRECT_TOOL",
        )
        d = case.to_dict()
        assert d["case_id"] == "eval_x"
        assert d["category"] == "simple_direct"
        assert d["expected_strategy"] == "DIRECT_TOOL"
        # 确保可 JSON 序列化
        json_str = json.dumps(d, ensure_ascii=False)
        assert "eval_x" in json_str

    def test_from_dict(self):
        """from_dict 可从字典正确构建。"""
        data = {
            "case_id": "eval_001",
            "category": "keyword_extraction",
            "difficulty": "medium",
            "question": "提取关键词",
            "document_ids": ["doc_a"],
            "expected_answer_keywords": ["关键词"],
            "expected_tools": ["doc_keywords"],
            "expected_strategy": "DIRECT_TOOL",
            "max_expected_steps": 2,
            "min_expected_steps": 1,
            "description": "测试",
        }
        case = EvalCase.from_dict(data)
        assert case.case_id == "eval_001"
        assert case.category == "keyword_extraction"
        assert case.difficulty == "medium"
        assert case.document_ids == ["doc_a"]
        assert case.expected_strategy == "DIRECT_TOOL"

    def test_from_dict_missing_fields(self):
        """缺失字段应使用默认值。"""
        case = EvalCase.from_dict({"case_id": "minimal", "question": "?"})
        assert case.case_id == "minimal"
        assert case.category == ""
        assert case.difficulty == "medium"
        assert case.document_ids == []
        assert case.expected_tools == []

    def test_from_dict_empty(self):
        """空字典应返回全默认值。"""
        case = EvalCase.from_dict({})
        assert case.case_id == ""
        assert case.question == ""


class TestEvalCaseResult:
    """EvalCaseResult 测试。"""

    def test_defaults(self):
        """默认值正确。"""
        r = EvalCaseResult(case_id="test")
        assert r.case_id == "test"
        assert r.passed is False
        assert r.answer_quality is None
        assert r.keyword_hit_rate == 0.0
        assert r.trajectory is None
        assert r.router is None
        assert r.actual_strategy is None
        assert r.latency_ms == 0.0
        assert r.error is None

    def test_to_dict_basic(self):
        """to_dict 基本字段正确。"""
        r = EvalCaseResult(
            case_id="eval_001",
            passed=True,
            keyword_hit_rate=0.8,
            latency_ms=150.0,
        )
        d = r.to_dict()
        assert d["case_id"] == "eval_001"
        assert d["passed"] is True
        assert d["keyword_hit_rate"] == 0.8
        assert d["latency_ms"] == 150.0

    def test_to_dict_with_error(self):
        """错误信息正确输出。"""
        r = EvalCaseResult(
            case_id="eval_err",
            passed=False,
            error="LLM API 超时",
        )
        d = r.to_dict()
        assert d["error"] == "LLM API 超时"

    def test_to_dict_with_dict_trajectory(self):
        """trajectory 为 dict 时直接序列化。"""
        r = EvalCaseResult(
            case_id="eval_t",
            trajectory={"tools": ["doc_search"], "steps": 2},
        )
        d = r.to_dict()
        assert d["trajectory"] == {"tools": ["doc_search"], "steps": 2}


class TestBaselineReport:
    """BaselineReport 汇总报告测试。"""

    def test_defaults(self):
        """默认值正确。"""
        report = BaselineReport(
            timestamp="2026-06-10T00:00:00Z",
            total_cases=10,
            passed_cases=8,
            pass_rate=0.8,
        )
        assert report.total_cases == 10
        assert report.passed_cases == 8
        assert report.pass_rate == 0.8
        assert report.avg_answer_quality == {}
        assert report.avg_trajectory_score == 0.0
        assert report.router_accuracy == 0.0
        assert report.results == []
        assert report.regressions == []

    def test_with_results(self):
        """带结果的报告。"""
        results = [
            EvalCaseResult(case_id="c1", passed=True),
            EvalCaseResult(case_id="c2", passed=False),
        ]
        report = BaselineReport(
            timestamp="2026-06-10T00:00:00Z",
            total_cases=2,
            passed_cases=1,
            pass_rate=0.5,
            avg_answer_quality={"relevance": 0.8},
            results=results,
        )
        assert len(report.results) == 2
        assert report.pass_rate == 0.5
