"""
test_task_granularity.py — 任务粒度规范化回归测试（R-TG04）

覆盖：TG-S01~TG-S05

运行方式:
    python -m pytest tests/test_task_granularity.py -v
"""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock

from core.llm_client import AsyncLLMClient, LLMResponse, LLMTextBlock
from agents.types import Strategy


# ── 辅助 ──────────────────────────────────────────────────────────────────────

def _mock_response(text: str) -> LLMResponse:
    return LLMResponse(content=[LLMTextBlock(text=text)], raw={})


def _make_mock_client(response_text: str) -> AsyncLLMClient:
    client = MagicMock(spec=AsyncLLMClient)
    client.messages = MagicMock()
    client.messages.create = AsyncMock(return_value=_mock_response(response_text))
    return client


# ── TG-S01 / TG-S02：粒度增强 JSON 兼容性 ────────────────────────────────────

class TestGranularityTaskPlanParsing(unittest.TestCase):
    """TG-S01 + TG-S02：粒度增强后 TaskPlan 解析兼容性。"""

    def test_tg_s01_multi_task_with_deps(self):
        """TG-S01: 跨工具边界请求 → ≥2 子任务，depends_on 正确。"""
        import json
        from agents.supervisor_agent import TaskPlan

        data = json.dumps({
            "needs_decomposition": True,
            "tasks": [
                {"id": 1, "agent": "technical",
                 "instruction": "分析文档架构，列出至少 3 个关键技术组件及其交互关系",
                 "mode": "react", "depends_on": [], "on_failure": "skip"},
                {"id": 2, "agent": "review",
                 "instruction": "检查文档格式错误，列出发现的格式问题",
                 "mode": "react", "depends_on": [], "on_failure": "skip"},
            ],
            "strategy": "parallel",
        })
        client = _make_mock_client(data)
        from agents.supervisor_agent import SupervisorAgent
        supervisor = SupervisorAgent(client)

        plan = asyncio.run(supervisor.decompose(
            "分析这份技术文档的架构，并检查其中的格式错误"
        ))

        self.assertTrue(plan.needs_decomposition)
        self.assertGreaterEqual(len(plan.tasks), 2)
        self.assertEqual(plan.strategy, "parallel")

    def test_tg_s02_single_task(self):
        """TG-S02: 简单请求 → 1 子任务，instruction 含判断标准。"""
        import json
        from agents.supervisor_agent import TaskPlan

        data = json.dumps({
            "needs_decomposition": False,
            "tasks": [{"id": 1, "agent": "general",
                       "instruction": "用 3-5 个要点总结文档核心内容，每个要点附原文引用",
                       "mode": "react", "depends_on": [], "on_failure": "skip"}],
            "strategy": "sequential",
        })
        client = _make_mock_client(data)
        from agents.supervisor_agent import SupervisorAgent
        supervisor = SupervisorAgent(client)

        plan = asyncio.run(supervisor.decompose("总结这份文档"))

        self.assertFalse(plan.needs_decomposition)
        self.assertEqual(len(plan.tasks), 1)
        self.assertIn("要点", plan.tasks[0].instruction)


# ── TG-S03 / TG-S04：acceptance_criteria 兼容性 ──────────────────────────────

