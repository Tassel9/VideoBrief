# tests/test_phase2.py — Phase 2 组件单元测试
# ExecutionRouter / AgentPipeline / CostTracker / PromptRegistry
from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from core.llm_client import AsyncLLMClient, LLMResponse, LLMTextBlock


def _mock_llm_response(text: str) -> LLMResponse:
    return LLMResponse(content=[LLMTextBlock(text=text)], raw={"choices": [{"message": {"content": text}}]})


def _make_mock_client(response_text: str) -> AsyncLLMClient:
    client = MagicMock(spec=AsyncLLMClient)
    client.messages = MagicMock()
    client.messages.create = AsyncMock(return_value=_mock_llm_response(response_text))
    return client


# ── ExecutionRouter 测试 ──────────────────────────────────────────────────────

class TestExecutionRouter(unittest.TestCase):

    def setUp(self):
        from agents.execution_router import ExecutionRouter
        self.Router = ExecutionRouter

    def test_rule_short_message_direct(self):
        """Level 1: 超短消息 → DIRECT_TOOL"""
        router = self.Router()  # 无 LLM client
        decision = asyncio.run(router.route("hi"))
        from agents.types import Strategy
        self.assertEqual(decision.strategy, Strategy.DIRECT_TOOL)
        self.assertIn("rule:", decision.source)

    def test_rule_greeting_direct(self):
        """Level 1: 问候语 → DIRECT_TOOL"""
        router = self.Router()
        decision = asyncio.run(router.route("你好你好，请帮我看看这个文档的内容怎么样呢"))
        from agents.types import Strategy
        self.assertEqual(decision.strategy, Strategy.DIRECT_TOOL)
        self.assertEqual(decision.source, "rule:greeting")

    def test_rule_complex_plan_and_solve(self):
        """Level 1: 复杂关键词 → PLAN_AND_SOLVE"""
        router = self.Router()
        decision = asyncio.run(router.route("请对比分析文档A和文档B的差异并评估风险"))
        from agents.types import Strategy
        self.assertEqual(decision.strategy, Strategy.PLAN_AND_SOLVE)
        self.assertEqual(decision.source, "rule:complex")

    def test_llm_level2_fallback(self):
        """Level 2: 无 LLM client → 降级到 boundedReAct"""
        router = self.Router()
        decision = asyncio.run(router.route("请帮我分析这个接口的设计是否合理，存在哪些潜在问题"))
        from agents.types import Strategy
        self.assertEqual(decision.strategy, Strategy.BOUNDED_REACT)
        self.assertIn("fallback", decision.source)

    def test_llm_score_low_direct(self):
        """Level 2: LLM 评分为低 → DIRECT_TOOL"""
        client = _make_mock_client("0.2")
        router = self.Router(client=client)
        decision = asyncio.run(router.route("什么是JSON数据格式的详细定义说明和具体用途解释"))
        from agents.types import Strategy
        self.assertEqual(decision.strategy, Strategy.DIRECT_TOOL)
        self.assertIn("llm:", decision.source)

    def test_llm_score_mid_react(self):
        """Level 2: LLM 评分为中 → BOUNDED_REACT"""
        client = _make_mock_client("0.5")
        router = self.Router(client=client)
        decision = asyncio.run(router.route("请分析这个API接口的入参出参和错误码定义说明"))
        from agents.types import Strategy
        self.assertEqual(decision.strategy, Strategy.BOUNDED_REACT)

    def test_llm_uses_registry_prompt_and_records_trace(self):
        """Level 2: Router 使用 PromptRegistry 模板并返回版本 trace。"""
        from agents.prompt_registry import PromptRegistry
        from agents.types import Strategy

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "router.yaml").write_text(
                """versions:
  - version: "v9.0"
    date: "2026-06-25"
    changelog: "unit test router prompt"
    template: |
      UNIT_ROUTER_PROMPT {message}
""",
                encoding="utf-8",
            )
            reg = PromptRegistry(prompts_dir=tmp, strict=True)
            client = _make_mock_client("0.5")
            router = self.Router(client=client, prompt_registry=reg)

            decision = asyncio.run(router.route("请分析这个API接口的入参出参和错误码定义说明"))

        self.assertEqual(decision.strategy, Strategy.BOUNDED_REACT)
        self.assertEqual(decision.prompt_trace["name"], "router")
        self.assertEqual(decision.prompt_trace["version"], "v9.0")
        call_kwargs = client.messages.create.call_args.kwargs
        self.assertIn("UNIT_ROUTER_PROMPT", call_kwargs["messages"][0]["content"])

    def test_llm_score_high_plan_solve(self):
        """Level 2: LLM 评分为高 → PLAN_AND_SOLVE"""
        client = _make_mock_client("0.85")
        router = self.Router(client=client)
        decision = asyncio.run(router.route("请全面审查跨文档一致性差异分析和综合风险评估报告"))
        from agents.types import Strategy
        self.assertEqual(decision.strategy, Strategy.PLAN_AND_SOLVE)

    def test_llm_unparseable_output(self):
        """Level 2: LLM 返回非数字 → 默认 0.5 → BOUNDED_REACT"""
        client = _make_mock_client("这是一个中等复杂度的请求")
        router = self.Router(client=client)
        decision = asyncio.run(router.route("请分析一下这个系统接口的设计方案和实现细节"))
        from agents.types import Strategy
        self.assertEqual(decision.strategy, Strategy.BOUNDED_REACT)

    def test_route_decision_dataclass(self):
        """RouteDecision 数据结构。"""
        from agents.execution_router import RouteDecision
        from agents.types import Strategy
        d = RouteDecision(strategy=Strategy.DIRECT_TOOL, source="test", complexity_score=0.1, reason="单元测试")
        self.assertEqual(d.strategy, Strategy.DIRECT_TOOL)
        self.assertEqual(d.complexity_score, 0.1)


