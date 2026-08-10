# agents/execution_router.py — 请求复杂度评估与执行策略路由（R-MA04）
"""
ExecutionRouter — 根据请求复杂度选择最优执行策略。

两级评估：
  Level 1（RuleEngine，零延迟）:
    - 消息长度 < 20 字符                     → DIRECT_TOOL
    - 命中 GREETING 集合                     → DIRECT_TOOL
    - 命中复杂关键词                          → PLAN_AND_SOLVE
    - 无法判定                               → 进入 Level 2

  Level 2（LLM 评估，~300ms）:
    - 0.0~0.3 → DIRECT_TOOL
    - 0.3~0.7 → BOUNDED_REACT
    - 0.7~1.0 → PLAN_AND_SOLVE

与 R-MA02 Supervisor 的关系（明确边界）：
  ExecutionRouter 是外层调度器，Supervisor 是 Plan-and-Solve 路径的内部实现。
  两者不互相替代，各司其职。
"""
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from core.llm_client import AsyncLLMClient
from agents.types import Strategy
from agents.coordination.config import CoordinationConfig
from agents.coordination.types import CoordinationMode

logger = logging.getLogger(__name__)

# ── 快速路径规则常量 ──────────────────────────────────────────────────────────

DIRECT_GREETINGS = {
    "你好", "hi", "hello", "您好", "嗨", "早上好", "晚上好", "下午好",
    "谢谢", "感谢", "再见", "拜拜", "bye", "ok", "好的",
}

COMPLEX_KEYWORDS = {
    "对比", "差异分析", "评估风险", "跨文档", "综合判断",
    "多个文档", "全面分析", "深度审查", "逐条检查",
    "先分析再", "同时检查", "既要", "又要", "并比较",
}

WRITE_RISK_KEYWORDS = {  # R-TG03: 高风险动词，触发路由升级
    "生成文档", "导出", "发送", "提交", "审批", "发布",
    "写入", "保存", "修改文档", "删除",
}

# ── 路由结果数据结构 ──────────────────────────────────────────────────────────

@dataclass
class RouteDecision:
    strategy: Strategy
    source: str            # "rule:greeting" | "rule:short" | "rule:complex" | "llm:score"
    complexity_score: float = 0.0
    reason: str = ""
    prompt_trace: Dict[str, str] = field(default_factory=dict)
    candidate_strategies: tuple[Strategy, ...] = ()
    collaboration_benefit_reason: str = ""
    required_capabilities: tuple[str, ...] = ()
    estimated_cost: str = "unknown"
    estimated_latency: str = "unknown"
    estimated_risk: str = "unknown"
    fallback_strategy: Strategy | None = None
    shadow_strategy: Strategy | None = None
    coordination_mode: str = "disabled"


# ── ExecutionRouter ───────────────────────────────────────────────────────────

