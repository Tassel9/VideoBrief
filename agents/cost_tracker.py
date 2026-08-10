# agents/cost_tracker.py — LLM Token 成本追踪与预算控制（R-MA08）
"""
CostTracker — 追踪每次 LLM 调用的 Token 消耗和成本。

多 Agent 链路使单次请求 LLM 调用次数倍增（Router + Supervisor + N×Agent + Critic + 修订），
需要追踪每次调用的 Token 消耗以控制运营成本。

超限处理约定：
  - 单请求 Token 超限：停止后续 LLM 调用，返回部分结果 + partial_result=true
  - 日预算告警：记录 WARNING 日志，不中断当前请求（仅告警）
"""
import logging
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


# ── 数据结构 ──────────────────────────────────────────────────────────────────

@dataclass
class LLMCallRecord:
    """单次 LLM 调用的 Token 记录。"""
    step: str               # "router" | "supervisor" | "agent:technical" | "critic" | ...
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    estimated_cost: float   # 按模型单价计算（USD）


@dataclass
class RequestCost:
    """单次请求的完整成本。"""
    request_id: str
    calls: List[LLMCallRecord] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return sum(c.prompt_tokens + c.completion_tokens for c in self.calls)

    @property
    def total_cost(self) -> float:
        return sum(c.estimated_cost for c in self.calls)

    @property
    def total_latency_ms(self) -> float:
        return sum(c.latency_ms for c in self.calls)

    def to_dict(self) -> dict:
        return {
            "request_id": self.request_id,
            "total_tokens": self.total_tokens,
            "total_cost": round(self.total_cost, 6),
            "total_latency_ms": round(self.total_latency_ms, 1),
            "call_count": len(self.calls),
            "calls": [
                {
                    "step": c.step,
                    "model": c.model,
                    "prompt_tokens": c.prompt_tokens,
                    "completion_tokens": c.completion_tokens,
                    "latency_ms": round(c.latency_ms, 1),
                    "estimated_cost": round(c.estimated_cost, 6),
                }
                for c in self.calls
            ],
        }


class TokenLimitExceededError(Exception):
    """单请求 Token 超限异常。"""
    pass


# ── CostTracker ───────────────────────────────────────────────────────────────

class CostTracker:
    """LLM 调用成本追踪器。"""

    # 模型单价（USD / 1M tokens）
    MODEL_PRICES: Dict[str, dict] = {
        "deepseek-v4-flash":  {"prompt": 0.14, "completion": 0.28},
        "deepseek-v4-pro":    {"prompt": 1.10, "completion": 4.40},
        "deepseek-chat":      {"prompt": 0.14, "completion": 0.28},
        "deepseek-reasoner":  {"prompt": 0.55, "completion": 2.19},
        "qwen-turbo":         {"prompt": 0.30, "completion": 0.60},
        "qwen-plus":          {"prompt": 0.80, "completion": 2.00},
        "qwen-max":           {"prompt": 2.40, "completion": 9.60},
        "gpt-4o":             {"prompt": 2.50, "completion": 10.00},
        "gpt-4o-mini":        {"prompt": 0.15, "completion": 0.60},
        # 未知模型默认
        "__default__":        {"prompt": 0.50, "completion": 1.00},
    }

    def __init__(
        self,
        max_tokens_per_request: int = 32768,
        daily_budget_alert: float = 50.0,
    ):
        self.max_tokens_per_request = max_tokens_per_request
        self.daily_budget_alert = daily_budget_alert
        self._daily_total: float = 0.0
        self._daily_tokens: int = 0
        self._request_count: int = 0

    def record(
        self,
        step: str,
        model: str,
        usage: dict,
        latency_ms: float,
    ) -> LLMCallRecord:
        """记录一次 LLM 调用。

        Args:
            step: 调用来源标识（如 "router", "critic", "agent:general"）
            model: 模型名称
            usage: {"prompt_tokens": N, "completion_tokens": M}
            latency_ms: 调用延迟（毫秒）

        Returns:
            LLMCallRecord: 本次调用记录
        """
        prices = self.MODEL_PRICES.get(model, self.MODEL_PRICES["__default__"])
        prompt_tokens = usage.get("prompt_tokens", usage.get("input_tokens", 0))
        completion_tokens = usage.get("completion_tokens", usage.get("output_tokens", 0))

        cost = (
            prompt_tokens / 1_000_000 * prices["prompt"]
            + completion_tokens / 1_000_000 * prices["completion"]
        )

        self._daily_total += cost
        self._daily_tokens += prompt_tokens + completion_tokens
        self._request_count += 1

        if self._daily_total > self.daily_budget_alert:
            logger.warning(
                f"日预算告警: 当前 ${self._daily_total:.2f} > "
                f"阈值 ${self.daily_budget_alert} (tokens={self._daily_tokens})"
            )

        return LLMCallRecord(
            step=step,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            estimated_cost=round(cost, 6),
        )

    def check_limit(self, current_tokens: int) -> None:
        """检查是否超过单请求 Token 上限。

        Raises:
            TokenLimitExceededError: 如果超过上限
        """
        if current_tokens > self.max_tokens_per_request:
            raise TokenLimitExceededError(
                f"请求 Token 超限: {current_tokens} > {self.max_tokens_per_request} "
                f"(日累计: ${self._daily_total:.4f})"
            )

    def get_daily_stats(self) -> dict:
        """获取当日成本统计。"""
        return {
            "daily_total_cost": round(self._daily_total, 4),
            "daily_total_tokens": self._daily_tokens,
            "request_count": self._request_count,
            "avg_cost_per_request": (
                round(self._daily_total / self._request_count, 6)
                if self._request_count else 0.0
            ),
            "budget_alert_threshold": self.daily_budget_alert,
            "budget_exceeded": self._daily_total > self.daily_budget_alert,
        }

    def reset_daily(self) -> None:
        """重置当日统计（通常由定时任务在午夜调用）。"""
        logger.info(
            f"重置当日成本统计: 昨日 ${self._daily_total:.4f}, "
            f"{self._daily_tokens} tokens, {self._request_count} 次请求"
        )
        self._daily_total = 0.0
        self._daily_tokens = 0
        self._request_count = 0