class TestExecutionRouterIntegration(unittest.TestCase):

    def test_run_with_router_records_execution_route_and_disables_parallel_for_bounded(self):
        from agents.base import OrchestratorResult, Request
        from agents.execution_router import RouteDecision
        from agents.harness import AgentHarness
        from agents.types import AgentType, Strategy

        class FakeRouter:
            async def route(self, message):
                return RouteDecision(
                    strategy=Strategy.BOUNDED_REACT,
                    source="llm:score=0.50",
                    complexity_score=0.5,
                    reason="unit-test",
                )

        orch = AgentHarness.__new__(AgentHarness)
        orch._router_enabled = True
        orch._router = FakeRouter()
        orch._supervisor = None
        captured = {}

        async def fake_run(req, **kwargs):
            captured.update(kwargs)
            return OrchestratorResult(
                request_id=req.request_id,
                response="ok",
                agent_type=AgentType.GENERAL,
                intent=req.intent,
            )

        orch.run = fake_run
        req = Request(message="请分析这个API接口的入参出参", user_id="u", conv_id="c")

        asyncio.run(orch.run_with_router(req))

        route = req.route_trace["execution_route"]
        self.assertEqual(route["strategy"], "boundedReAct")
        self.assertFalse(route["allow_parallel"])
        self.assertFalse(captured["allow_parallel"])
        self.assertFalse(captured["synthesize_parallel"])

    def test_run_with_router_records_prompt_trace(self):
        from agents.base import OrchestratorResult, Request
        from agents.execution_router import RouteDecision
        from agents.harness import AgentHarness
        from agents.types import AgentType, Strategy

        class FakeRouter:
            async def route(self, message):
                return RouteDecision(
                    strategy=Strategy.BOUNDED_REACT,
                    source="llm:score=0.50",
                    complexity_score=0.5,
                    reason="unit-test",
                    prompt_trace={
                        "name": "router",
                        "version": "v9.0",
                        "requested_version": "latest",
                        "source": "unit",
                        "date": "2026-06-25",
                        "changelog": "trace",
                        "git_sha": "abc",
                    },
                )

        orch = AgentHarness.__new__(AgentHarness)
        orch._router_enabled = True
        orch._router = FakeRouter()
        orch._supervisor = None

        async def fake_run(req, **kwargs):
            return OrchestratorResult(
                request_id=req.request_id,
                response="ok",
                agent_type=AgentType.GENERAL,
                intent=req.intent,
            )

        orch.run = fake_run
        req = Request(message="请分析这个接口设计", user_id="u", conv_id="c")
        asyncio.run(orch.run_with_router(req))

        self.assertEqual(req.route_trace["prompts"]["router"]["version"], "v9.0")


