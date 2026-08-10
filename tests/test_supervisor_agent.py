"""
test_supervisor_agent.py — SupervisorAgent / DAGExecutor / TaskPlan 单元测试

覆盖 PLAN §7.1 的 S01-S08 和 O01-O03。

运行方式:
    python -m pytest tests/test_supervisor_agent.py -v
    python -m unittest tests.test_supervisor_agent -v
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from core.llm_client import AsyncLLMClient, LLMResponse, LLMTextBlock
from agents.types import AgentType
from agents.base import AgentResponse, Request


# ── 辅助 ──────────────────────────────────────────────────────────────────────

def _mock_llm_response(text: str) -> LLMResponse:
    return LLMResponse(content=[LLMTextBlock(text=text)], raw={})


def _make_mock_client(response_text: str) -> AsyncLLMClient:
    client = MagicMock(spec=AsyncLLMClient)
    client.messages = MagicMock()
    client.messages.create = AsyncMock(return_value=_mock_llm_response(response_text))
    return client


def _make_mock_orchestrator() -> MagicMock:
    """创建一个 mock AgentHarness，_execute 返回成功的 AgentResponse。"""
    orch = MagicMock()

    async def _execute(req, agent_type):
        return AgentResponse(
            agent_type=agent_type,
            content=f"[{agent_type.value}] 处理完成: {req.message[:50]}",
            success=True,
            confidence=0.9,
        )

    orch._execute = _execute
    return orch


def _make_mock_orchestrator_with_failures(fail_task_ids: set) -> MagicMock:
    """创建 mock orchestrator，指定 task_id 的请求会失败。"""
    orch = MagicMock()
    _counter = {"count": 0}

    async def _execute(req, agent_type):
        _counter["count"] += 1
        tid = _counter["count"]
        if tid in fail_task_ids:
            return AgentResponse(
                agent_type=agent_type,
                content="处理失败",
                success=False,
                error="模拟失败",
            )
        return AgentResponse(
            agent_type=agent_type,
            content=f"[{agent_type.value}] 处理完成",
            success=True,
        )

    orch._execute = _execute
    return orch


# ── TaskPlan 数据类测试 ───────────────────────────────────────────────────────

class TestTaskPlan(unittest.TestCase):
    """测试 TaskPlan 的构建和降级。"""

    def test_from_dict_single_task(self):
        from agents.supervisor_agent import TaskPlan, SubTask
        data = {
            "needs_decomposition": False,
            "tasks": [
                {"id": 1, "agent": "general", "instruction": "总结文档", "mode": "react", "depends_on": []}
            ],
            "strategy": "sequential",
        }
        plan = TaskPlan.from_dict(data)
        self.assertEqual(len(plan.tasks), 1)
        self.assertEqual(plan.tasks[0].agent, "general")
        self.assertEqual(plan.strategy, "sequential")
        self.assertFalse(plan.needs_decomposition)

    def test_from_dict_multi_task_with_deps(self):
        from agents.supervisor_agent import TaskPlan
        data = {
            "needs_decomposition": True,
            "tasks": [
                {"id": 1, "agent": "technical", "instruction": "分析A", "mode": "react", "depends_on": [], "on_failure": "skip"},
                {"id": 2, "agent": "technical", "instruction": "分析B", "mode": "react", "depends_on": [], "on_failure": "skip"},
                {"id": 3, "agent": "review", "instruction": "对比并评估", "mode": "direct", "depends_on": [1, 2], "on_failure": "abort"},
            ],
            "strategy": "hybrid",
        }
        plan = TaskPlan.from_dict(data)
        self.assertEqual(len(plan.tasks), 3)
        self.assertEqual(plan.tasks[2].depends_on, [1, 2])
        self.assertEqual(plan.tasks[2].on_failure, "abort")
        self.assertEqual(plan.tasks[2].mode, "direct")

    def test_from_dict_missing_fields_defaults(self):
        from agents.supervisor_agent import TaskPlan
        data = {
            "tasks": [
                {"id": 1, "agent": "general"}
            ],
        }
        plan = TaskPlan.from_dict(data)
        self.assertEqual(plan.tasks[0].instruction, "")
        self.assertEqual(plan.tasks[0].mode, "react")
        self.assertEqual(plan.tasks[0].depends_on, [])
        self.assertEqual(plan.tasks[0].on_failure, "skip")

    def test_fallback_single_agent(self):
        from agents.supervisor_agent import TaskPlan
        plan = TaskPlan.fallback_single_agent("分析文档")
        self.assertEqual(len(plan.tasks), 1)
        self.assertEqual(plan.tasks[0].agent, "general")
        self.assertEqual(plan.tasks[0].instruction, "分析文档")
        self.assertFalse(plan.needs_decomposition)


# ── SupervisorAgent 测试 ──────────────────────────────────────────────────────

class TestSupervisorAgent(unittest.TestCase):
    """测试 SupervisorAgent.decompose() 逻辑。"""

    def setUp(self):
        from agents.supervisor_agent import SupervisorAgent
        self.SupervisorAgent = SupervisorAgent

    # ── S05: JSON 解析失败降级 ────────────────────────────────────────────

    def test_s05_json_parse_failure_fallback(self):
        """S05: LLM 返回非 JSON → 降级到单 Agent 模式。"""
        client = _make_mock_client("我不是合法的 JSON 输出")
        supervisor = self.SupervisorAgent(client)

        plan = asyncio.run(supervisor.decompose("分析文档架构并检查格式错误"))

        self.assertFalse(plan.needs_decomposition)
        self.assertEqual(len(plan.tasks), 1)
        self.assertEqual(plan.tasks[0].agent, "general")

    def test_successful_decompose_single(self):
        """单个任务不分解。"""
        data = json.dumps({
            "needs_decomposition": False,
            "tasks": [{"id": 1, "agent": "general", "instruction": "总结文档", "mode": "react", "depends_on": []}],
            "strategy": "sequential",
        })
        client = _make_mock_client(data)
        supervisor = self.SupervisorAgent(client)

        plan = asyncio.run(supervisor.decompose("总结这份文档"))

        self.assertFalse(plan.needs_decomposition)
        self.assertEqual(len(plan.tasks), 1)

    def test_supervisor_uses_registry_system_prompt_and_trace(self):
        """Supervisor 使用 PromptRegistry 注入的任务分解 prompt，并暴露版本 trace。"""
        from agents.prompt_registry import PromptRegistry

        data = json.dumps({
            "needs_decomposition": False,
            "tasks": [{"id": 1, "agent": "general", "instruction": "总结文档", "mode": "react", "depends_on": []}],
            "strategy": "sequential",
        })
        client = _make_mock_client(data)
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "supervisor.yaml").write_text(
                """versions:
  - version: "v9.0"
    date: "2026-06-25"
    changelog: "unit test supervisor prompt"
    template: "UNIT_SUPERVISOR_SYSTEM_PROMPT"