class TestAcceptanceCriteriaCompatibility(unittest.TestCase):
    """TG-S03 + TG-S04：acceptance_criteria 字段向前/向后兼容。"""

    def test_tg_s03_with_acceptance_criteria(self):
        """TG-S03: from_dict() 含 acceptance_criteria → 正确解析。"""
        from agents.supervisor_agent import TaskPlan

        data = {
            "needs_decomposition": True,
            "tasks": [
                {"id": 1, "agent": "technical",
                 "instruction": "分析文档架构",
                 "mode": "react", "depends_on": [],
                 "acceptance_criteria": "列出至少3个关键技术组件，每个附原文引用"},
            ],
            "strategy": "sequential",
        }
        plan = TaskPlan.from_dict(data)
        self.assertEqual(len(plan.tasks), 1)
        self.assertIsNotNone(plan.tasks[0].acceptance_criteria)
        self.assertIn("3个关键技术组件", plan.tasks[0].acceptance_criteria)

    def test_tg_s04_without_acceptance_criteria(self):
        """TG-S04: from_dict() 不含 acceptance_criteria → 向后兼容（值为 None）。"""
        from agents.supervisor_agent import TaskPlan

        data = {
            "needs_decomposition": False,
            "tasks": [
                {"id": 1, "agent": "general",
                 "instruction": "总结文档",
                 "mode": "react", "depends_on": []},
            ],
            "strategy": "sequential",
        }
        plan = TaskPlan.from_dict(data)
        self.assertEqual(len(plan.tasks), 1)
        self.assertIsNone(plan.tasks[0].acceptance_criteria)

    def test_to_prompt_text_shows_acceptance_criteria(self):
        """to_prompt_text() 在有 acceptance_criteria 时展示它。"""
        from agents.supervisor_agent import TaskPlan, SubTask

        plan = TaskPlan(
            tasks=[SubTask(
                id=1, agent="technical",
                instruction="分析架构",
                mode="react",
                acceptance_criteria="列出3个风险点",
            )],
            strategy="sequential",
        )
        text = plan.to_prompt_text()
        self.assertIn("criteria=列出3个风险点", text)

    def test_to_prompt_text_without_criteria_no_noise(self):
        """to_prompt_text() 在无 acceptance_criteria 时不展示 criteria 字段。"""
        from agents.supervisor_agent import TaskPlan, SubTask

        plan = TaskPlan(
            tasks=[SubTask(
                id=1, agent="general",
                instruction="总结文档",
                mode="react",
            )],
            strategy="sequential",
        )
        text = plan.to_prompt_text()
        self.assertNotIn("criteria=", text)


# ── TG-S05：Router 高风险动词 ─────────────────────────────────────────────────

class TestRouterRiskKeywords(unittest.TestCase):
    """TG-S05：WRITE_RISK_KEYWORDS 路由升级。"""

    def test_tg_s05_risk_keyword_not_direct_tool(self):
        """TG-S05: 含"发送"的请求 → Router 不走 DIRECT_TOOL。"""
        import asyncio
        from agents.execution_router import ExecutionRouter, WRITE_RISK_KEYWORDS

        # 验证常量存在
        self.assertIsInstance(WRITE_RISK_KEYWORDS, set)
        self.assertIn("发送", WRITE_RISK_KEYWORDS)

        # 无 LLM client 时走规则引擎
        router = ExecutionRouter(client=None)
        # 消息需 ≥20 字符以越过超短消息规则
        decision = asyncio.run(router.route("请帮我生成项目总结文档并且发送邮件给全体团队成员"))

        self.assertIsNotNone(decision)
        self.assertNotEqual(decision.strategy, Strategy.DIRECT_TOOL)

    def test_tg_s05_risk_plus_complex_is_plan_and_solve(self):
        """高风险动词 + 复杂关键词 → PLAN_AND_SOLVE。"""
        import asyncio
        from agents.execution_router import ExecutionRouter

        router = ExecutionRouter(client=None)
        # "提交"是 WRITE_RISK_KEYWORDS，"全面分析"是 COMPLEX_KEYWORDS
        # 消息需 ≥20 字符以越过超短消息规则
        decision = asyncio.run(router.route("请帮我全面分析这份项目文档并且提交审批意见"))

        self.assertEqual(decision.strategy, Strategy.PLAN_AND_SOLVE)
        self.assertEqual(decision.source, "rule:risk+complex")

    def test_tg_s05_risk_only_is_bounded_react(self):
        """仅高风险动词（无复杂关键词）→ BOUNDED_REACT。"""
        import asyncio
        from agents.execution_router import ExecutionRouter

        router = ExecutionRouter(client=None)
        # 消息需 ≥20 字符以越过超短消息规则
        decision = asyncio.run(router.route("请帮我把这份项目文档导出为PDF格式下载"))

        self.assertEqual(decision.strategy, Strategy.BOUNDED_REACT)
        self.assertEqual(decision.source, "rule:risk")


# ── 向后兼容：fallback_single_agent ──────────────────────────────────────────

class TestBackwardCompatibility(unittest.TestCase):
    """确保 fallback_single_agent 不因 acceptance_criteria 新增而受影响。"""

    def test_fallback_single_agent_still_works(self):
        from agents.supervisor_agent import TaskPlan

        plan = TaskPlan.fallback_single_agent("分析文档")
        self.assertEqual(len(plan.tasks), 1)
        self.assertEqual(plan.tasks[0].agent, "general")
        self.assertIsNone(plan.tasks[0].acceptance_criteria)
        self.assertFalse(plan.needs_decomposition)