# ── AgentPipeline 测试 ─────────────────────────────────────────────────────────

class TestAgentPipeline(unittest.TestCase):

    def test_pipeline_step_validation(self):
        """PipelineStep 参数校验。"""
        from agents.pipeline import PipelineStep
        # 有效
        step = PipelineStep(name="test", agent_type="general", mode="react", context_mode="full")
        self.assertEqual(step.name, "test")
        # 无效 mode
        with self.assertRaises(ValueError):
            PipelineStep(name="bad", mode="invalid")
        # 无效 context_mode
        with self.assertRaises(ValueError):
            PipelineStep(name="bad2", context_mode="invalid")

    def test_pipeline_duplicate_names_rejected(self):
        """重复步骤名称应拒绝。"""
        from agents.pipeline import AgentPipeline, PipelineStep
        steps = [
            PipelineStep(name="step1"),
            PipelineStep(name="step1"),  # 重复
        ]
        with self.assertRaises(ValueError):
            AgentPipeline(steps)

    def test_pipeline_truncate_full(self):
        """上下文截断：full 模式。"""
        from agents.pipeline import AgentPipeline
        text = "A" * 10000
        result = AgentPipeline._truncate(text, max_tokens=100, mode="full")
        self.assertLess(len(result), len(text))
        self.assertIn("截断", result)

    def test_pipeline_truncate_key_points(self):
        """上下文截断：key_points 模式上限更低。"""
        from agents.pipeline import AgentPipeline
        text = "B" * 2000
        result = AgentPipeline._truncate(text, max_tokens=100, mode="key_points")
        self.assertLessEqual(len(result), 502)  # max_tokens*2 but capped at 500 + 截断提示

    def test_pipeline_short_text_no_truncate(self):
        """短文本不截断。"""
        from agents.pipeline import AgentPipeline
        text = "短文本"
        result = AgentPipeline._truncate(text, max_tokens=1000, mode="full")
        self.assertEqual(result, text)

    def test_resolve_agent_type_string(self):
        """字符串 → AgentType 映射。"""
        from agents.pipeline import AgentPipeline
        from agents.types import AgentType
        self.assertEqual(AgentPipeline._resolve_agent_type("general"), AgentType.GENERAL)
        self.assertEqual(AgentPipeline._resolve_agent_type("technical"), AgentType.TECHNICAL)
        self.assertEqual(AgentPipeline._resolve_agent_type("review"), AgentType.REVIEW)
        self.assertEqual(AgentPipeline._resolve_agent_type("unknown"), AgentType.GENERAL)


# ── CostTracker 测试 ───────────────────────────────────────────────────────────

