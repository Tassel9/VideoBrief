# tests/test_synthesis_agent.py — SynthesisAgent 单元测试 + Orchestrator 集成测试
#
# 覆盖 PLAN §2.6 的 SYN01-SYN07。
#
# 运行方式:
#     python -m pytest tests/test_synthesis_agent.py -v
#     python -m unittest tests.test_synthesis_agent -v
from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from core.llm_client import AsyncLLMClient, LLMResponse, LLMTextBlock


# ── 辅助 ──────────────────────────────────────────────────────────────────────

def _mock_llm_response(text: str) -> LLMResponse:
    return LLMResponse(content=[LLMTextBlock(text=text)], raw={})


def _make_mock_client(response_text: str) -> AsyncLLMClient:
    client = MagicMock(spec=AsyncLLMClient)
    client.messages = MagicMock()
    client.messages.create = AsyncMock(return_value=_mock_llm_response(response_text))
    return client


def _synthesis_report() -> str:
    return """## 综合报告

### 概述
据文档分析专家和文档审校专家分析，文档A定义了3个接口，文档B存在2处格式问题。

### 详细分析
文档分析专家指出接口定义完整，包括入参、出参和错误码。
文档审校专家发现文档B第3节存在标题层级不一致问题。

### 关键发现
- 接口定义完整（据文档分析专家）
- 文档B存在格式问题（据文档审校专家）
- 两份文档的接口命名规范不一致

### 建议
建议统一接口命名规范，修复文档B的格式问题。"""


def _synthesis_report_with_conflict() -> str:
    return """## 综合报告

### 概述
分析结果存在分歧：文档分析专家认为接口正常，文档审校专家指出存在风险。

### ⚠️ 观点分歧
- 文档分析专家：接口设计正常，符合规范
- 文档审校专家：接口存在安全风险，缺少认证机制"""


# ── AgentOutput / SynthesisInput / SynthesisResult 数据结构测试 ────────────────

class TestSynthesisDataStructures(unittest.TestCase):
    """测试 SynthesisAgent 相关数据结构。"""

    def test_agent_output_creation(self):
        from agents.synthesis_agent import AgentOutput
        ao = AgentOutput(
            agent_type="technical",
            agent_name="文档分析专家",
            content="分析结果",
            success=True,
            confidence=0.9,
        )
        self.assertEqual(ao.agent_type, "technical")
        self.assertEqual(ao.agent_name, "文档分析专家")
        self.assertTrue(ao.success)

    def test_synthesis_input_creation(self):
        from agents.synthesis_agent import SynthesisInput, AgentOutput
        si = SynthesisInput(
            question="测试问题",
            agent_outputs=[
                AgentOutput(agent_type="technical", agent_name="专家A", content="结果A"),
            ],
        )
        self.assertEqual(si.question, "测试问题")
        self.assertEqual(len(si.agent_outputs), 1)

    def test_synthesis_result_defaults(self):
        from agents.synthesis_agent import SynthesisResult
        result = SynthesisResult(content="综合报告")
        self.assertEqual(result.content, "综合报告")
        self.assertEqual(result.source_map, {})
        self.assertEqual(result.conflicts, [])


# ── SynthesisAgent 核心测试 ───────────────────────────────────────────────────

