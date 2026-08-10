"""Auto model routing tests."""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from agents.output_budget import ANSWER_MODE_OUTPUT_TOKENS
from core.auto_router import AutoModelRouter
from core.model_registry import ModelConfig, ModelRegistry


def req(message: str, **kwargs):
    data = {
        "message": message,
        "context": "",
        "answer_mode": "standard",
        "web_search_enabled": False,
    }
    data.update(kwargs)
    return SimpleNamespace(**data)


class TestAutoModelRouter(unittest.TestCase):
    def setUp(self):
        self.models = [
            ModelConfig(
                name="deepseek-v4-flash",
                provider="deepseek",
                model_id="deepseek-v4-flash",
                cost_ratio=0.06,
                capabilities=["chat"],
                max_tokens=4096,
                api_key="k",
            ),
            ModelConfig(
                name="deepseek-v4-pro",
                provider="deepseek",
                model_id="deepseek-v4-pro",
                cost_ratio=0.16,
                capabilities=["chat"],
                max_tokens=32000,
                api_key="k",
            ),
            ModelConfig(
                name="glm-5.1",
                provider="glm",
                model_id="glm-5.1",
                cost_ratio=0.08,
                capabilities=["chat", "function_calling"],
                max_tokens=131072,
                api_key="k",
            ),
        ]
        self.router = AutoModelRouter()

    def test_simple_question_prefers_low_cost_model(self):
        decision = self.router.select(req("你好"), self.models)

        self.assertEqual(decision.model_name, "deepseek-v4-flash")
        self.assertIn("intent:simple", decision.reason_codes)
        self.assertEqual(decision.policy, "balanced")

    def test_review_task_prefers_stronger_model(self):
        decision = self.router.select(req("请审校这份合同风险并指出问题"), self.models)

        self.assertIn(decision.model_name, {"deepseek-v4-pro", "glm-5.1"})
        self.assertNotEqual(decision.model_name, "deepseek-v4-flash")
        self.assertIn("intent:review", decision.reason_codes)

    def test_long_context_filters_small_window(self):
        long_context = "制度内容" * 4000
        decision = self.router.select(req("总结全文", context=long_context), self.models)

        self.assertNotEqual(decision.model_name, "deepseek-v4-flash")
        self.assertIn("context:long", decision.reason_codes)

    def test_function_calling_requires_capable_model(self):
        request = req("需要调用工具查资料")
        request.requires_function_calling = True
        decision = self.router.select(request, self.models)

        self.assertEqual(decision.model_name, "glm-5.1")
        self.assertIn("tools:function_calling", decision.reason_codes)

    def test_preloaded_tools_do_not_require_function_calling(self):
        decision = self.router.select(req("联网搜索后总结", web_search_enabled=True), self.models)

        self.assertIn(decision.model_name, {"deepseek-v4-flash", "deepseek-v4-pro", "glm-5.1"})
        self.assertIn("tools:preload", decision.reason_codes)

    def test_policy_can_be_overridden_by_env(self):
        with patch.dict(os.environ, {"AUTO_ROUTE_POLICY": "quality"}, clear=False):
            decision = AutoModelRouter().select(req("请分析接口配置问题"), self.models)

        self.assertEqual(decision.policy, "quality")
        self.assertIn("policy:quality", decision.reason_codes)

    def test_budget_remaining_filters_over_budget_models(self):
        decision = self.router.select(
            req("请审校这份合同风险并指出问题"),
            self.models,
            budget_remaining=0.0003,
        )

        self.assertEqual(decision.model_name, "deepseek-v4-flash")
        self.assertLessEqual(decision.estimated_cost, 0.0003)

    def test_circuit_open_model_is_skipped(self):
        env = {
            "MODELS": (
                "cheap:p1:cheap:0.01:chat:4096,"
                "strong:p2:strong-pro:0.2:chat:32000"
            ),
            "P1_API_KEY": "k1",
            "P2_API_KEY": "k2",
        }
        with patch.dict(os.environ, env, clear=True):
            registry = ModelRegistry()
            registry.record_failure("cheap", "timeout")
            registry.record_failure("cheap", "timeout")
            registry.record_failure("cheap", "timeout")
            decision = AutoModelRouter(registry).select(req("你好"), registry.list_all())

        self.assertEqual(decision.model_name, "strong")

    def test_expected_output_tokens_use_shared_answer_mode_budget(self):
        decision = self.router.select(req("请生成详细分析报告", answer_mode="detailed"), self.models)

        self.assertEqual(decision.estimated_output_tokens, ANSWER_MODE_OUTPUT_TOKENS["detailed"])
        self.assertIn("output:detailed", decision.reason_codes)
        self.assertIn("output:long_form", decision.reason_codes)

    def test_model_output_limit_filters_small_output_model(self):
        models = [
            ModelConfig(
                name="small-output",
                provider="test",
                model_id="small",
                cost_ratio=0.01,
                capabilities=["chat"],
                max_tokens=131072,
                max_output_tokens=1024,
                api_key="k",
            ),
            ModelConfig(
                name="large-output",
                provider="test",
                model_id="large",
                cost_ratio=0.2,
                capabilities=["chat"],
                max_tokens=131072,
                max_output_tokens=8192,
                api_key="k",
            ),
        ]

        decision = self.router.select(req("请生成详细分析报告", answer_mode="detailed"), models)

        self.assertEqual(decision.model_name, "large-output")
        self.assertEqual(decision.estimated_output_tokens, 8192)


if __name__ == "__main__":
    unittest.main()