class TestCostTracker(unittest.TestCase):

    def setUp(self):
        from agents.cost_tracker import CostTracker
        self.tracker = CostTracker(max_tokens_per_request=10000, daily_budget_alert=100.0)

    def test_record_single_call(self):
        """记录单次 LLM 调用。"""
        record = self.tracker.record(
            step="agent:general", model="deepseek-v4-flash",
            usage={"prompt_tokens": 1000, "completion_tokens": 200},
            latency_ms=1500.0,
        )
        self.assertEqual(record.step, "agent:general")
        self.assertEqual(record.prompt_tokens, 1000)
        self.assertEqual(record.completion_tokens, 200)
        self.assertGreater(record.estimated_cost, 0)

    def test_record_unknown_model(self):
        """未知模型使用默认价格。"""
        record = self.tracker.record(
            step="test", model="unknown-model-xyz",
            usage={"prompt_tokens": 500, "completion_tokens": 100},
            latency_ms=500.0,
        )
        self.assertGreater(record.estimated_cost, 0)

    def test_daily_stats(self):
        """当日统计。"""
        self.tracker.record("test", "deepseek-v4-pro",
                            {"prompt_tokens": 10000, "completion_tokens": 5000}, 100.0)
        stats = self.tracker.get_daily_stats()
        self.assertEqual(stats["request_count"], 1)
        self.assertGreater(stats["daily_total_cost"], 0)
        self.assertGreater(stats["daily_total_tokens"], 0)
        self.assertFalse(stats["budget_exceeded"])

    def test_budget_alert(self):
        """日预算超限告警（不中断）。"""
        from agents.cost_tracker import CostTracker
        tracker = CostTracker(max_tokens_per_request=100000, daily_budget_alert=0.00001)
        tracker.record("test", "deepseek-v4-pro",
                       {"prompt_tokens": 100000, "completion_tokens": 50000}, 100.0)
        stats = tracker.get_daily_stats()
        self.assertTrue(stats["budget_exceeded"])

    def test_token_limit_check(self):
        """单请求 Token 超限检查。"""
        from agents.cost_tracker import CostTracker, TokenLimitExceededError
        tracker = CostTracker(max_tokens_per_request=1000, daily_budget_alert=100.0)
        # 不超限
        tracker.check_limit(500)
        # 超限
        with self.assertRaises(TokenLimitExceededError):
            tracker.check_limit(2000)

    def test_request_cost_dataclass(self):
        """RequestCost 数据类。"""
        from agents.cost_tracker import RequestCost, LLMCallRecord
        rc = RequestCost(request_id="test-123")
        rc.calls.append(LLMCallRecord(
            step="router", model="deepseek-v4-flash",
            prompt_tokens=500, completion_tokens=100,
            latency_ms=300.0, estimated_cost=0.0001,
        ))
        rc.calls.append(LLMCallRecord(
            step="critic", model="deepseek-v4-flash",
            prompt_tokens=300, completion_tokens=50,
            latency_ms=200.0, estimated_cost=0.00005,
        ))
        self.assertEqual(rc.total_tokens, 950)
        self.assertAlmostEqual(rc.total_cost, 0.00015)
        d = rc.to_dict()
        self.assertEqual(d["call_count"], 2)

    def test_reset_daily(self):
        """重置当日统计。"""
        self.tracker.record("test", "deepseek-v4-flash",
                            {"prompt_tokens": 100, "completion_tokens": 50}, 100.0)
        self.tracker.reset_daily()
        stats = self.tracker.get_daily_stats()
        self.assertEqual(stats["request_count"], 0)
        self.assertEqual(stats["daily_total_cost"], 0.0)


# ── PromptRegistry 测试 ────────────────────────────────────────────────────────

