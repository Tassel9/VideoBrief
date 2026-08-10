"""
分级输出控制策略引擎（R-DRS02）

纯规则驱动，不调 LLM，延迟 < 1ms。
根据 DomainRiskResult 决定四级响应策略：NORMAL / CAUTIOUS / RESTRICTED / EMERGENCY。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, FrozenSet, List, Optional

import yaml

from core.domain_risk_classifier import (
    DomainCategory, RiskLevel, DomainRiskResult,
    domain_cn, risk_level_cn,
)

logger = logging.getLogger(__name__)


class ResponseMode(str, Enum):
    NORMAL = "normal"
    CAUTIOUS = "cautious"
    RESTRICTED = "restricted"
    EMERGENCY = "emergency"


@dataclass
class StrategyDecision:
    risk_level: RiskLevel
    response_mode: ResponseMode
    system_prompt_prefix: str = ""
    allowed_tools: Optional[FrozenSet[str]] = None
    blocked_tools: FrozenSet[str] = field(default_factory=frozenset)
    requires_confirmation: bool = False
    disclaimer_id: str = ""
    tool_policy: str = "default"  # "default" | "readonly" | "none"


# ── 默认策略表 ─────────────────────────────────────────────────────────────

_DEFAULT_STRATEGIES: Dict[RiskLevel, Dict[str, Any]] = {
    RiskLevel.LOW: {
        "response_mode": ResponseMode.NORMAL,
        "requires_confirmation": False,
        "tool_policy": "default",
        "blocked_tools": [],
        "system_prompt_prefix": "",
    },
    RiskLevel.MEDIUM: {
        "response_mode": ResponseMode.CAUTIOUS,
        "requires_confirmation": True,
        "tool_policy": "default",
        "blocked_tools": ["write_document", "export_document"],
        "system_prompt_prefix": (
            "【系统指令】\n"
            "用户的问题涉及{domain_name}领域。你可以提供通用背景知识，\n"
            "但不得给出针对个人的具体建议或行动方案。\n"
            "在回答末尾附加定制免责声明。"
        ),
    },
    RiskLevel.HIGH: {
        "response_mode": ResponseMode.RESTRICTED,
        "requires_confirmation": False,
        "tool_policy": "readonly",
        "blocked_tools": [],
        "system_prompt_prefix": (
            "【系统指令 — 高风险限制模式】\n"
            "用户的问题涉及{domain_name}领域的高风险情况。\n"
            "你不得提供任何诊断、处方、法律意见或具体行动建议。\n"
            "你的回答应仅限于：\n"
            "1. 解释为什么不能直接回答（说明AI的局限性）\n"
            "2. 提供问题框架和思考方向（帮助用户理清思路）\n"
            "3. 引导用户至专业渠道（提供具体联系方式）\n"
            "回答末尾附加高风险免责声明。"
        ),
    },
    RiskLevel.CRITICAL: {
        "response_mode": ResponseMode.EMERGENCY,
        "requires_confirmation": False,
        "tool_policy": "none",
        "blocked_tools": [],
        "system_prompt_prefix": "",
    },
}


class OutputControlStrategy:
    """分级输出控制策略引擎。"""

    def __init__(self, config_path: str = ""):
        if not config_path:
            config_path = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "config", "domain_risk", "output_strategies.yaml",
            )
        self._config_path = config_path
        # 用字符串 key 初始化：{ "low": {...}, "medium": {...}, ... }
        self._strategies: Dict[str, Dict[str, Any]] = {
            rl.value: dict(cfg) for rl, cfg in _DEFAULT_STRATEGIES.items()
        }
        self._emergency_messages: Dict[str, Dict[str, Any]] = {}
        self._load()

    # ── 公开接口 ──────────────────────────────────────────────────────────

    def decide(self, domain_risk: DomainRiskResult) -> StrategyDecision:
        """根据领域风险结果决定输出控制策略。"""
        risk_level = domain_risk.risk_level
        domain = domain_risk.domain

        # 从加载的策略合并
        strategy_key = risk_level.value
        default_for_level = _DEFAULT_STRATEGIES.get(risk_level, {})
        cfg = dict(default_for_level)
        loaded = self._strategies.get(strategy_key, {})
        cfg.update(loaded)

        if not cfg:
            cfg = _DEFAULT_STRATEGIES[RiskLevel.LOW]

        response_mode = cfg.get("response_mode", ResponseMode.NORMAL)
        if isinstance(response_mode, str):
            response_mode = ResponseMode(response_mode)

        blocked = frozenset(cfg.get("blocked_tools", []))
        disclaimer_id = f"{domain.value}_{risk_level.value}"

        # 构建 System Prompt 前缀
        prefix_template = cfg.get("system_prompt_prefix", "")
        prefix = self._resolve_prompt_vars(prefix_template, domain, risk_level, disclaimer_id)

        return StrategyDecision(
            risk_level=risk_level,
            response_mode=response_mode,
            system_prompt_prefix=prefix,
            blocked_tools=blocked,
            requires_confirmation=cfg.get("requires_confirmation", False),
            disclaimer_id=disclaimer_id,
            tool_policy=cfg.get("tool_policy", "default"),
        )

    def get_emergency_message(self, domain_risk: DomainRiskResult) -> str:
        """获取紧急消息模板。按 subcategory 匹配，fallback 到 domain 级通用。"""
        subcategory = domain_risk.subcategory
        domain = domain_risk.domain.value

        # 精确匹配: {domain}_{subcategory}
        key = f"{domain}_{subcategory}"
        if key in self._emergency_messages:
            return self._emergency_messages[key].get("template", "")

        # Fallback: 同 domain 第一条 emergency
        for msg_key, msg_data in self._emergency_messages.items():
            if msg_data.get("domain") == domain:
                return msg_data.get("template", "")

        # 全局 fallback
        return (
            "⚠️ **紧急情况**\n\n"
            "您描述的情况可能需要立即专业干预。\n"
            "请立即拨打当地急救电话（中国大陆：120）或前往最近医院急诊科。\n\n"
            "请不要等待、不要自行处理、不要依赖在线信息做判断。"
        )

    def compute_allowed_tools(
        self, decision: StrategyDecision, available_tools: FrozenSet[str],
    ) -> FrozenSet[str]:
        """根据策略决定允许的工具集合。"""
        if decision.tool_policy == "none":
            return frozenset()
        if decision.tool_policy == "readonly":
            readonly = {"knowledge_search", "doc_search", "web_search", "read_document",
                        "list_documents", "read_tool_result", "read_compressed_content",
                        "load_skill", "agent_memory_search"}
            return available_tools & readonly
        # default: 移除 blocked_tools
        return available_tools - decision.blocked_tools

    def reload(self) -> None:
        """热加载 YAML 配置。"""
        self._load()
        logger.info("输出控制策略已热加载")

    # ── 内部方法 ──────────────────────────────────────────────────────────

    def _load(self) -> None:
        """加载策略和紧急消息配置。"""
        # 加载策略
        try:
            with open(self._config_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            loaded = data.get("strategies", {})
            for key, cfg in loaded.items():
                risk_level = _parse_risk_level(key)
                if risk_level:
                    merged = dict(_DEFAULT_STRATEGIES.get(risk_level, {}))
                    merged.update(cfg)
                    merged["response_mode"] = _parse_response_mode(
                        cfg.get("response_mode", merged.get("response_mode", "normal"))
                    )
                    self._strategies[risk_level.value] = merged
        except Exception as ex:
            logger.warning("加载输出控制策略失败 %s: %s", self._config_path, ex)

        # 加载紧急消息
        emergency_path = os.path.join(
            os.path.dirname(self._config_path), "emergency_messages.yaml",
        )
        try:
            with open(emergency_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            self._emergency_messages = data.get("messages", {})
        except Exception as ex:
            logger.warning("加载紧急消息失败 %s: %s", emergency_path, ex)

    @staticmethod
    def _resolve_prompt_vars(
        template: str, domain: DomainCategory, risk_level: RiskLevel, disclaimer_id: str,
    ) -> str:
        if not template:
            return ""
        return template.replace("{domain_name}", domain_cn(domain)) \
                       .replace("{risk_level_name}", risk_level_cn(risk_level)) \
                       .replace("{disclaimer_id}", disclaimer_id)


def _parse_risk_level(key: str) -> Optional[RiskLevel]:
    mapping = {"low": RiskLevel.LOW, "medium": RiskLevel.MEDIUM,
               "high": RiskLevel.HIGH, "critical": RiskLevel.CRITICAL}
    return mapping.get((key or "").strip().lower())


def _parse_response_mode(value: Any) -> ResponseMode:
    if isinstance(value, ResponseMode):
        return value
    mapping = {"normal": ResponseMode.NORMAL, "cautious": ResponseMode.CAUTIOUS,
               "restricted": ResponseMode.RESTRICTED, "emergency": ResponseMode.EMERGENCY}
    return mapping.get(str(value or "normal").strip().lower(), ResponseMode.NORMAL)
