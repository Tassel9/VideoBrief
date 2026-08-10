"""
test_critic_agent.py — CriticAgent / _safe_parse_json / _should_skip_critic 单元测试

覆盖 PLAN §7.1 的 C01-C07，以及对 JSON 解析工具函数的独立测试。

运行方式（全部项目测试）:
    python -m pytest tests/test_critic_agent.py -v
    python -m unittest tests.test_critic_agent -v
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from core.llm_client import AsyncLLMClient, LLMResponse, LLMTextBlock


# ── 辅助：构建 mock LLMClient ──────────────────────────────────────────────────

def _mock_llm_response(text: str) -> LLMResponse:
    """构建一个模拟的 LLMResponse。"""
    return LLMResponse(content=[LLMTextBlock(text=text)], raw={"choices": [{"message": {"content": text}}]})


def _make_mock_client(response_text: str) -> AsyncLLMClient:
    """创建一个 mock AsyncLLMClient，其 messages.create 返回指定的文本。"""
    client = MagicMock(spec=AsyncLLMClient)
    client.messages = MagicMock()
    client.messages.create = AsyncMock(return_value=_mock_llm_response(response_text))
    return client


def _critic_pass_json() -> str:
    return json.dumps({"passed": True, "issues": [], "confidence": 0.95})


def _critic_fail_json(dimension: str = "grounding", detail: str = "引用超出证据范围") -> str:
    return json.dumps({
        "passed": False,
        "issues": [{"dimension": dimension, "detail": detail, "severity": "high"}],
        "confidence": 0.3,
    })


# ── _safe_parse_json 独立测试 ─────────────────────────────────────────────────

class TestSafeParseJson(unittest.TestCase):
    """测试 _safe_parse_json 的各种容错场景。"""

    @classmethod
    def setUpClass(cls):
        from agents.json_utils import _safe_parse_json
        cls._parse = staticmethod(_safe_parse_json)

    def test_direct_valid_json(self):
        """策略 1：直接解析有效的 JSON。"""
        result = self._parse('{"passed": true, "confidence": 0.95}')
        self.assertTrue(result["passed"])
        self.assertEqual(result["confidence"], 0.95)

    def test_json_in_code_block(self):
        """策略 2：提取 ```json ... ``` 代码块。"""
        raw = '```json\n{"passed": true, "issues": []}\n```'
        result = self._parse(raw)
        self.assertTrue(result["passed"])

    def test_json_in_plain_code_block(self):
        """策略 3：提取 ``` ... ``` 代码块中的 JSON。"""
        raw = 'Here is my review:\n```\n{"passed": false, "confidence": 0.3}\n```\nThat is all.'
        result = self._parse(raw)
        self.assertFalse(result["passed"])

    def test_extract_first_json_object(self):
        """策略 4：从混合文本中提取首个 JSON 对象。"""
        raw = '一些前缀文本 {"passed": true, "issues": [{"dimension": "accuracy", "detail": "ok", "severity": "low"}]} 后缀'
        result = self._parse(raw)
        self.assertTrue(result["passed"])
        self.assertEqual(len(result["issues"]), 1)

    def test_trailing_comma_fix(self):
        """策略 5：修复尾部逗号。"""
        raw = '{"passed": true, "issues": [],}'
        result = self._parse(raw)
        self.assertTrue(result["passed"])

    def test_single_quote_keys(self):
        """策略 6：替换单引号 key。"""
        raw = "{'passed': true, 'confidence': 0.5}"
        result = self._parse(raw)
        self.assertTrue(result["passed"])

    def test_all_strategies_fail(self):
        """全部策略失败时抛出 ValueError。"""
        with self.assertRaises(ValueError):
            self._parse("这不是 JSON，也没有任何 JSON 结构")

    def test_nested_json_object(self):
        """处理嵌套的 JSON 对象。"""
        raw = '{"passed": false, "issues": [{"dimension": "grounding", "detail": "幻觉", "severity": "high"}], "confidence": 0.2}'
        result = self._parse(raw)
        self.assertFalse(result["passed"])
        self.assertEqual(result["issues"][0]["severity"], "high")


# ── _should_skip_critic 测试 ──────────────────────────────────────────────────

class TestShouldSkipCritic(unittest.TestCase):
    """测试 Critic 审查跳过条件判断。"""

    @classmethod
    def setUpClass(cls):
        from agents.critic_agent import _should_skip_critic
        cls._skip = staticmethod(_should_skip_critic)

    def test_short_message_skip(self):
        """消息长度 < 10 跳过。"""
        self.assertTrue(self._skip("hi", ""))
        self.assertTrue(self._skip("hello", ""))

    def test_greeting_skip(self):
        """命中 GREETING 集合跳过。"""
        for g in ["你好", "hi", "hello", "谢谢", "再见", "bye"]:
            with self.subTest(greeting=g):
                self.assertTrue(self._skip(g, ""))

    def test_skip_review_keyword(self):
        """用户明确要求不审查跳过。"""
        self.assertTrue(self._skip("请快速回答这个问题", ""))
        self.assertTrue(self._skip("不用检查直接给答案", ""))
        self.assertTrue(self._skip("skip review please", ""))

    def test_short_query_skip(self):
        """纯事实短查询跳过。"""
        self.assertTrue(self._skip("什么是JSON", "query"))

    def test_normal_question_not_skip(self):
        """正常的复杂问题不跳过。"""
        self.assertFalse(self._skip("请分析这份文档的接口定义是否完整", "technical"))
        self.assertFalse(self._skip("帮我检查这段文字有没有错别字和语法错误", "review"))

    def test_long_query_not_skip(self):
        """长查询不跳过。"""
        msg = "请详细解释这个 API 的入参、出参、错误码和认证方式，并给出使用示例"
        self.assertFalse(self._skip(msg, "query"))


# ── CriticAgent 核心测试 ──────────────────────────────────────────────────────

class TestCriticAgentCore(unittest.TestCase):
    """测试 CriticAgent.review() 核心逻辑。"""

    def setUp(self):
        from agents.critic_agent import CriticAgent
        self.CriticAgent = CriticAgent
        self.evidence = ["文档第3.2节定义了接口参数 username 和 password。"]

    # ── C01: Critic 判定通过 ──────────────────────────────────────────────

    def test_c01_critic_passes_correct_answer(self):
        """C01: Critic 对正确答案返回 passed=true。"""
        client = _make_mock_client(_critic_pass_json())
        critic = self.CriticAgent(client)

        result = asyncio.run(critic.review(
            question="接口有哪些参数？",
            answer="接口有 username 和 password 两个参数，定义在第3.2节。",
            evidence_chunks=self.evidence,
        ))

        self.assertTrue(result.passed)
        self.assertEqual(len(result.issues), 0)
        self.assertGreater(result.confidence, 0.5)

    def test_critic_uses_registry_system_prompt_and_trace(self):
        """Critic 使用 PromptRegistry 注入的 system prompt，并暴露版本 trace。"""
        from agents.prompt_registry import PromptRegistry

        client = _make_mock_client(_critic_pass_json())
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "critic.yaml").write_text(
                """versions:
  - version: "v9.0"
    date: "2026-06-25"
    changelog: "unit test critic prompt"
    template: "UNIT_CRITIC_SYSTEM_PROMPT"
