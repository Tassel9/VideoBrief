"""多模型注册表（R-MOD-01）

从环境变量 MODELS 解析多模型配置，提供查询/校验/默认模型 API。
未设置 MODELS 时自动降级为单模型模式（读 DEEPSEEK_MODEL）。
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class ModelConfig:
    """单个 LLM 模型的配置。"""

    name: str
    provider: str  # deepseek | qwen | openai | glm | moonshot | anthropic ...
    model_id: str  # API 调用时的实际 model 参数
    cost_ratio: float = 1.0  # 相对价格系数
    capabilities: List[str] = field(default_factory=lambda: ["chat"])
    max_tokens: int = 4096
    max_output_tokens: Optional[int] = None
    base_url: str = ""
    api_key: str = ""  # 从 {PROVIDER}_API_KEY 环境变量读取
    enabled: bool = True
    tags: List[str] = field(default_factory=list)
    api_type: str = "openai"  # "openai" | "anthropic" — API 协议类型（R-ANT-04）


class ModelRegistry:
    """多模型注册表。

    从环境变量 MODELS 加载配置，未设置时降级为单模型模式。
    提供查询、校验、默认模型、热加载和熔断状态追踪。
    """

    def __init__(self):
        self._models: Dict[str, ModelConfig] = {}
        self._default: Optional[str] = None
        # Phase D-2: 熔断状态追踪
        self._circuit_open: Dict[str, float] = {}  # model_name → 熔断截止时间戳
        self._failure_counts: Dict[str, int] = {}  # model_name → 连续失败次数
        self._load()

    # ── 加载逻辑 ────────────────────────────────────────────────────────

    def _load(self) -> None:
        models_env = os.getenv("MODELS", "").strip()
        missing_keys: list[str] = []
        parse_errors: list[str] = []
        if models_env:
            self._parse_models(models_env, missing_keys, parse_errors)
        else:
            self._load_single_model(missing_keys)  # 向后兼容

        if not self._models:
            detail_parts = ["未配置任何模型，请设置 MODELS 或 DEEPSEEK_MODEL 环境变量"]
            if missing_keys:
                detail_parts.append(
                    "以下环境变量缺失: " + ", ".join(sorted(set(missing_keys)))
                )
            if parse_errors:
                detail_parts.append(
                    "以下配置解析失败: " + "; ".join(parse_errors[:5])
                )
            raise RuntimeError("; ".join(detail_parts))
        elif missing_keys:
            logger.warning(
                "ModelRegistry: 部分模型因缺少 API Key 被跳过，缺失环境变量: %s",
                ", ".join(sorted(set(missing_keys))),
            )

        self._default = os.getenv("DEFAULT_MODEL", list(self._models.keys())[0])
        logger.info(
            "ModelRegistry: %d 个模型已加载，默认: %s",
            len(self._models),
            self._default,
        )

    def _parse_models(
        self, raw: str,
        missing_keys: list[str] | None = None,
        parse_errors: list[str] | None = None,
    ) -> None:
        """解析 MODELS=name:provider:model_id:cost:cap1;cap2:tokens

        字段分隔符为 ``:``，模型分隔符为 ``,``，capabilities 分隔符为 ``;``。
        """
        if missing_keys is None:
            missing_keys = []
        if parse_errors is None:
            parse_errors = []
        for entry in raw.split(","):
            entry = entry.strip()
            if not entry:
                continue
            parts = entry.split(":")
            if len(parts) < 3:
                msg = f"条目格式无效 (需至少 name:provider:model_id): {entry}"
                logger.warning("跳过无效模型配置: %s", entry)
                parse_errors.append(msg)
                continue

            name = parts[0].strip()
            provider = parts[1].strip()
            model_id = parts[2].strip()
            cost = float(parts[3]) if len(parts) > 3 and parts[3].strip() else 1.0
            caps_raw = parts[4].strip() if len(parts) > 4 else ""
            caps = caps_raw.split(";") if caps_raw else ["chat"]
            max_tok = int(parts[5]) if len(parts) > 5 and parts[5].strip() else 4096
            max_output = int(parts[6]) if len(parts) > 6 and parts[6].strip() else None

            env_prefix = provider.upper().replace("-", "_")
            key_env = f"{env_prefix}_API_KEY"
            api_key = os.getenv(key_env, "")
            base_url = os.getenv(f"{env_prefix}_BASE_URL", "")

            if not api_key:
                logger.warning("模型 %s 缺少 API Key（%s），已跳过", name, key_env)
                missing_keys.append(key_env)
                continue

            # R-ANT-04: 根据 provider 自动推断 api_type
            _PROVIDER_API_TYPES: Dict[str, str] = {
                "anthropic": "anthropic",
                "cjb": "anthropic",
                "cjb_v1": "anthropic",
                "cjb_flash": "anthropic",
            }
            api_type = (
                parts[7].strip()
                if len(parts) > 7 and parts[7].strip()
                else os.getenv(f"{env_prefix}_API_TYPE", _PROVIDER_API_TYPES.get(provider, "openai"))
            )

            self._models[name] = ModelConfig(
                name=name,
                provider=provider,
                model_id=model_id,
                cost_ratio=cost,
                capabilities=[c.strip() for c in caps if c.strip()],
                max_tokens=max_tok,
                max_output_tokens=max_output,
                base_url=base_url,
                api_key=api_key,
                api_type=api_type,
            )

    def _load_single_model(self, missing_keys: list[str] | None = None) -> None:
        """向后兼容：从 DEEPSEEK_MODEL 构建单模型。"""
        if missing_keys is None:
            missing_keys = []
        model = os.getenv("DEEPSEEK_MODEL", "") or os.getenv("LLM_MODEL", "")
        key = os.getenv("DEEPSEEK_API_KEY", "") or os.getenv("OPENAI_API_KEY", "")
        base = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        if model and key:
            self._models[model] = ModelConfig(
                name=model,
                provider="deepseek",
                model_id=model,
                base_url=base,
                api_key=key,
            )
        elif model and not key:
            missing_keys.append("DEEPSEEK_API_KEY (或 OPENAI_API_KEY)")
        elif not model and key:
            missing_keys.append("DEEPSEEK_MODEL (或 LLM_MODEL)")

    # ── 查询 API ────────────────────────────────────────────────────────

    def get(self, name: str) -> Optional[ModelConfig]:
        """按名称获取模型配置。"""
        return self._models.get(name)

    def get_default(self) -> ModelConfig:
        """获取默认模型配置。"""
        return self._models[self._default]

    def list_all(self, enabled_only: bool = True) -> List[ModelConfig]:
        """列出所有模型，按 cost_ratio 升序排列。"""
        models = list(self._models.values())
        if enabled_only:
            models = [m for m in models if m.enabled]
        return sorted(models, key=lambda m: m.cost_ratio)

    def list_enabled(self) -> List[ModelConfig]:
        """列出所有启用模型。"""
        return self.list_all(enabled_only=True)

    def list_names(self) -> List[str]:
        """列出所有启用的模型名称。"""
        return [m.name for m in self.list_all()]

    def validate(self, name: str) -> bool:
        """检查模型名是否有效且已启用。"""
        m = self._models.get(name)
        return m is not None and m.enabled

    def reload(self) -> None:
        """热加载模型配置（无需重启）。"""
        self._models.clear()
        self._load()

    # ── 自定义模型（R-MOD-09）───────────────────────────────────────────

    def register_temporary(self, custom_model: dict) -> ModelConfig:
        """临时注册自定义模型（不持久化，服务重启后消失）。"""
        name = custom_model.get("name", "custom-model")
        config = ModelConfig(
            name=name,
            provider=custom_model.get("provider", "custom"),
            model_id=custom_model.get("model_id", ""),
            capabilities=custom_model.get("capabilities") or ["chat"],
            max_tokens=int(custom_model.get("max_tokens") or custom_model.get("context_window") or 4096),
            max_output_tokens=(
                int(custom_model["max_output_tokens"])
                if custom_model.get("max_output_tokens")
                else None
            ),
            base_url=custom_model.get("base_url", ""),
            api_key=custom_model.get("api_key", ""),
            tags=["custom"],
        )
        self._models[name] = config
        logger.info("临时注册自定义模型: %s", name)
        return config

    # ── 熔断状态（Phase D-2）────────────────────────────────────────────

    def is_circuit_open(self, name: str) -> bool:
        """检查模型是否处于熔断状态。"""
        until = self._circuit_open.get(name, 0.0)
        return time.monotonic() < until

    def get_health(self, name: str) -> dict:
        """返回模型健康状态快照（不包含密钥）。"""
        return {
            "model": name,
            "circuit_open": self.is_circuit_open(name),
            "failure_count": self._failure_counts.get(name, 0),
            "circuit_until": self._circuit_open.get(name, 0.0),
        }

    def health_snapshot(self) -> Dict[str, dict]:
        """返回全部模型健康状态快照。"""
        return {name: self.get_health(name) for name in self._models}

    def record_failure(self, name: str, error: str) -> None:
        """记录一次失败，连续 3 次失败后熔断 60s。"""
        count = self._failure_counts.get(name, 0) + 1
        self._failure_counts[name] = count
        if count >= 3:
            self._circuit_open[name] = time.monotonic() + 60.0
            logger.warning("模型 %s 连续失败 %d 次，熔断 60s", name, count)

    def record_success(self, name: str) -> None:
        """成功调用时重置失败计数。"""
        self._failure_counts[name] = 0
        self._circuit_open.pop(name, None)
