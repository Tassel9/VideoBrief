"""Automatic LLM model routing for DocFlow.

The router is intentionally deterministic: it extracts cheap request features,
filters models by hard capabilities, scores candidates, and returns an
explainable decision object. It does not call an LLM.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from agents.output_budget import answer_mode_output_tokens


VALID_POLICIES = {"balanced", "fast", "cheap", "quality"}


POLICY_WEIGHTS: Dict[str, Dict[str, float]] = {
    "balanced": {"quality": 0.35, "cost": 0.25, "latency": 0.20, "health": 0.15, "context": 0.05},
    "fast": {"quality": 0.20, "cost": 0.20, "latency": 0.40, "health": 0.15, "context": 0.05},
    "cheap": {"quality": 0.20, "cost": 0.45, "latency": 0.15, "health": 0.15, "context": 0.05},
    "quality": {"quality": 0.55, "cost": 0.10, "latency": 0.10, "health": 0.15, "context": 0.10},
}


@dataclass
class ModelRouteMetadata:
    context_window: int
    max_output_tokens: Optional[int] = None
    capabilities: Set[str] = field(default_factory=set)
    quality_tier: str = "balanced"
    latency_tier: str = "normal"
    cost_basis: str = "relative_cost_ratio"


@dataclass
class AutoRouteFeatures:
    intent: Optional[str] = None
    intent_source: str = "heuristic"
    prompt_tokens: int = 0
    context_tokens: int = 0
    expected_output_tokens: int = 4096
    output_budget_source: str = "answer_mode:standard"
    tool_mode: str = "none"  # none | preload | function_calling
    required_capabilities: Set[str] = field(default_factory=set)
    output_format: str = "text"
    has_multimodal: bool = False
    policy: str = "balanced"

    @property
    def total_estimated_tokens(self) -> int:
        return self.prompt_tokens + self.context_tokens + self.expected_output_tokens


@dataclass
class AutoRouteDecision:
    model_name: str
    fallback_chain: List[str]
    reason_codes: List[str]
    policy: str
    estimated_prompt_tokens: int
    estimated_output_tokens: int
    estimated_cost: float
    cost_basis: str
    confidence: float
    candidates: List[Dict[str, Any]] = field(default_factory=list)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "model_name": self.model_name,
            "fallback_chain": list(self.fallback_chain),
            "reason_codes": list(self.reason_codes),
            "policy": self.policy,
            "estimated_prompt_tokens": self.estimated_prompt_tokens,
            "estimated_output_tokens": self.estimated_output_tokens,
            "estimated_cost": self.estimated_cost,
            "cost_basis": self.cost_basis,
            "confidence": self.confidence,
        }


class AutoModelRouter:
    """Deterministic model router used when ``auto_mode`` is enabled."""

    _REVIEW_KEYWORDS = (
        "审校", "审核", "审查", "纠错", "错别字", "病句", "风险", "合同",
        "专利", "合规", "制度", "验收", "不一致", "润色",
    )
    _TECHNICAL_KEYWORDS = (
        "接口", "api", "字段", "部署", "配置", "error", "错误", "代码",
        "架构", "技术", "函数", "模块", "日志", "bug",
        "interface", "config", "configuration", "deploy", "architecture", "analysis",
    )
    _SIMPLE_KEYWORDS = ("你好", "hello", "hi", "嗨", "早上好", "谢谢", "在吗")

    def __init__(self, model_registry: Optional[Any] = None):
        self._registry = model_registry

    def select(
        self,
        req: Any,
        models: List[Any],
        *,
        policy: Optional[str] = None,
        budget_remaining: Optional[float] = None,
    ) -> AutoRouteDecision:
        """Select a model and return an explainable route decision."""
        enabled_models = [m for m in models if getattr(m, "enabled", True)]
        if not enabled_models:
            raise ValueError("无可用模型")

        features = self.build_features(req, policy=policy)
        reason_codes = self._reason_codes(features)

        candidates = [
            self._score_model(model, features, budget_remaining=budget_remaining)
            for model in enabled_models
        ]
        candidates = [c for c in candidates if c["eligible"]]

        if not candidates:
            # If health alone excluded every model, allow unhealthy candidates as
            # last resort; hard capability/context failures still stay excluded.
            candidates = [
                self._score_model(model, features, ignore_health=True, budget_remaining=budget_remaining)
                for model in enabled_models
            ]
            candidates = [c for c in candidates if c["eligible"]]
            if candidates:
                reason_codes.append("health:all_unhealthy")

        if not candidates:
            raise ValueError("没有模型满足当前请求的能力、上下文或预算约束")

        candidates.sort(key=lambda c: c["score"], reverse=True)
        selected = candidates[0]
        fallback_chain = self._build_fallback_chain(selected["model_name"], candidates)
        confidence = self._confidence(candidates)

        return AutoRouteDecision(
            model_name=selected["model_name"],
            fallback_chain=fallback_chain,
            reason_codes=reason_codes + selected["reason_codes"],
            policy=features.policy,
            estimated_prompt_tokens=features.prompt_tokens + features.context_tokens,
            estimated_output_tokens=features.expected_output_tokens,
            estimated_cost=round(float(selected["estimated_cost"]), 6),
            cost_basis=selected["cost_basis"],
            confidence=confidence,
            candidates=[
                {
                    "model": c["model_name"],
                    "score": round(c["score"], 4),
                    "eligible": c["eligible"],
                    "reason_codes": c["reason_codes"],
                }
                for c in candidates
            ],
        )

    def build_features(self, req: Any, *, policy: Optional[str] = None) -> AutoRouteFeatures:
        resolved_policy = self._resolve_policy(policy)
        message = str(getattr(req, "message", "") or "")
        context = str(getattr(req, "context", "") or "")
        intent = self._intent_from_request(req, message)
        output_format = self._output_format(message)
        answer_mode = getattr(req, "answer_mode", None)
        expected_output_tokens = self._expected_output_tokens(answer_mode)
        tool_mode = self._tool_mode(req, context)
        required_capabilities: Set[str] = set()
        has_multimodal = bool(getattr(req, "has_multimodal", False))
        if has_multimodal:
            required_capabilities.add("vision")
        if tool_mode == "function_calling":
            required_capabilities.add("function_calling")

        return AutoRouteFeatures(
            intent=intent,
            intent_source="request" if getattr(req, "intent", None) else "heuristic",
            prompt_tokens=self._estimate_tokens(message),
            context_tokens=self._estimate_tokens(context),
            expected_output_tokens=expected_output_tokens,
            output_budget_source=f"answer_mode:{answer_mode or 'standard'}",
            tool_mode=tool_mode,
            required_capabilities=required_capabilities,
            output_format=output_format,
            has_multimodal=has_multimodal,
            policy=resolved_policy,
        )

    def _score_model(
        self,
        model: Any,
        features: AutoRouteFeatures,
        *,
        ignore_health: bool = False,
        budget_remaining: Optional[float] = None,
    ) -> Dict[str, Any]:
        meta = self._metadata(model)
        model_name = getattr(model, "name", "")
        caps = meta.capabilities
        hard_failures: List[str] = []

        missing = features.required_capabilities - caps
        if missing:
            hard_failures.append("capability:missing")

        prompt_context_tokens = features.prompt_tokens + features.context_tokens
        if prompt_context_tokens > int(meta.context_window * 0.75):
            hard_failures.append("context:insufficient")

        if meta.max_output_tokens is not None and features.expected_output_tokens > meta.max_output_tokens:
            hard_failures.append("output:model_limit")

        estimated_cost = self._estimate_cost(model, features)
        if budget_remaining is not None and estimated_cost > budget_remaining:
            hard_failures.append("budget:exceeded")

        health_score = self._health_score(model_name)
        if not ignore_health and health_score <= 0:
            hard_failures.append("health:circuit_open")

        eligible = not hard_failures
        cost_score = self._cost_score(getattr(model, "cost_ratio", 1.0))
        latency_score = self._latency_score(meta.latency_tier)
        quality_score = self._quality_score(model, meta, features)
        context_score = self._context_score(meta.context_window, prompt_context_tokens)
        weights = POLICY_WEIGHTS[features.policy]
        score = (
            quality_score * weights["quality"]
            + cost_score * weights["cost"]
            + latency_score * weights["latency"]
            + health_score * weights["health"]
            + context_score * weights["context"]
        )

        reason_codes = []
        if "function_calling" in caps and features.tool_mode == "function_calling":
            reason_codes.append("capability:function_calling")
        if features.context_tokens >= 8000 and context_score > 0:
            reason_codes.append("context:fits")
        if meta.max_output_tokens is None:
            reason_codes.append("output_limit:unknown")
        if hard_failures:
            reason_codes.extend(hard_failures)

        return {
            "model_name": model_name,
            "score": score if eligible else -1.0,
            "eligible": eligible,
            "estimated_cost": estimated_cost,
            "cost_basis": meta.cost_basis,
            "reason_codes": reason_codes,
        }

    def _metadata(self, model: Any) -> ModelRouteMetadata:
        caps = set(getattr(model, "capabilities", None) or ["chat"])
        name = str(getattr(model, "name", "") or "").lower()
        provider = str(getattr(model, "provider", "") or "").lower()
        cost_ratio = float(getattr(model, "cost_ratio", 1.0) or 1.0)
        tags = {str(t).lower() for t in (getattr(model, "tags", None) or [])}

        if "fast" in tags or cost_ratio <= 0.15:
            latency_tier = "fast"
        elif "slow" in tags or cost_ratio >= 1.0:
            latency_tier = "slow"
        else:
            latency_tier = "normal"

        if "pro" in name or "reason" in name or provider == "glm":
            quality_tier = "strong"
        elif cost_ratio <= 0.10 or "flash" in name or "turbo" in name:
            quality_tier = "economy"
        else:
            quality_tier = "balanced"

        return ModelRouteMetadata(
            context_window=int(getattr(model, "max_tokens", 4096) or 4096),
            max_output_tokens=getattr(model, "max_output_tokens", None),
            capabilities=caps,
            quality_tier=quality_tier,
            latency_tier=latency_tier,
            cost_basis="relative_cost_ratio",
        )

    def _build_fallback_chain(self, selected: str, candidates: List[Dict[str, Any]]) -> List[str]:
        chain: List[str] = []
        for candidate in candidates:
            name = candidate["model_name"]
            if name != selected and name not in chain:
                chain.append(name)
        return chain[:4]

    def _intent_from_request(self, req: Any, message: str) -> str:
        intent = getattr(req, "intent", None)
        if intent is not None:
            return getattr(intent, "value", str(intent))

        text = message.lower()
        if any(word in text for word in self._SIMPLE_KEYWORDS) and len(message.strip()) <= 20:
            return "simple"
        if any(word in text for word in self._TECHNICAL_KEYWORDS):
            return "technical"
        if any(word in text for word in self._REVIEW_KEYWORDS):
            return "review"
        if "?" in text or "？" in text or "什么" in text or "怎么" in text:
            return "query"
        return "other"

    @staticmethod
    def _output_format(message: str) -> str:
        text = message.lower()
        if "json" in text:
            return "json"
        if "表格" in text or "table" in text:
            return "table"
        if "报告" in text or "审校" in text or "分析" in text:
            return "report"
        return "text"

    @staticmethod
    def _tool_mode(req: Any, context: str) -> str:
        if bool(getattr(req, "requires_function_calling", False)):
            return "function_calling"
        if bool(getattr(req, "web_search_enabled", False)):
            return "preload"
        if "工具检索结果" in context or "web_search" in context or "doc_search" in context:
            return "preload"
        return "none"

    @staticmethod
    def _expected_output_tokens(answer_mode: Optional[str]) -> int:
        return answer_mode_output_tokens(answer_mode)

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        if not text:
            return 0
        # Conservative mixed Chinese/English estimate.
        return max(1, len(text) // 2)

    @staticmethod
    def _estimate_cost(model: Any, features: AutoRouteFeatures) -> float:
        total_tokens = features.prompt_tokens + features.context_tokens + features.expected_output_tokens
        return total_tokens / 1_000_000 * float(getattr(model, "cost_ratio", 1.0) or 1.0)

    @staticmethod
    def _cost_score(cost_ratio: float) -> float:
        return 1.0 / (1.0 + max(cost_ratio, 0.0))

    @staticmethod
    def _latency_score(tier: str) -> float:
        return {"fast": 1.0, "normal": 0.7, "slow": 0.35}.get(tier, 0.7)

    def _quality_score(self, model: Any, meta: ModelRouteMetadata, features: AutoRouteFeatures) -> float:
        base = {"economy": 0.45, "balanced": 0.70, "strong": 0.95}.get(meta.quality_tier, 0.7)
        if features.intent in {"review", "technical"}:
            return base
        if features.intent == "simple":
            return 1.0 if meta.quality_tier == "economy" else max(0.45, base - 0.25)
        if features.output_format in {"json", "report"} and meta.quality_tier == "strong":
            return min(1.0, base + 0.05)
        return base

    @staticmethod
    def _context_score(context_window: int, total_tokens: int) -> float:
        if context_window <= 0:
            return 0.0
        ratio = max(total_tokens, 1) / context_window
        if ratio > 0.75:
            return 0.0
        if ratio < 0.15:
            return 0.65
        return min(1.0, 1.0 - ratio)

    def _health_score(self, model_name: str) -> float:
        if self._registry is None:
            return 1.0
        try:
            if self._registry.is_circuit_open(model_name):
                return 0.0
        except Exception:
            return 1.0
        return 1.0

    @staticmethod
    def _resolve_policy(policy: Optional[str]) -> str:
        raw = (policy or os.getenv("AUTO_ROUTE_POLICY") or "balanced").lower().strip()
        return raw if raw in VALID_POLICIES else "balanced"

    @staticmethod
    def _reason_codes(features: AutoRouteFeatures) -> List[str]:
        codes = [f"policy:{features.policy}"]
        if features.intent in {"simple", "review", "technical"}:
            codes.append(f"intent:{features.intent}")
        if features.context_tokens >= 8000:
            codes.append("context:long")
        if features.tool_mode == "preload":
            codes.append("tools:preload")
        elif features.tool_mode == "function_calling":
            codes.append("tools:function_calling")
        if features.output_format != "text":
            codes.append(f"format:{features.output_format}")
        if features.output_budget_source:
            mode = features.output_budget_source.split(":", 1)[-1]
            codes.append(f"output:{mode}")
        if features.output_format == "report" or features.expected_output_tokens >= 8192:
            codes.append("output:long_form")
        return codes

    @staticmethod
    def _confidence(candidates: List[Dict[str, Any]]) -> float:
        if len(candidates) <= 1:
            return 1.0
        best = float(candidates[0]["score"])
        second = float(candidates[1]["score"])
        return round(max(0.0, min(1.0, 0.55 + (best - second))), 2)
