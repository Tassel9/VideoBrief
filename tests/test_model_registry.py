"""多模型配置模块单元测试（R-MOD-01）"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from core.model_registry import ModelConfig, ModelRegistry


class TestModelConfig(unittest.TestCase):
    """ModelConfig 数据类基本测试。"""

    def test_default_values(self):
        cfg = ModelConfig(name="test", provider="deepseek", model_id="test-model")
        self.assertEqual(cfg.name, "test")
        self.assertEqual(cfg.provider, "deepseek")
        self.assertEqual(cfg.model_id, "test-model")
        self.assertEqual(cfg.cost_ratio, 1.0)
        self.assertEqual(cfg.capabilities, ["chat"])
        self.assertEqual(cfg.max_tokens, 4096)
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.tags, [])

    def test_custom_values(self):
        cfg = ModelConfig(
            name="gpt-4o",
            provider="openai",
            model_id="gpt-4o",
            cost_ratio=2.5,
            capabilities=["chat", "vision", "function_calling"],
            max_tokens=128000,
            base_url="https://api.openai.com/v1",
            api_key="sk-test",
            tags=["recommended", "new"],
        )
        self.assertEqual(cfg.cost_ratio, 2.5)
        self.assertEqual(len(cfg.capabilities), 3)
        self.assertIn("vision", cfg.capabilities)
        self.assertIn("recommended", cfg.tags)


class TestModelRegistryParsing(unittest.TestCase):
    """ModelRegistry 解析逻辑测试。"""

    def test_parse_standard_models(self):
        """解析标准 MODELS 配置。"""
        env = {
            "MODELS": "deepseek-v4-flash:deepseek:deepseek-v4-flash:0.06:chat:4096,"
                      "deepseek-v4-pro:deepseek:deepseek-v4-pro:0.16:chat:32000",
            "DEEPSEEK_API_KEY": "sk-test-key",
            "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
        }
        with patch.dict(os.environ, env, clear=True):
            registry = ModelRegistry()
            models = registry.list_all()
            self.assertEqual(len(models), 2)
            # 按 cost_ratio 升序：flash(0.06) < pro(0.16)
            self.assertEqual(models[0].name, "deepseek-v4-flash")
            self.assertEqual(models[0].cost_ratio, 0.06)
            self.assertEqual(models[1].name, "deepseek-v4-pro")
            self.assertEqual(models[1].cost_ratio, 0.16)

    def test_parse_with_optional_fields(self):
        """解析带 cost/caps/tokens 可选字段的配置。"""
        env = {
            "MODELS": "m1:p1:m1:0.5:chat;vision:8192,m2:p2:m2",
            "P1_API_KEY": "key1",
            "P2_API_KEY": "key2",
        }
        with patch.dict(os.environ, env, clear=True):
            registry = ModelRegistry()
            models = registry.list_all()
            self.assertEqual(len(models), 2)
            m1 = registry.get("m1")
            self.assertEqual(m1.cost_ratio, 0.5)
            self.assertEqual(m1.capabilities, ["chat", "vision"])
            self.assertEqual(m1.max_tokens, 8192)
            m2 = registry.get("m2")
            self.assertEqual(m2.cost_ratio, 1.0)
            self.assertEqual(m2.capabilities, ["chat"])
            self.assertEqual(m2.max_tokens, 4096)

    def test_anthropic_alias_provider_uses_alias_env_and_protocol(self):
        """cjb_* aliases can use separate credentials while still using Anthropic protocol."""
        env = {
            "MODELS": "cjb_flash:cjb_flash:opus:1.0:chat:131072",
            "CJB_FLASH_API_KEY": "flash-key",
            "CJB_FLASH_BASE_URL": "http://local-llm:8015",
        }
        with patch.dict(os.environ, env, clear=True):
            registry = ModelRegistry()
            cfg = registry.get("cjb_flash")
            self.assertIsNotNone(cfg)
            self.assertEqual(cfg.provider, "cjb_flash")
            self.assertEqual(cfg.model_id, "opus")
            self.assertEqual(cfg.api_key, "flash-key")
            self.assertEqual(cfg.base_url, "http://local-llm:8015")
            self.assertEqual(cfg.api_type, "anthropic")

    def test_single_model_fallback(self):
        """未设置 MODELS 时降级单模型模式。"""
        env = {
            "DEEPSEEK_MODEL": "deepseek-v4-flash",
            "DEEPSEEK_API_KEY": "sk-fallback",
            "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
        }
        with patch.dict(os.environ, env, clear=True):
            registry = ModelRegistry()
            models = registry.list_all()
            self.assertEqual(len(models), 1)
            self.assertEqual(models[0].name, "deepseek-v4-flash")
            self.assertEqual(models[0].provider, "deepseek")

    def test_missing_api_key_skipped(self):
        """缺少 API Key 的模型自动跳过，其余模型正常加载。"""
        env = {
            "MODELS": "m1:p1:m1:0.1,m2:p2:m2:0.2",
            "P1_API_KEY": "key1",
            # P2_API_KEY 未设置 → m2 应跳过，m1 保留
        }
        with patch.dict(os.environ, env, clear=True):
            registry = ModelRegistry()
            models = registry.list_all()
            self.assertEqual(len(models), 1)
            self.assertEqual(models[0].name, "m1")

    def test_all_models_missing_keys_raises_detailed(self):
        """全部模型缺少 API Key 时，RuntimeError 列出缺失环境变量。"""
        env = {
            "MODELS": "m1:p1:m1:0.1,m2:p2:m2:0.2",
            # P1_API_KEY 和 P2_API_KEY 均未设置
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError) as ctx:
                ModelRegistry()
            msg = str(ctx.exception)
            self.assertIn("未配置任何模型", msg)
            self.assertIn("P1_API_KEY", msg)
            self.assertIn("P2_API_KEY", msg)

    def test_parse_error_collected(self):
        """格式无效的条目汇总到错误信息中。"""
        env = {
            "MODELS": "bad-entry,good:p1:good:1.0",
            "P1_API_KEY": "key1",
        }
        with patch.dict(os.environ, env, clear=True):
            registry = ModelRegistry()
            # bad-entry 格式无效（少于3段），应被跳过但 good 保留
            models = registry.list_all()
            self.assertEqual(len(models), 1)
            self.assertEqual(models[0].name, "good")

    def test_zero_models_raises(self):
        """零模型时抛 RuntimeError。"""
        env: dict = {}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError) as ctx:
                ModelRegistry()
            self.assertIn("未配置任何模型", str(ctx.exception))


class TestModelRegistryAPI(unittest.TestCase):
    """ModelRegistry 查询 API 测试。"""

    @classmethod
    def _make_registry(cls):
        env = {
            "MODELS": "cheap:p1:cheap:0.1,mid:p1:mid:0.5,expensive:p2:expensive:2.0:chat;vision:32000",
            "P1_API_KEY": "key1",
            "P2_API_KEY": "key2",
        }
        with patch.dict(os.environ, env, clear=True):
            return ModelRegistry()

    def setUp(self):
        self.registry = self._make_registry()

    def test_get_exist(self):
        cfg = self.registry.get("cheap")
        self.assertIsNotNone(cfg)
        self.assertEqual(cfg.cost_ratio, 0.1)

    def test_get_not_exist(self):
        self.assertIsNone(self.registry.get("nonexistent"))

    def test_get_default(self):
        default = self.registry.get_default()
        self.assertEqual(default.name, "cheap")  # 第一个模型

    def test_list_all_sorted_by_cost(self):
        models = self.registry.list_all()
        self.assertEqual(models[0].name, "cheap")
        self.assertEqual(models[1].name, "mid")
        self.assertEqual(models[2].name, "expensive")

    def test_list_names(self):
        names = self.registry.list_names()
        self.assertEqual(names, ["cheap", "mid", "expensive"])

    def test_validate_valid(self):
        self.assertTrue(self.registry.validate("cheap"))

    def test_validate_invalid(self):
        self.assertFalse(self.registry.validate("nonexistent"))

    def test_reload(self):
        """热加载：用 patch 修改 env 后 reload，模型列表应更新。"""
        with patch.dict(
            os.environ,
            {"MODELS": "new-model:p1:new:1.0", "P1_API_KEY": "key1"},
            clear=True,
        ):
            self.registry.reload()
            models = self.registry.list_all()
            self.assertEqual(len(models), 1)
            self.assertEqual(models[0].name, "new-model")


class TestModelRegistryBackCompat(unittest.TestCase):
    """向后兼容性测试。"""

    def test_deepseek_model_without_models_env(self):
        """MODELS 未设置 + DEEPSEEK_MODEL 有效 → 单模型工作。"""
        env = {
            "DEEPSEEK_MODEL": "deepseek-v4-flash",
            "DEEPSEEK_API_KEY": "sk-backcompat",
        }
        with patch.dict(os.environ, env, clear=True):
            registry = ModelRegistry()
            self.assertEqual(registry.get_default().name, "deepseek-v4-flash")

    def test_empty_string_fallback(self):
        """MODELS 未设置 + DEEPSEEK_MODEL 空字符串 → RuntimeError 并提示缺失变量。"""
        env = {
            "DEEPSEEK_MODEL": "",
            "DEEPSEEK_API_KEY": "",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError) as ctx:
                ModelRegistry()
            msg = str(ctx.exception)
            self.assertIn("未配置任何模型", msg)
            self.assertIn("DEEPSEEK_MODEL", msg)

    def test_nonexistent_model_name_validate_false(self):
        """不存在的模型 validate 返回 False。"""
        env = {
            "DEEPSEEK_MODEL": "m",
            "DEEPSEEK_API_KEY": "k",
        }
        with patch.dict(os.environ, env, clear=True):
            registry = ModelRegistry()
            self.assertFalse(registry.validate("nonexistent"))


class TestModelRegistryCircuitBreaker(unittest.TestCase):
    """熔断状态追踪测试（Phase D-2）。"""

    @classmethod
    def _make_registry(cls):
        env = {
            "MODELS": "m1:p1:m1:0.1,m2:p2:m2:0.2",
            "P1_API_KEY": "k1",
            "P2_API_KEY": "k2",
        }
        with patch.dict(os.environ, env, clear=True):
            return ModelRegistry()

    def setUp(self):
        self.registry = self._make_registry()

    def test_circuit_initially_closed(self):
        self.assertFalse(self.registry.is_circuit_open("m1"))

    def test_circuit_opens_after_three_failures(self):
        for _ in range(3):
            self.registry.record_failure("m1", "test error")
        self.assertTrue(self.registry.is_circuit_open("m1"))

    def test_circuit_opens_after_two_failures_does_not_open(self):
        self.registry.record_failure("m1", "e1")
        self.registry.record_failure("m1", "e2")
        self.assertFalse(self.registry.is_circuit_open("m1"))

    def test_success_resets_failure_count(self):
        self.registry.record_failure("m1", "e1")
        self.registry.record_failure("m1", "e2")
        self.registry.record_success("m1")
        # 重置后再次失败 2 次不应熔断
        self.registry.record_failure("m1", "e3")
        self.registry.record_failure("m1", "e4")
        self.assertFalse(self.registry.is_circuit_open("m1"))

    def test_success_closes_open_circuit(self):
        for _ in range(3):
            self.registry.record_failure("m1", "test error")
        self.assertTrue(self.registry.is_circuit_open("m1"))

        self.registry.record_success("m1")

        self.assertFalse(self.registry.is_circuit_open("m1"))
        self.assertEqual(self.registry.get_health("m1")["failure_count"], 0)

    def test_health_snapshot_reports_all_models(self):
        self.registry.record_failure("m1", "e1")
        snapshot = self.registry.health_snapshot()

        self.assertEqual(set(snapshot), {"m1", "m2"})
        self.assertEqual(snapshot["m1"]["failure_count"], 1)
        self.assertFalse(snapshot["m2"]["circuit_open"])

    def test_unknown_model_not_open(self):
        self.assertFalse(self.registry.is_circuit_open("nonexistent"))


class TestModelRegistryTemporary(unittest.TestCase):
    """临时自定义模型注册测试（Phase D-3）。"""

    @classmethod
    def _make_registry(cls):
        env = {
            "DEEPSEEK_MODEL": "default",
            "DEEPSEEK_API_KEY": "k",
        }
        with patch.dict(os.environ, env, clear=True):
            return ModelRegistry()

    def setUp(self):
        self.registry = self._make_registry()

    def test_register_temporary(self):
        cfg = self.registry.register_temporary({
            "name": "my-custom-model",
            "provider": "openai-compatible",
            "model_id": "my-model-v1",
            "base_url": "https://my-api.example.com/v1",
            "api_key": "sk-custom",
        })
        self.assertEqual(cfg.name, "my-custom-model")
        self.assertIn("custom", cfg.tags)
        self.assertTrue(self.registry.validate("my-custom-model"))

    def test_register_temporary_default_name(self):
        cfg = self.registry.register_temporary({})
        self.assertEqual(cfg.name, "custom-model")


if __name__ == "__main__":
    unittest.main()
