# tests/test_phase3_4.py — Phase 3/4 组件单元测试
# AgentTool / AgentCard / A2A API
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from core.llm_client import AsyncLLMClient, LLMResponse, LLMTextBlock


def _mock_llm_response(text: str) -> LLMResponse:
    return LLMResponse(content=[LLMTextBlock(text=text)], raw={"choices": [{"message": {"content": text}}]})


def _make_mock_client(response_text: str = "test response") -> AsyncLLMClient:
    client = MagicMock(spec=AsyncLLMClient)
    client.messages = MagicMock()
    client.messages.create = AsyncMock(return_value=_mock_llm_response(response_text))
    return client


def _make_mock_agent(agent_type_value: str = "general"):
    """创建一个 mock Agent 用于测试。"""
    from agents.base import BaseAgent
    agent = MagicMock(spec=BaseAgent)
    agent.agent_type = MagicMock()
    agent.agent_type.value = agent_type_value
    agent.handle = AsyncMock()
    from agents.base import AgentResponse
    from agents.types import AgentType
    agent.handle.return_value = AgentResponse(
        agent_type=AgentType.GENERAL, content="Mock 回答", success=True,
    )
    return agent


# ── AgentTool 测试 ─────────────────────────────────────────────────────────────

class TestAgentTool(unittest.TestCase):

    def test_agent_tool_creation(self):
        """AgentTool 基本创建。"""
        from agents.agent_tool import AgentTool
        agent = _make_mock_agent("review")
        tool = AgentTool(
            agent=agent,
            description="文档审校工具",
        )
        self.assertEqual(tool.name, "agent_review")
        self.assertEqual(tool.description, "文档审校工具")

    def test_agent_tool_call_success(self):
        """AgentTool 成功调用。"""
        from agents.agent_tool import AgentTool
        agent = _make_mock_agent("technical")
        tool = AgentTool(agent=agent, description="分析工具")

        result = asyncio.run(tool.call({"input": "分析文档结构"}))

        self.assertTrue(result.success)
        self.assertIn("Mock 回答", result.content)
        self.assertEqual(result.agent_type, "technical")
        self.assertEqual(result.depth, 1)

    def test_agent_tool_call_missing_input(self):
        """缺少 input 参数。"""
        from agents.agent_tool import AgentTool
        agent = _make_mock_agent("general")
        tool = AgentTool(agent=agent, description="通用工具")

        result = asyncio.run(tool.call({}))

        self.assertFalse(result.success)
        self.assertIn("缺少 input", result.content)

    def test_agent_tool_max_depth_exceeded(self):
        """达到最大调用深度。"""
        from agents.agent_tool import AgentTool
        agent = _make_mock_agent("general")
        tool = AgentTool(agent=agent, description="工具", max_depth=2)

        result = asyncio.run(tool.call(
            {"input": "test"},
            context={"depth": 2},  # 当前深度 2 → 新深度 3 > max_depth 2
        ))

        self.assertFalse(result.success)
        self.assertIn("最大调用深度", result.content)
        self.assertEqual(result.depth, 3)

    def test_agent_tool_depth_within_limit(self):
        """调用深度在限制内。"""
        from agents.agent_tool import AgentTool
        agent = _make_mock_agent("general")
        tool = AgentTool(agent=agent, description="工具", max_depth=3)

        result = asyncio.run(tool.call(
            {"input": "test"},
            context={"depth": 1},
        ))

        self.assertTrue(result.success)
        self.assertEqual(result.depth, 2)

    def test_agent_tool_handler_error(self):
        """Agent handler 异常。"""
        from agents.agent_tool import AgentTool
        agent = _make_mock_agent("general")
        agent.handle = AsyncMock(side_effect=RuntimeError("Agent 崩溃"))
        tool = AgentTool(agent=agent, description="工具")

        result = asyncio.run(tool.call({"input": "test"}))

        self.assertFalse(result.success)
        self.assertIn("Agent 崩溃", result.error)

    def test_to_tool_conversion(self):
        """转换为 MCP Tool 对象。"""
        from agents.agent_tool import AgentTool
        agent = _make_mock_agent("review")
        tool = AgentTool(agent=agent, description="审校工具")
        mcp_tool = tool.to_tool()
        self.assertEqual(mcp_tool.name, "agent_review")
        self.assertEqual(mcp_tool.category, "agent")

    def test_to_dict(self):
        """序列化为字典。"""
        from agents.agent_tool import AgentTool
        agent = _make_mock_agent("technical")
        tool = AgentTool(agent=agent, description="分析工具")
        d = tool.to_dict()
        self.assertEqual(d["name"], "agent_technical")
        self.assertEqual(d["agent_type"], "technical")

    def test_mcp_handler_returns_list(self):
        """MCP handler 返回 List[Dict]。"""
        from agents.agent_tool import AgentTool
        agent = _make_mock_agent("general")
        tool = AgentTool(agent=agent, description="工具")
        result = asyncio.run(tool._mcp_handler({"input": "test"}))
        self.assertIsInstance(result, list)
        self.assertEqual(len(result), 1)
        self.assertIn("content", result[0])