""",
                encoding="utf-8",
            )
            registry = PromptRegistry(prompts_dir=tmp, strict=True)
            supervisor = self.SupervisorAgent(client, prompt_registry=registry)

            plan = asyncio.run(supervisor.decompose("总结这份文档"))

        self.assertFalse(plan.needs_decomposition)
        call_kwargs = client.messages.create.call_args.kwargs
        self.assertEqual(call_kwargs["system"], "UNIT_SUPERVISOR_SYSTEM_PROMPT")
        self.assertEqual(supervisor.prompt_trace()["version"], "v9.0")

    def test_successful_decompose_parallel(self):
        """并行分解：两个无依赖任务。"""
        data = json.dumps({
            "needs_decomposition": True,
            "tasks": [
                {"id": 1, "agent": "technical", "instruction": "分析架构", "mode": "react", "depends_on": []},
                {"id": 2, "agent": "review", "instruction": "检查格式", "mode": "react", "depends_on": []},
            ],
            "strategy": "parallel",
        })
        client = _make_mock_client(data)
        supervisor = self.SupervisorAgent(client)

        plan = asyncio.run(supervisor.decompose("分析架构并检查格式"))

        self.assertTrue(plan.needs_decomposition)
        self.assertEqual(len(plan.tasks), 2)
        self.assertEqual(plan.strategy, "parallel")

    def test_successful_decompose_hybrid(self):
        """混合分解：[A, B] → C。"""
        data = json.dumps({
            "needs_decomposition": True,
            "tasks": [
                {"id": 1, "agent": "technical", "instruction": "分析A", "mode": "react", "depends_on": []},
                {"id": 2, "agent": "technical", "instruction": "分析B", "mode": "react", "depends_on": []},
                {"id": 3, "agent": "review", "instruction": "对比评估", "mode": "direct", "depends_on": [1, 2], "on_failure": "abort"},
            ],
            "strategy": "hybrid",
        })
        client = _make_mock_client(data)
        supervisor = self.SupervisorAgent(client)

        plan = asyncio.run(supervisor.decompose("对比文档A和B的接口差异并评估风险"))

        self.assertEqual(len(plan.tasks), 3)
        self.assertEqual(plan.strategy, "hybrid")
        self.assertEqual(plan.tasks[2].depends_on, [1, 2])

    def test_llm_call_failure_fallback(self):
        """LLM 调用异常 → 降级到单 Agent。"""
        client = MagicMock(spec=AsyncLLMClient)
        client.messages = MagicMock()
        client.messages.create = AsyncMock(side_effect=RuntimeError("API 不可用"))
        supervisor = self.SupervisorAgent(client)

        plan = asyncio.run(supervisor.decompose("测试"))

        self.assertFalse(plan.needs_decomposition)
        self.assertEqual(len(plan.tasks), 1)

    def test_raw_response_preserved(self):
        """LLM 原始输出保留在 TaskPlan.raw_response 中。"""
        data = json.dumps({"needs_decomposition": False, "tasks": [{"id": 1, "agent": "general", "instruction": "测试"}]})
        client = _make_mock_client(data)
        supervisor = self.SupervisorAgent(client)

        plan = asyncio.run(supervisor.decompose("测试"))

        self.assertEqual(plan.raw_response, data)


# ── DAG 拓扑排序测试 ──────────────────────────────────────────────────────────

class TestDAGTopology(unittest.TestCase):
    """测试 _has_cycle / _topological_sort / _topological_layers。"""

    @classmethod
    def setUpClass(cls):
        from agents.supervisor_agent import DAGExecutor, SubTask
        cls.DAGExecutor = DAGExecutor
        cls.SubTask = SubTask

    # ── S04: 环检测 ───────────────────────────────────────────────────────

    def test_s04_cycle_detection_simple(self):
        """S04: 简单环路检测 A→B→A。"""
        tasks = [
            self.SubTask(id=1, agent="general", instruction="A", depends_on=[2]),
            self.SubTask(id=2, agent="general", instruction="B", depends_on=[1]),
        ]
        self.assertTrue(self.DAGExecutor._has_cycle(tasks))

    def test_s04_cycle_detection_triangle(self):
        """S04: 三角形环路检测 A→B→C→A。"""
        tasks = [
            self.SubTask(id=1, agent="general", instruction="A", depends_on=[2]),
            self.SubTask(id=2, agent="general", instruction="B", depends_on=[3]),
            self.SubTask(id=3, agent="general", instruction="C", depends_on=[1]),
        ]
        self.assertTrue(self.DAGExecutor._has_cycle(tasks))

    def test_no_cycle_dag(self):
        """无环 DAG 正常。"""
        tasks = [
            self.SubTask(id=1, agent="general", instruction="A", depends_on=[]),
            self.SubTask(id=2, agent="general", instruction="B", depends_on=[1]),
            self.SubTask(id=3, agent="general", instruction="C", depends_on=[1]),
        ]
        self.assertFalse(self.DAGExecutor._has_cycle(tasks))

    def test_no_cycle_independent(self):
        """全独立任务无环。"""
        tasks = [
            self.SubTask(id=1, agent="general", instruction="A"),
            self.SubTask(id=2, agent="general", instruction="B"),
            self.SubTask(id=3, agent="general", instruction="C"),
        ]
        self.assertFalse(self.DAGExecutor._has_cycle(tasks))

    def test_self_loop_detection(self):
        """自环检测 A→A。"""
        tasks = [
            self.SubTask(id=1, agent="general", instruction="A", depends_on=[1]),
        ]
        self.assertTrue(self.DAGExecutor._has_cycle(tasks))

    # ── 拓扑排序 ──────────────────────────────────────────────────────────

    def test_topological_sort_linear(self):
        """线性 DAG A→B→C。"""
        tasks = [
            self.SubTask(id=1, agent="general", instruction="A", depends_on=[]),
            self.SubTask(id=2, agent="general", instruction="B", depends_on=[1]),
            self.SubTask(id=3, agent="general", instruction="C", depends_on=[2]),
        ]
        result = self.DAGExecutor._topological_sort(tasks)
        self.assertEqual(len(result), 3)
        # B 必须在 A 之后
        self.assertGreater(result.index(2), result.index(1))
        # C 必须在 B 之后
        self.assertGreater(result.index(3), result.index(2))

    def test_topological_sort_diamond(self):
        """钻石 DAG [A→B, A→C, B→D, C→D]。"""
        tasks = [
            self.SubTask(id=1, agent="general", instruction="A", depends_on=[]),
            self.SubTask(id=2, agent="general", instruction="B", depends_on=[1]),
            self.SubTask(id=3, agent="general", instruction="C", depends_on=[1]),
            self.SubTask(id=4, agent="general", instruction="D", depends_on=[2, 3]),
        ]
        result = self.DAGExecutor._topological_sort(tasks)
        self.assertEqual(len(result), 4)
        self.assertGreater(result.index(2), result.index(1))
        self.assertGreater(result.index(3), result.index(1))
        self.assertGreater(result.index(4), result.index(2))
        self.assertGreater(result.index(4), result.index(3))

    # ── 拓扑分层 ──────────────────────────────────────────────────────────

    def test_topological_layers_linear(self):
        """线性分层: [A], [B], [C]。"""
        tasks = [
            self.SubTask(id=1, agent="general", instruction="A"),
            self.SubTask(id=2, agent="general", instruction="B", depends_on=[1]),
            self.SubTask(id=3, agent="general", instruction="C", depends_on=[2]),
        ]
        sorted_ids = self.DAGExecutor._topological_sort(tasks)
        layers = self.DAGExecutor._topological_layers(tasks, sorted_ids)
        self.assertEqual(len(layers), 3)
        self.assertEqual(layers[0], [1])
        self.assertEqual(layers[1], [2])
        self.assertEqual(layers[2], [3])

    def test_topological_layers_parallel(self):
        """并行分层: [A, B], [C]。"""
        tasks = [
            self.SubTask(id=1, agent="general", instruction="A", depends_on=[]),
            self.SubTask(id=2, agent="general", instruction="B", depends_on=[]),
            self.SubTask(id=3, agent="general", instruction="C", depends_on=[1, 2]),
        ]
        sorted_ids = self.DAGExecutor._topological_sort(tasks)
        layers = self.DAGExecutor._topological_layers(tasks, sorted_ids)
        self.assertEqual(len(layers), 2)
        self.assertCountEqual(layers[0], [1, 2])
        self.assertEqual(layers[1], [3])


# ── DAGExecutor 执行测试 ──────────────────────────────────────────────────────

class TestDAGExecutorExecution(unittest.TestCase):
    """测试 DAGExecutor.execute() 各种场景。"""

    @classmethod
    def setUpClass(cls):
        from agents.supervisor_agent import DAGExecutor, TaskPlan, SubTask
        cls.DAGExecutor = DAGExecutor
        cls.TaskPlan = TaskPlan
        cls.SubTask = SubTask

    # ── S01: 纯并行 ───────────────────────────────────────────────────────

    def test_s01_pure_parallel_execution(self):
        """S01: 两个无依赖任务并行执行。"""
        plan = self.TaskPlan(
            tasks=[
                self.SubTask(id=1, agent="technical", instruction="分析A", depends_on=[]),
                self.SubTask(id=2, agent="review", instruction="审校B", depends_on=[]),
            ],
            strategy="parallel",
        )
        orch = _make_mock_orchestrator()
        executor = self.DAGExecutor()

        result = asyncio.run(executor.execute(plan, orch))

        self.assertTrue(result.success)
        self.assertEqual(result.total_tasks, 2)
        self.assertEqual(result.completed, 2)
        self.assertEqual(result.failed, 0)
        self.assertEqual(result.cancelled, 0)

    # ── S02: 纯串行 ───────────────────────────────────────────────────────

    def test_s02_pure_sequential_execution(self):
        """S02: 链式依赖 A→B→C 顺序执行。"""
        plan = self.TaskPlan(
            tasks=[
                self.SubTask(id=1, agent="technical", instruction="A", depends_on=[]),
                self.SubTask(id=2, agent="review", instruction="B", depends_on=[1]),
                self.SubTask(id=3, agent="general", instruction="C", depends_on=[2]),
            ],
            strategy="sequential",
        )
        orch = _make_mock_orchestrator()
        executor = self.DAGExecutor()

        result = asyncio.run(executor.execute(plan, orch))

        self.assertTrue(result.success)
        self.assertEqual(result.completed, 3)
        # 验证顺序：1 先执行，然后 2，然后 3
        task_ids = [r.task_id for r in result.results]
        self.assertLess(task_ids.index(1), task_ids.index(2))
        self.assertLess(task_ids.index(2), task_ids.index(3))

    # ── S03: 混合 [A, B] → C ─────────────────────────────────────────────

    def test_s03_hybrid_execution(self):
        """S03: A 和 B 并行，C 等待 A、B 都完成后执行。"""
        plan = self.TaskPlan(
            tasks=[
                self.SubTask(id=1, agent="technical", instruction="分析A", depends_on=[]),
                self.SubTask(id=2, agent="technical", instruction="分析B", depends_on=[]),
                self.SubTask(id=3, agent="review", instruction="对比评估", depends_on=[1, 2]),
            ],
            strategy="hybrid",
        )
        orch = _make_mock_orchestrator()
        executor = self.DAGExecutor()

        result = asyncio.run(executor.execute(plan, orch))

        self.assertTrue(result.success)
        self.assertEqual(result.completed, 3)
        task_ids = [r.task_id for r in result.results]
        # C 必须在 A 和 B 之后
        self.assertLess(task_ids.index(1), task_ids.index(3))
        self.assertLess(task_ids.index(2), task_ids.index(3))

    # ── S04: 环检测拒绝 ──────────────────────────────────────────────────

    def test_s04_cycle_rejected(self):
        """S04: 包含环路的 TaskPlan 被拒绝执行。"""
        plan = self.TaskPlan(
            tasks=[
                self.SubTask(id=1, agent="general", instruction="A", depends_on=[2]),
                self.SubTask(id=2, agent="general", instruction="B", depends_on=[1]),
            ],
            strategy="sequential",
        )
        orch = _make_mock_orchestrator()
        executor = self.DAGExecutor()

        result = asyncio.run(executor.execute(plan, orch))

        self.assertFalse(result.success)
        self.assertEqual(result.completed, 0)

    # ── S06: 上游失败 + skip ──────────────────────────────────────────────

    def test_s06_upstream_failure_skip_downstream(self):
        """S06: A 失败（on_failure=skip），B 依赖 A → B 被跳过。"""
        plan = self.TaskPlan(
            tasks=[
                self.SubTask(id=1, agent="technical", instruction="可能失败的任务", depends_on=[], on_failure="skip"),
                self.SubTask(id=2, agent="review", instruction="依赖A的任务", depends_on=[1]),
            ],
            strategy="sequential",
        )
        orch = _make_mock_orchestrator_with_failures({1})
        executor = self.DAGExecutor()

        result = asyncio.run(executor.execute(plan, orch))

        self.assertEqual(result.total_tasks, 2)
        self.assertEqual(result.failed, 1)
        # B 应该被跳过
        b_result = next(r for r in result.results if r.task_id == 2)
        self.assertFalse(b_result.success)

    # ── S07: 上游失败 + abort ─────────────────────────────────────────────

    def test_s07_upstream_failure_abort(self):
        """S07: A 失败（on_failure=abort），终止整个计划。"""
        plan = self.TaskPlan(
            tasks=[
                self.SubTask(id=1, agent="technical", instruction="关键任务", depends_on=[], on_failure="abort"),
                self.SubTask(id=2, agent="review", instruction="后续任务", depends_on=[1]),
                self.SubTask(id=3, agent="general", instruction="最终汇总", depends_on=[2]),
            ],
            strategy="sequential",
        )
        orch = _make_mock_orchestrator_with_failures({1})
        executor = self.DAGExecutor()

        result = asyncio.run(executor.execute(plan, orch))

        self.assertFalse(result.success)
        self.assertGreater(result.cancelled, 0)

    # ── S08: 中途取消 ─────────────────────────────────────────────────────

    def test_s08_cancel_mid_execution(self):
        """S08: cancel_event 中途取消，剩余任务标记 cancelled。"""
        plan = self.TaskPlan(
            tasks=[
                self.SubTask(id=1, agent="technical", instruction="任务1", depends_on=[]),
                self.SubTask(id=2, agent="review", instruction="任务2", depends_on=[1]),
                self.SubTask(id=3, agent="general", instruction="任务3", depends_on=[2]),
            ],
            strategy="sequential",
        )

        async def _run():
            cancel_event = asyncio.Event()
            orch = _make_mock_orchestrator()

            _original_execute = orch._execute
            _call_count = [0]

            async def _execute_with_cancel(req, agent_type):
                _call_count[0] += 1
                result = await _original_execute(req, agent_type)
                if _call_count[0] == 1:
                    cancel_event.set()
                return result

            orch._execute = _execute_with_cancel
            executor = self.DAGExecutor()
            return await executor.execute(plan, orch, cancel_event=cancel_event)

        result = asyncio.run(_run())
        self.assertEqual(result.completed, 1)

    # ── 空任务计划 ────────────────────────────────────────────────────────

    def test_empty_task_plan(self):
        """空任务计划返回空结果。"""
        plan = self.TaskPlan(tasks=[], strategy="sequential")
        orch = _make_mock_orchestrator()
        executor = self.DAGExecutor()

        result = asyncio.run(executor.execute(plan, orch))

        self.assertTrue(result.success)
        self.assertEqual(result.total_tasks, 0)


# ── 集成测试 ──────────────────────────────────────────────────────────────────

class TestOrchestratorIntegration(unittest.TestCase):
    """测试 Orchestrator + Critic + Supervisor 全链路（O01-O03）。"""

    @classmethod
    def setUpClass(cls):
        from agents.harness import AgentHarness  # noqa: F811 - test fixture
        cls.AgentHarness = AgentHarness  # type: ignore

    def _make_orchestrator(self) -> MagicMock:
        """创建一个 mock orchestrator 用于集成测试。"""
        from agents.harness import AgentHarness
        # 不真正初始化 AgentHarness（需要 API key），
        # 而是 mock 其关键方法
        orch = MagicMock(spec=AgentHarness)
        return orch

    # ── O01: 单 Agent + Critic 通过 ───────────────────────────────────────

    def test_o01_single_agent_critic_pass(self):
        """O01: 单 Agent 请求 → Critic 审查通过。"""
        from agents.critic_agent import CriticAgent
        from agents.base import AgentType, AgentResponse

        orch = self._make_orchestrator()

        # Mock Agent 执行返回成功
        async def _execute(req, agent_type):
            return AgentResponse(
                agent_type=AgentType.GENERAL,
                content="这是基于文档上下文的准确回答。",
                success=True,
            )
        orch._execute = _execute

        # 执行 Agent
        agent_response = asyncio.run(orch._execute(
            MagicMock(), AgentType.GENERAL
        ))

        # Mock Critic 审查通过
        critic_client = _make_mock_client(json.dumps({
            "passed": True, "issues": [], "confidence": 0.95,
        }))
        from agents.critic_agent import CriticAgent
        critic = CriticAgent(critic_client)

        result = asyncio.run(critic.review(
            question="文档中有哪些关键发现？",
            answer=agent_response.content,
            evidence_chunks=["关键发现1: ...", "关键发现2: ..."],
        ))

        self.assertTrue(result.passed)
        self.assertTrue(agent_response.success)

    # ── O02: 复杂请求 → Supervisor → DAG → Critic ────────────────────────

    def test_o02_complex_supervisor_dag_critic(self):
        """O02: 复杂请求 → Supervisor 分解 → DAG 执行 → Critic 审查。"""
        from agents.supervisor_agent import SupervisorAgent, DAGExecutor, TaskPlan, SubTask
        from agents.critic_agent import CriticAgent

        # Step 1: Supervisor 分解
        decompose_data = json.dumps({
            "needs_decomposition": True,
            "tasks": [
                {"id": 1, "agent": "technical", "instruction": "分析文档A接口定义", "depends_on": []},
                {"id": 2, "agent": "technical", "instruction": "分析文档B接口定义", "depends_on": []},
                {"id": 3, "agent": "review", "instruction": "对比差异并评估风险", "depends_on": [1, 2]},
            ],
            "strategy": "hybrid",
        })
        sup_client = _make_mock_client(decompose_data)
        supervisor = SupervisorAgent(sup_client)

        plan = asyncio.run(supervisor.decompose(
            "对比文档A和B的接口差异，并评估风险"
        ))

        self.assertEqual(len(plan.tasks), 3)
        self.assertEqual(plan.strategy, "hybrid")

        # Step 2: DAG 执行
        orch = _make_mock_orchestrator()
        executor = DAGExecutor()

        dag_result = asyncio.run(executor.execute(plan, orch))

        self.assertTrue(dag_result.success)
        self.assertEqual(dag_result.completed, 3)

        # Step 3: Critic 审查合并结果
        combined_answer = "\n".join(
            r.response.content for r in dag_result.results if r.success
        )
        critic_client = _make_mock_client(json.dumps({
            "passed": True, "issues": [], "confidence": 0.9,
        }))
        critic = CriticAgent(critic_client)

        critic_result = asyncio.run(critic.review(
            question="对比文档A和B的接口差异，并评估风险",
            answer=combined_answer,
            evidence_chunks=["文档A证据", "文档B证据"],
        ))

        self.assertTrue(critic_result.passed)

    # ── O03: 回归 - 现有行为不退化 ────────────────────────────────────────

    def test_o03_regression_existing_behavior(self):
        """O03: 现有 AgentResponse 和 OrchestratorResult 结构不变。"""
        from agents.base import AgentResponse, AgentType, OrchestratorResult
        from core.intent_recognizer import IntentCategory

        # AgentResponse 字段完整性
        resp = AgentResponse(
            agent_type=AgentType.TECHNICAL,
            content="分析结果",
            success=True,
            confidence=0.9,
            latency_ms=150.0,
        )
        self.assertEqual(resp.agent_type, AgentType.TECHNICAL)
        self.assertTrue(resp.success)
        self.assertFalse(resp.escalate)

        # OrchestratorResult 字段完整性
        result = OrchestratorResult(
            request_id="test-123",
            response="合并结果",
            agent_type=AgentType.GENERAL,
            intent=IntentCategory.TECHNICAL,
            escalated=False,
            latency_ms=200.0,
            agent_outputs=[resp],
        )
        self.assertEqual(result.request_id, "test-123")
        self.assertEqual(len(result.agent_outputs), 1)
        self.assertFalse(result.escalated)


if __name__ == "__main__":
    unittest.main()