class ExecutionRouter:
    """请求复杂度评估与执行策略路由器。"""

    # 复杂度评估 prompt（PromptRegistry 不可用时回退）
    COMPLEXITY_PROMPT = """评估以下文档处理请求的复杂度（0-1）：
- 0.0: 简单事实查询，一句话可回答
- 0.2: 需要基本检索，但无需分析
- 0.5: 需要检索和分析，但步骤清晰
- 0.7: 需要多步推理或跨文档对比
- 1.0: 需要多 Agent 协作、专业判断或复杂推理

仅返回一个 0-1 之间的数字。请求: {message}"""

    def __init__(
        self,
        client: Optional[AsyncLLMClient] = None,
        model: str = "deepseek-v4-flash",
        *,
        prompt_registry: Optional[Any] = None,
        prompt_version: Optional[str] = None,
        coordination_config: Optional[CoordinationConfig] = None,
    ):
        self._client = client
        self._model = model
        self._llm_enabled = client is not None
        self._prompt_registry = prompt_registry
        self._prompt_version = prompt_version
        self._prompt_selection: Optional[Any] = None
        self._complexity_prompt = self.COMPLEXITY_PROMPT
        self._system_prompt = "你是一个请求复杂度评估器。只输出一个 0 到 1 之间的数字。"
        self._coordination_config = coordination_config or CoordinationConfig.from_env()
        self._load_registered_prompt()

    def set_prompt_registry(self, prompt_registry: Any, version: Optional[str] = None) -> None:
        """运行时注入 PromptRegistry，并刷新复杂度评估 prompt。"""
        self._prompt_registry = prompt_registry
        if version is not None:
            self._prompt_version = version
        self._load_registered_prompt()

    def _load_registered_prompt(self) -> None:
        if self._prompt_registry is None:
            return
        try:
            selection = self._prompt_registry.resolve("router", self._prompt_version)
        except Exception as ex:
            logger.warning("Router prompt registry load failed, using builtin prompt: %s", ex)
            return
        if selection.template:
            self._prompt_selection = selection
            self._complexity_prompt = selection.template

    def prompt_trace(self) -> Dict[str, str]:
        if self._prompt_selection is not None and hasattr(self._prompt_selection, "to_trace"):
            return self._prompt_selection.to_trace()
        return {
            "name": "router",
            "version": "code",
            "requested_version": self._prompt_version or "code",
            "source": "execution_router_class",
            "date": "",
            "changelog": "",
            "git_sha": "",
        }

    # ── 主入口 ────────────────────────────────────────────────────────────

    async def route(self, message: str, *, routing_key: str = "") -> RouteDecision:
        """评估请求复杂度并返回执行策略。

        两级评估：Level 1 规则引擎 → Level 2 LLM（仅在规则无法判定时）。
        """
        # Level 1: 规则引擎（零延迟）
        rule_result = self._rule_based_assess(message)
        if rule_result is not None:
            return self._apply_coordination_mode(rule_result, message, routing_key=routing_key)

        # Level 2: LLM 评估（仅当 LLM client 可用时）
        if self._llm_enabled and self._client:
            try:
                score = await self._assess_complexity(message)
                return self._apply_coordination_mode(
                    self._score_to_decision(score, prompt_trace=self.prompt_trace()),
                    message,
                    routing_key=routing_key,
                )
            except Exception as ex:
                logger.warning(f"LLM 复杂度评估失败，回退到 boundedReAct: {ex}")

        # 默认：走 ReAct
        return self._apply_coordination_mode(RouteDecision(
            strategy=Strategy.BOUNDED_REACT,
            source="fallback:default",
            reason="LLM 评估不可用，默认使用 boundedReAct",
        ), message, routing_key=routing_key)

    def _apply_coordination_mode(
        self,
        decision: RouteDecision,
        message: str,
        *,
        routing_key: str,
    ) -> RouteDecision:
        config = self._coordination_config
        decision.coordination_mode = config.mode.value
        decision.candidate_strategies = (decision.strategy,)
        if decision.strategy != Strategy.PLAN_AND_SOLVE:
            return decision
        decision.candidate_strategies = (Strategy.COLLABORATIVE, Strategy.PLAN_AND_SOLVE)
        decision.collaboration_benefit_reason = (
            "request benefits from independent capability-specific analysis and artifact-level review"
        )
        decision.required_capabilities = (
            "general_analysis",
            "technical_analysis",
            "quality_review",
        )
        decision.estimated_cost = "multi_agent"
        decision.estimated_latency = "parallelizable"
        decision.estimated_risk = "review_gated"
        decision.fallback_strategy = Strategy.PLAN_AND_SOLVE
        if config.mode == CoordinationMode.SHADOW:
            decision.shadow_strategy = Strategy.COLLABORATIVE
            return decision
        selected = config.mode == CoordinationMode.ENFORCE or config.selected_for_request(
            routing_key or message
        )
        if selected:
            decision.strategy = Strategy.COLLABORATIVE
            decision.source = f"coordination:{config.mode.value}:{decision.source}"
            decision.reason = decision.collaboration_benefit_reason
        return decision

    # ── Level 1: 规则引擎 ─────────────────────────────────────────────────

    def _rule_based_assess(self, message: str) -> Optional[RouteDecision]:
        """规则引擎快速评估。返回 None 表示需要进入 Level 2。"""
        msg = message.strip().lower()
        original = message.strip()

        # 超短消息 → 直接工具
        if len(msg) < 20:
            return RouteDecision(
                strategy=Strategy.DIRECT_TOOL,
                source="rule:short",
                reason=f"消息长度 {len(msg)} < 20",
            )

        # 命中 GREETING → 直接工具
        if any(g == msg or g in msg for g in DIRECT_GREETINGS):
            return RouteDecision(
                strategy=Strategy.DIRECT_TOOL,
                source="rule:greeting",
                reason="命中 GREETING 集合",
            )

        # R-TG03: 高风险动词检测 + 复杂关键词（风险优先，替代原 COMPLEX_KEYWORDS 单独检测）
        has_risk = any(kw in msg for kw in WRITE_RISK_KEYWORDS)
        has_complex = any(kw in msg for kw in COMPLEX_KEYWORDS)

        if has_risk and has_complex:
            return RouteDecision(
                strategy=Strategy.PLAN_AND_SOLVE,
                source="rule:risk+complex",
                reason="高风险动词+复杂请求，强制 Plan-and-Solve",
            )
        if has_risk:
            return RouteDecision(
                strategy=Strategy.BOUNDED_REACT,
                source="rule:risk",
                reason="命中高风险动词，至少走 ReAct",
            )

        # 命中复杂关键词 → Plan-and-Solve
        if has_complex:
            return RouteDecision(
                strategy=Strategy.PLAN_AND_SOLVE,
                source="rule:complex",
                reason="命中复杂关键词",
            )

        # 无法判定 → 进入 Level 2
        return None

    # ── Level 2: LLM 评估 ─────────────────────────────────────────────────

    async def _assess_complexity(self, message: str) -> float:
        """调用 LLM 评估请求复杂度，返回 0-1 分数。"""
        prompt = self._complexity_prompt.format(message=message)

        resp = await self._client.messages.create(
            model=self._model,
            max_tokens=10,
            system=self._system_prompt,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = resp.content[0].text.strip()

        # 从输出中提取数字
        try:
            score = float(raw)
            return max(0.0, min(1.0, score))
        except ValueError:
            # 尝试从文本中提取数字
            import re
            match = re.search(r'(\d+\.?\d*)', raw)
            if match:
                score = float(match.group(1))
                return max(0.0, min(1.0, score))

        logger.warning(f"无法解析 LLM 复杂度输出: {raw[:50]}，默认 0.5")
        return 0.5

    @staticmethod
    def _score_to_decision(score: float, prompt_trace: Optional[Dict[str, str]] = None) -> RouteDecision:
        """将复杂度分数映射到执行策略。"""
        trace = prompt_trace or {}
        if score < 0.3:
            return RouteDecision(
                strategy=Strategy.DIRECT_TOOL,
                source=f"llm:score={score:.2f}",
                complexity_score=score,
                reason="简单查询，直接工具调用",
                prompt_trace=trace,
            )
        elif score < 0.7:
            return RouteDecision(
                strategy=Strategy.BOUNDED_REACT,
                source=f"llm:score={score:.2f}",
                complexity_score=score,
                reason="中等复杂度，使用 boundedReAct",
                prompt_trace=trace,
            )
        else:
            return RouteDecision(
                strategy=Strategy.PLAN_AND_SOLVE,
                source=f"llm:score={score:.2f}",
                complexity_score=score,
                reason="高复杂度，使用 Plan-and-Solve",
                prompt_trace=trace,
            )
