# core/route_trace.py — 统一路由 Trace 数据结构（R-RF06）
"""
RouteTrace — 贯穿四层漏斗的标准化路由 Trace。

用法:
    trace = RouteTrace()
    trace.set_layer("intent", IntentLayerTrace(...))
    trace.set_layer("agent", AgentRouteTrace(...))
    trace.set_layer("complexity", ComplexityRouteTrace(...))
    trace.set_layer("skill", SkillSelectionTrace(...))
    trace.set_layer("model", ModelRouteTrace(...))

    # 挂载到 Request
    req.route_trace = trace
"""
from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass
class IntentLayerTrace:
    intent: str = ""
    confidence: float = 0.0
    scores: Dict[str, float] = field(default_factory=dict)
    source: str = ""  # "vote:weighted" | "vote:conflict_ambiguous" | "llm_only" | "pattern_only"
    latency_ms: float = 0.0
    conflict_detected: bool = False


@dataclass
class AgentRouteTrace:
    selected_agent: str = ""
    reason: str = ""  # "intent_map" | "keyword_override" | "fallback_default" | "urgency_override"
    fallback_from: Optional[str] = None
    collaboration_detected: list = field(default_factory=list)


@dataclass
class ComplexityRouteTrace:
    strategy: str = ""
    source: str = ""  # "rule:short" | "rule:greeting" | "rule:complex" | "llm:score" | "fallback:default"
    score: float = 0.0
    reason: str = ""


@dataclass
class SkillSelectionTrace:
    matched_scores: Dict[str, int] = field(default_factory=dict)
    auto_activated: Optional[str] = None
    llm_selected: Optional[str] = None
    diverged: bool = False


@dataclass
class ModelRouteTrace:
    used: str = ""
    fallback_chain: list = field(default_factory=list)
    errors: list = field(default_factory=list)


@dataclass
class RouteTrace:
    """统一路由 Trace，贯穿四层漏斗。"""
    intent_layer: IntentLayerTrace = field(default_factory=IntentLayerTrace)
    agent_route: AgentRouteTrace = field(default_factory=AgentRouteTrace)
    complexity_route: ComplexityRouteTrace = field(default_factory=ComplexityRouteTrace)
    skill_selection: SkillSelectionTrace = field(default_factory=SkillSelectionTrace)
    model_route: ModelRouteTrace = field(default_factory=ModelRouteTrace)

    def set_layer(self, key: str, data: Any) -> None:
        """R-RF06: 各层统一写入接口。

        key 映射:
          "intent"      → self.intent_layer
          "agent"       → self.agent_route
          "complexity"  → self.complexity_route
          "skill"       → self.skill_selection
          "model"       → self.model_route
        """
        mapping = {
            "intent": "intent_layer",
            "agent": "agent_route",
            "complexity": "complexity_route",
            "skill": "skill_selection",
            "model": "model_route",
        }
        attr = mapping.get(key)
        if attr and hasattr(self, attr):
            setattr(self, attr, data)

    def to_compact_dict(self) -> Dict[str, Any]:
        return {
            "intent": {
                "intent": self.intent_layer.intent,
                "conf": round(self.intent_layer.confidence, 3),
                "source": self.intent_layer.source,
                "conflict": self.intent_layer.conflict_detected,
            },
            "agent": {
                "selected": self.agent_route.selected_agent,
                "reason": self.agent_route.reason,
                "fallback": self.agent_route.fallback_from,
            },
            "complexity": {
                "strategy": self.complexity_route.strategy,
                "source": self.complexity_route.source,
            },
            "skill": {
                "auto": self.skill_selection.auto_activated,
                "llm": self.skill_selection.llm_selected,
                "diverged": self.skill_selection.diverged,
            },
            "model": {
                "used": self.model_route.used,
                "errors": len(self.model_route.errors),
            },
        }