""",
                encoding="utf-8",
            )
            registry = PromptRegistry(prompts_dir=tmp, strict=True)
            critic = self.CriticAgent(client, prompt_registry=registry)

            result = asyncio.run(critic.review(
                question="接口有哪些参数？",
                answer="接口有 username 和 password 两个参数。",
                evidence_chunks=self.evidence,
            ))

        self.assertTrue(result.passed)
        call_kwargs = client.messages.create.call_args.kwargs
        self.assertEqual(call_kwargs["system"], "UNIT_CRITIC_SYSTEM_PROMPT")
        self.assertEqual(critic.prompt_trace()["version"], "v9.0")

    # ── C02: Critic 检测幻觉 ──────────────────────────────────────────────

    def test_c02_critic_catches_hallucination(self):
        """C02: Critic 对含幻觉回答返回 passed=false 并标记 HALLUCINATION。"""
        client = _make_mock_client(_critic_fail_json("grounding", "回答声称存在第5.3节，但证据中只有5.1和5.2节"))
        critic = self.CriticAgent(client)

        result = asyncio.run(critic.review(
            question="接口有哪些参数？",
            answer="接口有 username、password 和 email 三个参数，定义在第5.3节。",
            evidence_chunks=self.evidence,
        ))

        self.assertFalse(result.passed)
        self.assertGreater(len(result.issues), 0)
        self.assertEqual(result.issues[0].dimension, "grounding")
        self.assertEqual(result.severity, "high")

    # ── C07: JSON 解析失败降级 ────────────────────────────────────────────

    def test_c07_json_parse_failure_fallback(self):
        """C07: Critic 返回非 JSON 时降级为直接通过。"""
        client = _make_mock_client("我不是一个合法的 JSON 响应")
        critic = self.CriticAgent(client)

        result = asyncio.run(critic.review(
            question="测试问题",
            answer="测试回答",
            evidence_chunks=self.evidence,
        ))

        # 降级为通过
        self.assertTrue(result.passed)
        self.assertEqual(result.confidence, 0.0)

    # ── LLM 调用失败降级 ──────────────────────────────────────────────────

    def test_llm_call_failure_fallback(self):
        """LLM 调用异常时降级为直接通过。"""
        client = MagicMock(spec=AsyncLLMClient)
        client.messages = MagicMock()
        client.messages.create = AsyncMock(side_effect=RuntimeError("Connection timeout"))

        critic = self.CriticAgent(client)
        result = asyncio.run(critic.review(
            question="测试问题",
            answer="测试回答",
            evidence_chunks=self.evidence,
        ))

        self.assertTrue(result.passed)
        self.assertEqual(result.confidence, 0.0)

    # ── 跨请求熔断测试 ────────────────────────────────────────────────────

    def test_circuit_breaker_triggers_after_consecutive_fails(self):
        """连续 CRITIC_CONSECUTIVE_FAIL 次不通过后触发熔断。"""
        from agents.critic_agent import CRITIC_CONSECUTIVE_FAIL

        fail_json = _critic_fail_json()
        client = _make_mock_client(fail_json)
        critic = self.CriticAgent(client)

        # 连续多次不通过
        for i in range(CRITIC_CONSECUTIVE_FAIL):
            result = asyncio.run(critic.review(
                question=f"测试{i}",
                answer="含幻觉的回答",
                evidence_chunks=self.evidence,
            ))
            self.assertFalse(result.passed, f"第{i+1}次应不通过")

        # 熔断后
        self.assertTrue(critic.disabled)

        # 熔断后直接返回 passed=True（不调 LLM）
        result = asyncio.run(critic.review(
            question="新问题",
            answer="新回答",
            evidence_chunks=self.evidence,
        ))
        self.assertTrue(result.passed)
        self.assertEqual(result.confidence, 1.0)

    def test_circuit_breaker_resets_on_pass(self):
        """一次通过后重置连续不通过计数。"""
        from agents.critic_agent import CRITIC_CONSECUTIVE_FAIL

        fail_json = _critic_fail_json()
        client_fail = _make_mock_client(fail_json)
        critic = self.CriticAgent(client_fail)

        # 先失败 N-1 次
        for i in range(CRITIC_CONSECUTIVE_FAIL - 1):
            asyncio.run(critic.review(
                question=f"测试{i}",
                answer="含幻觉的回答",
                evidence_chunks=self.evidence,
            ))

        # 此时还未熔断
        self.assertFalse(critic.disabled)

        # 一次通过 → 重置计数
        client_pass = _make_mock_client(_critic_pass_json())
        critic._client = client_pass
        asyncio.run(critic.review(
            question="正常问题",
            answer="正常回答",
            evidence_chunks=self.evidence,
        ))
        self.assertEqual(critic.consecutive_fail_count, 0)

    def test_reset_circuit_breaker(self):
        """人工恢复熔断。"""
        from agents.critic_agent import CRITIC_CONSECUTIVE_FAIL

        fail_json = _critic_fail_json()
        client = _make_mock_client(fail_json)
        critic = self.CriticAgent(client)

        for _ in range(CRITIC_CONSECUTIVE_FAIL):
            asyncio.run(critic.review(
                question="test",
                answer="bad answer",
                evidence_chunks=self.evidence,
            ))

        self.assertTrue(critic.disabled)

        critic.reset_circuit_breaker()
        self.assertFalse(critic.disabled)
        self.assertEqual(critic.consecutive_fail_count, 0)

    # ── 审查严重级别计算 ──────────────────────────────────────────────────

    def test_severity_level_calculation(self):
        """多个 issue 时取最高严重级别。"""
        multi_issue_json = json.dumps({
            "passed": False,
            "issues": [
                {"dimension": "format", "detail": "缺少代码块", "severity": "low"},
                {"dimension": "grounding", "detail": "幻觉", "severity": "high"},
                {"dimension": "completeness", "detail": "不完整", "severity": "medium"},
            ],
            "confidence": 0.4,
        })
        client = _make_mock_client(multi_issue_json)
        critic = self.CriticAgent(client)

        result = asyncio.run(critic.review(
            question="问题",
            answer="回答",
            evidence_chunks=self.evidence,
        ))

        self.assertFalse(result.passed)
        self.assertEqual(result.severity, "high")
        self.assertEqual(len(result.issues), 3)


# ── CriticResult / CriticIssue 数据结构测试 ───────────────────────────────────

class TestCriticDataStructures(unittest.TestCase):
    """测试 CriticResult 和 CriticIssue 数据类。"""

    def test_critic_issue_creation(self):
        from agents.critic_agent import CriticIssue
        issue = CriticIssue(dimension="grounding", detail="幻觉: 引用不存在", severity="high")
        self.assertEqual(issue.dimension, "grounding")
        self.assertEqual(issue.severity, "high")

    def test_critic_result_defaults(self):
        from agents.critic_agent import CriticResult
        result = CriticResult(passed=True)
        self.assertTrue(result.passed)
        self.assertEqual(result.issues, [])
        self.assertEqual(result.severity, "low")
        self.assertEqual(result.confidence, 1.0)

    def test_critic_result_with_issues(self):
        from agents.critic_agent import CriticResult, CriticIssue
        issue = CriticIssue(dimension="accuracy", detail="错误", severity="medium")
        result = CriticResult(passed=False, issues=[issue], severity="medium", confidence=0.5)
        self.assertFalse(result.passed)
        self.assertEqual(len(result.issues), 1)


if __name__ == "__main__":
    unittest.main()