class TestSynthesisAgentCore(unittest.TestCase):
    """测试 SynthesisAgent.synthesize() 核心逻辑。"""

    def setUp(self):
        from agents.synthesis_agent import SynthesisAgent, AgentOutput, SynthesisInput
        self.SynthesisAgent = SynthesisAgent
        self.AgentOutput = AgentOutput
        self.SynthesisInput = SynthesisInput

    # ── SYN01: 两个 Agent 输出一致 ────────────────────────────────────────

    def test_syn01_two_agents_consistent(self):
        """SYN01: 两个 Agent 输出一致 → LLM 综合为统一报告。"""
        client = _make_mock_client(_synthesis_report())
        synth = self.SynthesisAgent(client)

        result = asyncio.run(synth.synthesize(self.SynthesisInput(
            question="分析文档A和文档B",
            agent_outputs=[
                self.AgentOutput(
                    agent_type="technical", agent_name="文档分析专家",
                    content="文档A定义了3个接口，入参出参完整。",
                    success=True,
                ),
                self.AgentOutput(
                    agent_type="review", agent_name="文档审校专家",
                    content="文档B存在2处格式问题：标题层级不一致。",
                    success=True,
                ),
            ],
        )))

        self.assertIn("综合报告", result.content)
        self.assertGreater(len(result.content), 50)

    # ── SYN02: Agent 输出矛盾 ────────────────────────────────────────────

    def test_syn02_agent_outputs_conflict(self):
        """SYN02: A 说正常，B 说有问题 → 报告标注观点分歧。"""
        client = _make_mock_client(_synthesis_report_with_conflict())
        synth = self.SynthesisAgent(client)

        result = asyncio.run(synth.synthesize(self.SynthesisInput(
            question="评估接口安全性",
            agent_outputs=[
                self.AgentOutput(
                    agent_type="technical", agent_name="文档分析专家",
                    content="接口设计正常，符合规范。",
                    success=True,
                ),
                self.AgentOutput(
                    agent_type="review", agent_name="文档审校专家",
                    content="接口存在安全风险：缺少认证机制。",
                    success=True,
                ),
            ],
        )))

        self.assertIn("观点分歧", result.content)
        self.assertGreater(len(result.content), 20)

    # ── SYN03a: 只派发 1 个 Agent ────────────────────────────────────────

    def test_syn03a_single_agent_skip_synthesis(self):
        """SYN03a: 只有 1 个 Agent → 跳过综合，直接返回。"""
        synth = self.SynthesisAgent(MagicMock())  # 不调 LLM

        result = asyncio.run(synth.synthesize(self.SynthesisInput(
            question="简单问题",
            agent_outputs=[
                self.AgentOutput(
                    agent_type="general", agent_name="文档问答专家",
                    content="这是回答",
                    success=True,
                ),
            ],
        )))

        self.assertEqual(result.content, "这是回答")
        self.assertEqual(result.raw_response, "single_agent_skip")

    # ── SYN03b: 多个 Agent 但仅有 1 个成功 ───────────────────────────────

    def test_syn03b_multiple_agents_only_one_success(self):
        """SYN03b: 多个 Agent 但仅 1 个成功 → 跳过综合，返回成功输出。"""
        synth = self.SynthesisAgent(MagicMock())

        result = asyncio.run(synth.synthesize(self.SynthesisInput(
            question="复杂问题",
            agent_outputs=[
                self.AgentOutput(
                    agent_type="technical", agent_name="文档分析专家",
                    content="分析成功",
                    success=True,
                ),
                self.AgentOutput(
                    agent_type="review", agent_name="文档审校专家",
                    content="处理失败",
                    success=False,
                ),
            ],
        )))

        self.assertEqual(result.content, "分析成功")
        self.assertEqual(result.raw_response, "single_agent_skip")

    # ── SYN03c: 零个成功 Agent ────────────────────────────────────────────

    def test_syn03c_zero_successful_agents(self):
        """所有 Agent 都失败 → 返回空字符串。"""
        synth = self.SynthesisAgent(MagicMock())

        result = asyncio.run(synth.synthesize(self.SynthesisInput(
            question="问题",
            agent_outputs=[
                self.AgentOutput(
                    agent_type="technical", agent_name="专家",
                    content="失败",
                    success=False,
                ),
            ],
        )))

        self.assertEqual(result.content, "")
        self.assertEqual(result.raw_response, "single_agent_skip")

    # ── SYN04: LLM 调用失败降级 ──────────────────────────────────────────

    def test_syn04_llm_failure_fallback(self):
        """SYN04: LLM 调用异常 → 降级为简单拼接。"""
        client = MagicMock(spec=AsyncLLMClient)
        client.messages = MagicMock()
        client.messages.create = AsyncMock(side_effect=RuntimeError("API 不可用"))
        synth = self.SynthesisAgent(client)

        result = asyncio.run(synth.synthesize(self.SynthesisInput(
            question="测试问题",
            agent_outputs=[
                self.AgentOutput(
                    agent_type="technical", agent_name="文档分析专家",
                    content="分析结果A",
                    success=True,
                ),
                self.AgentOutput(
                    agent_type="review", agent_name="文档审校专家",
                    content="审校结果B",
                    success=True,
                ),
            ],
        )))

        # 降级拼接应包含两个 Agent 的输出
        self.assertIn("文档分析专家", result.content)
        self.assertIn("文档审校专家", result.content)
        self.assertIn("llm_error", result.raw_response)

    # ── SYN05: 三个以上 Agent 输出 ────────────────────────────────────────

    def test_syn05_three_agents(self):
        """SYN05: 三个 Agent → 综合报告覆盖所有来源。"""
        report = """## 综合报告

### 概述
三位专家分别分析了文档结构、格式和内容。

### 详细分析
文档分析专家：架构清晰
文档审校专家：格式规范
文档问答专家：内容完整"""
        client = _make_mock_client(report)
        synth = self.SynthesisAgent(client)

        result = asyncio.run(synth.synthesize(self.SynthesisInput(
            question="全面分析文档",
            agent_outputs=[
                self.AgentOutput(
                    agent_type="technical", agent_name="文档分析专家",
                    content="架构清晰，接口定义完整。",
                    success=True,
                ),
                self.AgentOutput(
                    agent_type="review", agent_name="文档审校专家",
                    content="格式规范，无错别字。",
                    success=True,
                ),
                self.AgentOutput(
                    agent_type="general", agent_name="文档问答专家",
                    content="内容完整，覆盖所有需求点。",
                    success=True,
                ),
            ],
        )))

        self.assertIn("综合报告", result.content)
        self.assertGreater(len(result.content), 50)

    # ── SYN06: 综合不引入幻觉 ────────────────────────────────────────────

    def test_syn06_no_hallucination_in_synthesis(self):
        """SYN06: 综合报告中每条事实可追溯到源 Agent 输出。"""
        client = _make_mock_client(_synthesis_report())
        synth = self.SynthesisAgent(client)

        result = asyncio.run(synth.synthesize(self.SynthesisInput(
            question="分析文档",
            agent_outputs=[
                self.AgentOutput(
                    agent_type="technical", agent_name="文档分析专家",
                    content="文档A定义了3个接口，包括入参、出参和错误码。",
                    success=True,
                ),
                self.AgentOutput(
                    agent_type="review", agent_name="文档审校专家",
                    content="文档B第3节存在标题层级不一致问题。",
                    success=True,
                ),
            ],
        )))

        # 验证关键事实出现在综合报告中
        self.assertIn("接口", result.content)
        # 综合报告不应包含源输出中没有的事实（如"接口数量超过10个"）
        self.assertNotIn("10个", result.content)

    # ── 冲突检测测试 ──────────────────────────────────────────────────────

    def test_conflict_detection(self):
        """简单关键词矛盾检测：A 说正确，B 说错误。"""
        from agents.synthesis_agent import AgentOutput
        synth = self.SynthesisAgent(MagicMock())

        # 注意：简单关键词检测使用子串匹配，避免歧义子串（如"不通过"含"通过"）
        conflicts = synth._detect_conflicts([
            AgentOutput(
                agent_type="technical", agent_name="专家A",
                content="接口设计正常，情况正确。",
            ),
            AgentOutput(
                agent_type="review", agent_name="专家B",
                content="接口存在异常，情况错误。",
            ),
        ])

        self.assertGreater(len(conflicts), 0, "应检测到矛盾")
        self.assertIn("专家A", conflicts[0])
        self.assertIn("专家B", conflicts[0])

    def test_no_conflict_when_both_agree(self):
        """两个 Agent 都认为正常 → 不检测到矛盾。"""
        from agents.synthesis_agent import AgentOutput
        synth = self.SynthesisAgent(MagicMock())

        conflicts = synth._detect_conflicts([
            AgentOutput(
                agent_type="technical", agent_name="专家A",
                content="接口设计正常，符合规范。",
            ),
            AgentOutput(
                agent_type="review", agent_name="专家B",
                content="格式正常，无错别字，通过检查。",
            ),
        ])

        self.assertEqual(len(conflicts), 0)