# ── AgentCard 测试 ─────────────────────────────────────────────────────────────

class TestAgentCard(unittest.TestCase):

    def test_agent_skill_creation(self):
        """AgentSkill 基本创建。"""
        from agents.agent_card import AgentSkill
        skill = AgentSkill(
            id="proofread", name="校对", description="检查错别字",
            examples=["检查这段文字"],
            when_to_use="需要审校时",
            allowed_tools=["doc_proofread"],
            allowed_agents=["review"],
        )
        self.assertEqual(skill.id, "proofread")
        self.assertEqual(len(skill.examples), 1)
        self.assertEqual(skill.allowed_tools, ["doc_proofread"])
        self.assertEqual(skill.allowed_agents, ["review"])

    def test_agent_card_creation(self):
        """AgentCard 基本创建。"""
        from agents.agent_card import AgentCard
        card = AgentCard(
            name="测试 Agent",
            description="测试用",
            version="1.0",
        )
        self.assertEqual(card.name, "测试 Agent")
        self.assertEqual(card.input_modes, ["text"])
        self.assertEqual(card.output_modes, ["text"])

    def test_add_remove_skill(self):
        """添加和移除技能。"""
        from agents.agent_card import AgentCard, AgentSkill
        card = AgentCard(name="Test", description="Test")
        skill = AgentSkill(id="s1", name="Skill 1", description="desc")
        card.add_skill(skill)
        self.assertEqual(len(card.skills), 1)
        card.remove_skill("s1")
        self.assertEqual(len(card.skills), 0)

    def test_add_duplicate_skill_overwrites(self):
        """重复 ID 覆盖。"""
        from agents.agent_card import AgentCard, AgentSkill
        card = AgentCard(name="Test", description="Test")
        card.add_skill(AgentSkill(id="s1", name="v1", description="d1"))
        card.add_skill(AgentSkill(id="s1", name="v2", description="d2"))
        self.assertEqual(len(card.skills), 1)
        self.assertEqual(card.skills[0].name, "v2")

    def test_to_dict(self):
        """序列化。"""
        from agents.agent_card import AgentCard, AgentSkill
        card = AgentCard(
            name="DocFlow Test", description="测试 Agent", version="2.0",
            agent_type="general", model="deepseek-v4-flash",
            skills=[AgentSkill(id="qa", name="问答", description="回答问题")],
            metadata={"tools": ["agent_general"]},
        )
        d = card.to_dict()
        self.assertEqual(d["name"], "DocFlow Test")
        self.assertEqual(d["agent_type"], "general")
        self.assertEqual(len(d["skills"]), 1)
        self.assertIn("allowed_tools", d["skills"][0])
        self.assertIn("allowed_agents", d["skills"][0])
        self.assertEqual(d["tools"], ["agent_general"])

    def test_agent_skill_from_skill_entry(self):
        """从 SkillEntry 样式对象创建 AgentSkill。"""
        from types import SimpleNamespace
        from agents.agent_card import AgentSkill

        entry = SimpleNamespace(
            name="doc_summarize",
            display_name="文档摘要",
            description="生成摘要",
            when_to_use="需要总结时",
            allowed_tools=["doc_summarize"],
            allowed_agents=["general", "technical"],
            context="inline",
            model_override="",
            paths=["**/*.pdf"],
            user_invocable=True,
            input_schema={"type": "object"},
            output_schema={"type": "object"},
        )

        skill = AgentSkill.from_skill_entry(entry)

        self.assertEqual(skill.id, "doc_summarize")
        self.assertEqual(skill.name, "文档摘要")
        self.assertEqual(skill.allowed_agents, ["general", "technical"])
        self.assertTrue(skill.user_invocable)

    def test_from_agent(self):
        """从 Agent 实例创建默认卡片。"""
        from agents.agent_card import AgentCard
        agent = _make_mock_agent("review")
        card = AgentCard.from_agent(agent, version="2.3.0")
        self.assertEqual(card.agent_type, "review")
        self.assertEqual(card.version, "2.3.0")

    def test_default_cards_exist(self):
        """预置卡片存在。"""
        from agents.agent_card import DEFAULT_CARDS
        self.assertIn("general", DEFAULT_CARDS)
        self.assertIn("technical", DEFAULT_CARDS)
        self.assertIn("review", DEFAULT_CARDS)

    def test_default_card_has_skills(self):
        """预置卡片包含技能。"""
        from agents.agent_card import DEFAULT_CARDS
        self.assertGreater(len(DEFAULT_CARDS["general"].skills), 0)
        self.assertGreater(len(DEFAULT_CARDS["review"].skills), 0)
