"""LLM Provider 故障切换（R-EH02）

主 Provider 不可用时自动切换到备用 Provider，含熔断探测和自动恢复。
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.llm_client import AsyncLLMMessages, LLMResponse

logger = logging.getLogger(__name__)


@dataclass
class ProviderConfig:
    """单个 LLM Provider 配置。"""
    name: str                               # "deepseek" | "qwen" | "anthropic"
    api_key: str
    base_url: str
    models: List[str] = field(default_factory=list)
    priority: int = 0                       # 越小越优先
    api_type: str = "openai"                # "openai" | "anthropic"（R-ANT-04）


@dataclass
class _ProviderState:
    """Provider 内部状态追踪。"""
    config: ProviderConfig
    failures: int = 0
    last_failure_time: float = 0.0
    circuit_open_until: float = 0.0         # 熔断截止时间（epoch）

    @property
    def is_open(self) -> bool:
        return time.monotonic() < self.circuit_open_until


class LLMProviderRouter:
    """多 Provider 路由器。

    自动选择优先级最高的健康 Provider 发起调用：
    - 主 Provider 连续失败 3 次后熔断 60s
    - 60s 后进入 HALF_OPEN 探测
    - 探测成功则恢复，失败则重新熔断
    """

    _CIRCUIT_BREAK_THRESHOLD = 3
    _CIRCUIT_COOLDOWN_SECONDS = 60

    def __init__(
        self,
        providers: List[ProviderConfig],
        model_map: Optional[Dict[str, Dict[str, str]]] = None,
    ):
        if not providers:
            raise ValueError("至少需要一个 Provider")
        self._providers = sorted(providers, key=lambda p: p.priority)
        self._model_map = model_map or {}
        self._states: Dict[str, _ProviderState] = {
            p.name: _ProviderState(config=p) for p in self._providers
        }
        self._messages_cache: Dict[str, AsyncLLMMessages] = {}

    def _get_messages(self, config: ProviderConfig) -> AsyncLLMMessages:
        if config.name not in self._messages_cache:
            self._messages_cache[config.name] = AsyncLLMMessages(
                api_key=config.api_key,
                base_url=config.base_url,
                timeout_s=60.0,
                api_type=getattr(config, "api_type", "openai"),
            )
        return self._messages_cache[config.name]

    def _map_model(self, provider_name: str, model: str) -> str:
        return self._model_map.get(model, {}).get(provider_name, model)

    async def create(
        self,
        *,
        model: str,
        messages: List[Dict[str, str]],
        max_tokens: Optional[int] = None,
        system: Optional[str] = None,
        temperature: Optional[float] = None,
        max_retries: int = 3,
        **extra: Any,
    ) -> LLMResponse:
        """自动选择健康 Provider 发起 LLM 调用。

        遍历 Provider 列表（按 priority 升序），跳过已熔断的 Provider。
        失败时自动切换下一个 Provider。
        """
        last_error: Optional[Exception] = None

        for config in self._providers:
            state = self._states[config.name]

            # 跳过熔断中的 Provider
            if state.is_open:
                remaining = state.circuit_open_until - time.monotonic()
                logger.debug("Provider %s 熔断中，剩余 %.1fs，跳过", config.name, remaining)
                continue

            mapped_model = self._map_model(config.name, model)
            logger.debug("使用 Provider %s, model=%s", config.name, mapped_model)

            try:
                messages_client = self._get_messages(config)
                result = await messages_client.create(
                    model=mapped_model,
                    messages=messages,
                    max_tokens=max_tokens,
                    system=system,
                    temperature=temperature,
                    max_retries=max_retries,
                    **extra,
                )
                # 成功：重置失败计数
                state.failures = 0
                return result

            except Exception as ex:
                last_error = ex
                state.failures += 1
                state.last_failure_time = time.monotonic()

                if state.failures >= self._CIRCUIT_BREAK_THRESHOLD:
                    state.circuit_open_until = (
                        time.monotonic() + self._CIRCUIT_COOLDOWN_SECONDS
                    )
                    logger.warning(
                        "Provider %s 连续失败 %s 次，熔断 %ss",
                        config.name, state.failures, self._CIRCUIT_COOLDOWN_SECONDS,
                    )
                else:
                    logger.warning(
                        "Provider %s 调用失败（%s/%s）: %s",
                        config.name, state.failures, self._CIRCUIT_BREAK_THRESHOLD, ex,
                    )

        # 所有 Provider 均失败
        raise RuntimeError(
            f"所有 LLM Provider 均不可用，最后错误: {last_error}"
        ) from last_error

    def provider_status(self) -> Dict[str, Dict[str, Any]]:
        """返回各 Provider 的当前状态（供监控使用）。"""
        return {
            name: {
                "priority": state.config.priority,
                "failures": state.failures,
                "circuit_open": state.is_open,
                "last_failure_time": state.last_failure_time,
            }
            for name, state in self._states.items()
        }

    @classmethod
    def from_model_registry(cls, registry: Any) -> Optional["LLMProviderRouter"]:
        """从 ModelRegistry 构建多 Provider 路由器。

        按 provider 分组所有已启用的模型，为每个 provider 创建一个
        ProviderConfig，并自动生成跨 provider 的 model_map。

        若只有一个 provider，返回 None（无需路由）。
        """
        try:
            models = registry.list_all()
        except Exception:
            return None
        if len(models) <= 1:
            return None

        # 按 provider 分组
        by_provider: Dict[str, Dict[str, Any]] = {}
        for model in models:
            if not getattr(model, "enabled", True):
                continue
            provider = getattr(model, "provider", "")
            if not provider or not getattr(model, "api_key", ""):
                continue
            if provider not in by_provider:
                by_provider[provider] = {
                    "api_key": getattr(model, "api_key", ""),
                    "base_url": getattr(model, "base_url", ""),
                    "models": [],
                }
            by_provider[provider]["models"].append(getattr(model, "model_id", model.name))

        if len(by_provider) <= 1:
            return None

        # 构建 ProviderConfig 列表（按 .env 中的已有 provider 排优先级）
        provider_priority = {
            "deepseek": 0,
            "qwen": 1,
            "glm": 2,
            "openai": 3,
            "moonshot": 4,
            "anthropic": 5,
            "cjb_v1": 6,
            "cjb_flash": 7,
            "cjb": 8,
        }
        providers: List[ProviderConfig] = []
        model_map: Dict[str, Dict[str, str]] = {}

        for name, info in by_provider.items():
            # R-ANT-04: 从已分组模型中获取 api_type
            provider_api_type = "openai"
            for model in models:
                if getattr(model, "provider", "") == name:
                    provider_api_type = getattr(model, "api_type", "openai")
                    break
            providers.append(ProviderConfig(
                name=name,
                api_key=info["api_key"],
                base_url=info["base_url"],
                models=info["models"],
                priority=provider_priority.get(name, 99),
                api_type=provider_api_type,
            ))

        # 构建 model_map：模型名 → {provider: mapped_model_id}
        for model in models:
            if not getattr(model, "enabled", True):
                continue
            model_name = getattr(model, "name", "")
            if not model_name:
                continue
            if model_name not in model_map:
                model_map[model_name] = {}
            provider = getattr(model, "provider", "")
            if provider:
                model_map[model_name][provider] = getattr(model, "model_id", model_name)

        logger.info(
            "LLMProviderRouter: %d providers loaded — %s",
            len(providers),
            ", ".join(p.name for p in providers),
        )
        return cls(providers=providers, model_map=model_map)