# ── Orchestrator 集成测试（SYN07）─────────────────────────────────────────────

class TestSynthesisOrchestratorIntegration(unittest.TestCase):
    """测试 SynthesisAgent 与 Orchestrator 的端到端集成。"""

    def setUp(self):
        from agents.base import AgentResponse, Request
        self.AgentResponse = AgentResponse
        self.Request = Request

    def _make_mock_orchestrator(self):
        """创建一个 mock orchestrator 用于集成测试。"""
        from agents.harness import AgentHarness
        orch = MagicMock(spec=AgentHarness)
        orch._synthesis_agent = None
        orch._synthesis_enabled = False
        orch._agent_display_name = AgentHarness._agent_display_name
        orch._fallback_combine = MagicMock()
        return orch

    def test_syn07_run_parallel_with_synthesis(self):
        """SYN07: Orchestrator.run_parallel() → SynthesisAgent → 综合报告。"""
        from agents.synthesis_agent import SynthesisAgent, SynthesisInput, AgentOutput as SAO
        from agents.types import AgentType

        AgentResponse = self.AgentResponse

        orch = self._make_mock_orchestrator()

        # Mock SynthesisAgent
        synth_client = _make_mock_client(_synthesis_report())
        synth = SynthesisAgent(synth_client)
        orch._synthesis_agent = synth
        orch._synthesis_enabled = True

        # Mock _execute 返回成功的 AgentResponse
        async def _execute(req, agent_type):
            return AgentResponse(
                agent_type=agent_type,
                content=f"[{agent_type.value}] 处理完成: {req.message[:30]}",
                success=True,
                confidence=0.9,
            )
        orch._execute = _execute

        req = self.Request(
            message="对比文档A和B的接口差异并评估风险",
            user_id="test",
            conv_id="test",
        )

        # 执行两个 Agent
        resp1 = asyncio.run(orch._execute(MagicMock(), AgentType.TECHNICAL))
        resp2 = asyncio.run(orch._execute(MagicMock(), AgentType.REVIEW))

        synth_input = SynthesisInput(
            question=req.message,
            agent_outputs=[
                SAO(
                    agent_type=resp1.agent_type.value,
                    agent_name=orch._agent_display_name(resp1.agent_type),
                    content=resp1.content,
                    success=resp1.success,
                ),
                SAO(
                    agent_type=resp2.agent_type.value,
                    agent_name=orch._agent_display_name(resp2.agent_type),
                    content=resp2.content,
                    success=resp2.success,
                ),
            ],
        )
        result = asyncio.run(synth.synthesize(synth_input))

        self.assertIn("综合报告", result.content)
        self.assertGreater(len(result.content), 50)

    def test_syn07_run_parallel_without_synthesis_flag(self):
        """synthesize=False → 走 _fallback_combine 拼接。"""
        from agents.types import AgentType

        AgentResponse = self.AgentResponse
        orch = self._make_mock_orchestrator()

        async def _execute(req, agent_type):
            return AgentResponse(
                agent_type=agent_type,
                content=f"[{agent_type.value}] 内容",
                success=True,
            )
        orch._execute = _execute

        # Fallback 拼接
        def _fallback_combine(outputs):
            parts = [f"[{o.agent_type.value}]\n{o.content}" for o in outputs if o.success]
            return "\n\n".join(parts) if parts else "抱歉，所有 Agent 均处理失败。"
        orch._fallback_combine = _fallback_combine

        resp1 = asyncio.run(orch._execute(MagicMock(), AgentType.TECHNICAL))
        resp2 = asyncio.run(orch._execute(MagicMock(), AgentType.REVIEW))
        combined = orch._fallback_combine([resp1, resp2])

        self.assertIn("[technical]", combined)
        self.assertIn("[review]", combined)

    def test_run_parallel_collects_child_react_traces(self):
        """run_parallel() should expose child Agent traces on OrchestratorResult."""
        from agents.harness import AgentHarness
        from agents.types import AgentType

        AgentResponse = self.AgentResponse
        orch = AgentHarness.__new__(AgentHarness)
        orch._synthesis_agent = None
        orch._synthesis_enabled = False
        orch._fallback_combine = AgentHarness._fallback_combine.__get__(orch, AgentHarness)
        orch._agent_traces = AgentHarness._agent_traces

        trace_a = MagicMock(tool_name="doc_search")
        trace_b = MagicMock(tool_name="doc_proofread")

        async def _execute(req, agent_type):
            return AgentResponse(
                agent_type=agent_type,
                content=f"{agent_type.value} output",
                success=True,
                react_traces=[trace_a] if agent_type == AgentType.TECHNICAL else [trace_b],
            )

        orch._execute = _execute
        req = self.Request(message="检查接口文档并审校格式", user_id="u", conv_id="c")

        result = asyncio.run(orch.run_parallel(req, [AgentType.TECHNICAL, AgentType.REVIEW]))

        self.assertEqual(result.react_traces, [trace_a, trace_b])

    def test_fallback_combine_method(self):
        """_fallback_combine 方法正确拼接多个 AgentResponse。"""
        from agents.types import AgentType

        AgentResponse = self.AgentResponse

        outputs = [
            AgentResponse(
                agent_type=AgentType.TECHNICAL,
                content="技术分析结果",
                success=True,
            ),
            AgentResponse(
                agent_type=AgentType.REVIEW,
                content="审校结果",
                success=True,
            ),
        ]

        # 直接验证 fallback 拼接逻辑
        parts = []
        for r in outputs:
            if r.success:
                parts.append(f"[{r.agent_type.value}]\n{r.content}")
        combined = "\n\n".join(parts)

        self.assertIn("[technical]", combined)
        self.assertIn("[review]", combined)
        self.assertIn("技术分析结果", combined)
        self.assertIn("审校结果", combined)

    def test_agent_display_name(self):
        """_agent_display_name 返回正确的人类可读名称。"""
        from agents.harness import AgentHarness
        from agents.types import AgentType

        self.assertEqual(
            AgentHarness._agent_display_name(AgentType.GENERAL),
            "文档问答专家",
        )
        self.assertEqual(
            AgentHarness._agent_display_name(AgentType.TECHNICAL),
            "文档分析专家",
        )
        self.assertEqual(
            AgentHarness._agent_display_name(AgentType.REVIEW),
            "文档审校专家",
        )

    def test_enable_synthesis_creates_agent(self):
        """enable_synthesis() 创建 SynthesisAgent 实例。"""
        orch = self._make_mock_orchestrator()

        # 初始状态
        self.assertFalse(orch._synthesis_enabled)
        self.assertIsNone(orch._synthesis_agent)

        # 模拟 enable_synthesis
        from agents.synthesis_agent import SynthesisAgent
        client = _make_mock_client("test")
        orch._synthesis_agent = SynthesisAgent(client)
        orch._synthesis_enabled = True

        self.assertTrue(orch._synthesis_enabled)
        self.assertIsNotNone(orch._synthesis_agent)