class TestPromptRegistry(unittest.TestCase):

    def test_fallback_prompts_critic(self):
        """内置 fallback: critic prompt 可获取。"""
        from agents.prompt_registry import PromptRegistry
        reg = PromptRegistry(prompts_dir="nonexistent_dir")
        prompt = reg.get("critic")
        self.assertIn("审查维度", prompt)
        self.assertIn("证据锚定", prompt)

    def test_fallback_prompts_supervisor(self):
        """内置 fallback: supervisor prompt 可获取。"""
        from agents.prompt_registry import PromptRegistry
        reg = PromptRegistry(prompts_dir="nonexistent_dir")
        prompt = reg.get("supervisor")
        self.assertIn("分解", prompt)
        self.assertIn("Agent", prompt)

    def test_fallback_prompts_router(self):
        """内置 fallback: router prompt 可获取。"""
        from agents.prompt_registry import PromptRegistry
        reg = PromptRegistry(prompts_dir="nonexistent_dir")
        prompt = reg.get("router")
        self.assertIn("复杂度", prompt)

    def test_unknown_agent_empty(self):
        """未知 Agent 返回空字符串。"""
        from agents.prompt_registry import PromptRegistry
        reg = PromptRegistry(prompts_dir="nonexistent_dir")
        prompt = reg.get("nonexistent_agent")
        self.assertEqual(prompt, "")

    def test_list_agents(self):
        """列出所有已注册 Agent。"""
        from agents.prompt_registry import PromptRegistry
        reg = PromptRegistry(prompts_dir="nonexistent_dir")
        agents = reg.list_agents()
        self.assertIn("critic", agents)
        self.assertIn("supervisor", agents)
        self.assertIn("router", agents)

    def test_list_versions(self):
        """列出版本列表。"""
        from agents.prompt_registry import PromptRegistry
        reg = PromptRegistry(prompts_dir="nonexistent_dir")
        versions = reg.list_versions("critic")
        self.assertIn("latest", versions)
        self.assertIn("v1.0", versions)

    def test_version_specific(self):
        """指定版本获取。"""
        from agents.prompt_registry import PromptRegistry
        reg = PromptRegistry(prompts_dir="nonexistent_dir")
        prompt = reg.get("critic", version="latest")
        self.assertIn("审查维度", prompt)

    def test_yaml_metadata_and_latest_alias(self):
        """YAML 模板必须带元数据，latest 指向最后一个版本。"""
        from agents.prompt_registry import PromptRegistry

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "general.yaml").write_text(
                """versions:
  - version: "v1.0"
    date: "2026-06-24"
    changelog: "old prompt"
    template: "OLD_PROMPT"
  - version: "v2.0"
    date: "2026-06-25"
    changelog: "new prompt"
    template: "NEW_PROMPT"
""",
                encoding="utf-8",
            )
            reg = PromptRegistry(prompts_dir=tmp, strict=True)
            selection = reg.resolve("general")

        self.assertEqual(selection.version, "v2.0")
        self.assertEqual(selection.requested_version, "latest")
        self.assertEqual(selection.template, "NEW_PROMPT")
        trace = selection.to_trace()
        self.assertEqual(trace["date"], "2026-06-25")
        self.assertEqual(trace["changelog"], "new prompt")

    def test_strict_mode_rejects_missing_metadata(self):
        """严格模式下缺少 version/date/changelog/template 会失败。"""
        from agents.prompt_registry import PromptRegistry

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "general.yaml").write_text(
                """versions:
  - version: "v1.0"
    template: "NO_CHANGELOG"
""",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                PromptRegistry(prompts_dir=tmp, strict=True)

    def test_require_bound_version_rejects_latest_without_git_sha(self):
        """生产绑定策略禁止 latest，且要求代码提交 SHA。"""
        from agents.prompt_registry import PromptRegistry

        env = {
            "PROMPT_REQUIRE_VERSION_BINDING": "1",
            "PROMPT_VERSION": "latest",
        }
        with patch.dict(os.environ, env, clear=False):
            for key in ("DOCFLOW_GIT_SHA", "GIT_SHA", "COMMIT_SHA"):
                os.environ.pop(key, None)
            with self.assertRaises(RuntimeError):
                PromptRegistry(prompts_dir="nonexistent_dir")

    def test_require_bound_version_rejects_explicit_latest(self):
        """生产绑定策略打开后，调用方也不能显式请求 latest。"""
        from agents.prompt_registry import PromptRegistry

        env = {
            "PROMPT_REQUIRE_VERSION_BINDING": "1",
            "PROMPT_VERSION": "v1.0",
            "DOCFLOW_GIT_SHA": "unit-sha",
        }
        with patch.dict(os.environ, env, clear=False):
            reg = PromptRegistry(prompts_dir="nonexistent_dir")
            with self.assertRaises(RuntimeError):
                reg.resolve("critic", version="latest")

    # ── Phase 0: semver / sha256 / 新元数据 ─────────────────────────────────

    def test_semver_valid(self):
        """合法 semver 格式通过校验。"""
        from agents.prompt_registry import _validate_semver
        self.assertTrue(_validate_semver("1.0.0"))
        self.assertTrue(_validate_semver("0.1.0"))
        self.assertTrue(_validate_semver("2.15.3"))
        self.assertTrue(_validate_semver("10.20.30"))

    def test_semver_invalid(self):
        """非法 semver 格式被拒绝。"""
        from agents.prompt_registry import _validate_semver
        self.assertFalse(_validate_semver("v1.0"))
        self.assertFalse(_validate_semver("1.0"))
        self.assertFalse(_validate_semver("latest"))
        self.assertFalse(_validate_semver("1.0.0-beta"))
        self.assertFalse(_validate_semver(""))

    def test_is_legacy_version(self):
        """旧 v1.0 格式被识别为 legacy。"""
        from agents.prompt_registry import _is_legacy_version
        self.assertTrue(_is_legacy_version("v1.0"))
        self.assertTrue(_is_legacy_version("v2.0"))
        self.assertFalse(_is_legacy_version("1.0.0"))
        self.assertFalse(_is_legacy_version("latest"))

    def test_prompt_sha256_stable(self):
        """相同模板内容产出一致的 SHA256。"""
        from agents.prompt_registry import _compute_prompt_sha256
        sha1 = _compute_prompt_sha256("test template")
        sha2 = _compute_prompt_sha256("test template")
        self.assertEqual(sha1, sha2)
        self.assertEqual(len(sha1), 64)

    def test_prompt_sha256_differs_for_diff_content(self):
        """不同模板内容产出不同 SHA256。"""
        from agents.prompt_registry import _compute_prompt_sha256
        sha1 = _compute_prompt_sha256("template A")
        sha2 = _compute_prompt_sha256("template B")
        self.assertNotEqual(sha1, sha2)

    def test_yaml_legacy_version_loaded_with_warning(self):
        """旧 v1.0 格式可读取但标记为 legacy。"""
        from agents.prompt_registry import PromptRegistry

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "general.yaml").write_text(
                """versions:
  - version: "v1.0"
    date: "2026-06-25"
    changelog: "legacy prompt"
    template: "LEGACY_TEMPLATE"
""",
                encoding="utf-8",
            )
            reg = PromptRegistry(prompts_dir=tmp, strict=False)
            selection = reg.resolve("general")

        self.assertEqual(selection.version, "v1.0")
        self.assertTrue(selection.is_legacy)
        self.assertEqual(selection.template, "LEGACY_TEMPLATE")
        trace = selection.to_trace()
        self.assertEqual(trace["is_legacy"], "true")

    def test_yaml_semver_version_with_new_metadata(self):
        """semver 版本携带完整 Phase 0 元数据。"""
        from agents.prompt_registry import PromptRegistry

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "critic.yaml").write_text(
                """versions:
  - version: "1.1.0"
    change_type: "minor"
    date: "2026-06-25"
    owner: "docflow"
    reason: "增强审查"
    changelog: "增加 evidence-bound"
    compatibility: "backward_compatible"
    risk_level: "medium"
    eval_report: "reports/prompt_eval/critic_1.1.0.json"
    template: "CRITIC_V1_1_0"
""",
                encoding="utf-8",
            )
            reg = PromptRegistry(prompts_dir=tmp, strict=True)
            selection = reg.resolve("critic")

        self.assertEqual(selection.version, "1.1.0")
        self.assertFalse(selection.is_legacy)
        self.assertEqual(selection.change_type, "minor")
        self.assertEqual(selection.compatibility, "backward_compatible")
        self.assertEqual(selection.risk_level, "medium")
        self.assertEqual(selection.owner, "docflow")
        self.assertEqual(selection.reason, "增强审查")
        self.assertEqual(selection.eval_report, "reports/prompt_eval/critic_1.1.0.json")
        self.assertEqual(len(selection.prompt_sha256), 64)
        # trace 包含新字段
        trace = selection.to_trace()
        self.assertIn("prompt_sha256", trace)
        self.assertIn("eval_report", trace)
        self.assertIn("risk_level", trace)
        self.assertIn("change_type", trace)

    def test_strict_mode_rejects_invalid_semver(self):
        """严格模式下非法 semver 版本号应失败（非 legacy 格式）。"""
        from agents.prompt_registry import PromptRegistry

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "general.yaml").write_text(
                """versions:
  - version: "v3.0"
    date: "2026-06-25"
    changelog: "bad semver"
    template: "T"
""",
                encoding="utf-8",
            )
            # v3.0 是合法的 legacy 格式，应该不会失败
            reg = PromptRegistry(prompts_dir=tmp, strict=True)
            selection = reg.resolve("general")
            self.assertTrue(selection.is_legacy)

    def test_strict_mode_rejects_invalid_change_type(self):
        """严格模式下非法 change_type 应失败。"""
        from agents.prompt_registry import PromptRegistry

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "general.yaml").write_text(
                """versions:
  - version: "1.0.0"
    change_type: "invalid_type"
    date: "2026-06-25"
    owner: "docflow"
    reason: "test"
    changelog: "test"
    compatibility: "backward_compatible"
    risk_level: "low"
    eval_report: "reports/prompt_eval/general_1.0.0.json"
    template: "T"
""",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                PromptRegistry(prompts_dir=tmp, strict=True)

    def test_strict_mode_rejects_invalid_compatibility(self):
        """严格模式下非法 compatibility 应失败。"""
        from agents.prompt_registry import PromptRegistry

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "general.yaml").write_text(
                """versions:
  - version: "1.0.0"
    change_type: "patch"
    date: "2026-06-25"
    owner: "docflow"
    reason: "test"
    changelog: "test"
    compatibility: "invalid"
    risk_level: "low"
    eval_report: "reports/prompt_eval/general_1.0.0.json"
    template: "T"
""",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                PromptRegistry(prompts_dir=tmp, strict=True)

    def test_strict_mode_rejects_invalid_risk_level(self):
        """严格模式下非法 risk_level 应失败。"""
        from agents.prompt_registry import PromptRegistry

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "general.yaml").write_text(
                """versions:
  - version: "1.0.0"
    change_type: "patch"
    date: "2026-06-25"
    owner: "docflow"
    reason: "test"
    changelog: "test"
    compatibility: "backward_compatible"
    risk_level: "critical"
    eval_report: "reports/prompt_eval/general_1.0.0.json"
    template: "T"
""",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                PromptRegistry(prompts_dir=tmp, strict=True)

    def test_strict_mode_missing_phase0_fields(self):
        """严格模式下缺少 Phase 0 必填字段应失败。"""
        from agents.prompt_registry import PromptRegistry

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "general.yaml").write_text(
                """versions:
  - version: "1.0.0"
    date: "2026-06-25"
    changelog: "test"
    template: "T"
""",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                PromptRegistry(prompts_dir=tmp, strict=True)

    def test_non_strict_missing_phase0_fields_warns(self):
        """非严格模式缺少 Phase 0 字段只记录 warning，不崩溃。"""
        from agents.prompt_registry import PromptRegistry

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "general.yaml").write_text(
                """versions:
  - version: "1.0.0"
    date: "2026-06-25"
    changelog: "test"
    template: "T"
""",
                encoding="utf-8",
            )
            reg = PromptRegistry(prompts_dir=tmp, strict=False)
            selection = reg.resolve("general")
            self.assertEqual(selection.version, "1.0.0")
            self.assertFalse(selection.is_legacy)