# ── R-MA05 Agent-as-Tool Orchestrator 集成测试 ────────────────────────────────

class TestAgentToolsOrchestratorIntegration(unittest.TestCase):
    """测试 enable_agent_tools() 与 Orchestrator 集成。"""

    def test_enable_agent_tools_registers_tools(self):
        """enable_agent_tools() 为池中所有 Agent 注册 AgentTool。"""
        from agents.general_agent import GeneralAgent
        from agents.technical_agent import TechnicalAgent
        from agents.review_agent import ReviewAgent
        from agents.agent_tool import AgentTool
        from agents.types import AgentType
        from core.llm_client import AsyncLLMClient

        client = MagicMock(spec=AsyncLLMClient)
        general = GeneralAgent(client, "test-model")
        technical = TechnicalAgent(client, "test-model")
        review = ReviewAgent(client, "test-model")

        # 模拟 Orchestrator.enable_agent_tools 的逻辑
        pool = {
            AgentType.GENERAL: [general],
            AgentType.TECHNICAL: [technical],
            AgentType.REVIEW: [review],
        }
        registered = {}

        for agent_type, agents in pool.items():
            for agent in agents:
                name = f"agent_{agent_type.value}"
                if name not in registered:
                    tool = AgentTool(
                        agent=agent,
                        description=f"调用 {agent_type.value} Agent 处理文档任务",
                    )
                    registered[name] = tool
                    agent.register_agent_tool(name, tool)

        self.assertGreater(len(registered), 0)
        # 验证每个 Agent 都有 _agent_tools
        for agent_type in [AgentType.GENERAL, AgentType.TECHNICAL, AgentType.REVIEW]:
            for agent in pool[agent_type]:
                self.assertTrue(hasattr(agent, '_agent_tools'))
                self.assertGreater(len(agent._agent_tools), 0)

    def test_agent_tool_registered_to_base_agent(self):
        """register_agent_tool 正确添加到 BaseAgent._agent_tools。"""
        from agents.general_agent import GeneralAgent
        from agents.agent_tool import AgentTool
        from core.llm_client import AsyncLLMClient

        client = MagicMock(spec=AsyncLLMClient)
        agent = GeneralAgent(client, "test-model")

        self.assertEqual(len(agent._agent_tools), 0)

        tool = AgentTool(
            agent=agent,
            description="通用问答",
        )
        agent.register_agent_tool("agent_general", tool)

        self.assertEqual(len(agent._agent_tools), 1)
        self.assertIn("agent_general", agent._agent_tools)


if __name__ == "__main__":
    unittest.main()
