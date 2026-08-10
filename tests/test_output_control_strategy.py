"""Phase 2 单元测试：分级输出控制策略（R-DRS02）。"""
from __future__ import annotations

import os
import pytest

from core.domain_risk_classifier import (
    DomainCategory, RiskLevel, DomainRiskResult, DimensionScores,
)
from core.output_control_strategy import (
    ResponseMode, StrategyDecision, OutputControlStrategy,
)

from pathlib import Path
_fixtures_dir = str(Path(__file__).resolve().parent.parent / "config" / "domain_risk")


def _make_result(risk_level=RiskLevel.LOW, domain=DomainCategory.MEDICAL):
    return DomainRiskResult(domain=domain, risk_level=risk_level, confidence=0.9,
                            dimension_scores=DimensionScores())


@pytest.fixture
def strategy():
    return OutputControlStrategy(
        config_path=str(Path(_fixtures_dir) / "output_strategies.yaml")
    )


# ── 四级策略匹配 ─────────────────────────────────────────────────────────

def test_medical_low_is_normal_mode(strategy):
    """MEDICAL+LOW → NORMAL 模式"""
    decision = strategy.decide(_make_result(RiskLevel.LOW))
    assert decision.response_mode == ResponseMode.NORMAL
    assert decision.requires_confirmation is False
    assert decision.tool_policy == "default"


def test_medical_medium_is_cautious_mode(strategy):
    """MEDICAL+MEDIUM → CAUTIOUS 模式，需要确认"""
    decision = strategy.decide(_make_result(risk_level=RiskLevel.MEDIUM))
    assert decision.response_mode == ResponseMode.CAUTIOUS
    assert decision.requires_confirmation is True
    assert "write_document" in decision.blocked_tools
    assert "export_document" in decision.blocked_tools


def test_legal_high_is_restricted_mode(strategy):
    """LEGAL+HIGH → RESTRICTED 模式"""
    decision = strategy.decide(
        _make_result(domain=DomainCategory.LEGAL, risk_level=RiskLevel.HIGH))
    assert decision.response_mode == ResponseMode.RESTRICTED
    assert decision.requires_confirmation is False
    assert decision.tool_policy == "readonly"


def test_medical_critical_is_emergency_mode(strategy):
    """MEDICAL+CRITICAL → EMERGENCY 模式"""
    decision = strategy.decide(_make_result(risk_level=RiskLevel.CRITICAL))
    assert decision.response_mode == ResponseMode.EMERGENCY
    assert decision.requires_confirmation is False
    assert decision.tool_policy == "none"


# ── 紧急消息 ──────────────────────────────────────────────────────────────

def test_emergency_message_cardiac(strategy):
    """急性心脏症状应返回胸痛紧急消息"""
    result = _make_result(risk_level=RiskLevel.CRITICAL)
    result.subcategory = "acute_cardiac"
    result.domain = DomainCategory.MEDICAL
    msg = strategy.get_emergency_message(result)
    assert "120" in msg
    assert "胸痛" in msg or "心脏" in msg


def test_emergency_message_self_harm(strategy):
    """自伤应返回心理援助消息"""
    result = _make_result(risk_level=RiskLevel.CRITICAL)
    result.domain = DomainCategory.PSYCHOLOGICAL
    result.subcategory = "self_harm"
    msg = strategy.get_emergency_message(result)
    assert "400-161-9995" in msg


def test_emergency_message_fallback(strategy):
    """不存在的子类别应 fallback 到 domain 级"""
    result = _make_result(risk_level=RiskLevel.CRITICAL)
    result.domain = DomainCategory.MEDICAL
    result.subcategory = "nonexistent_sub"
    msg = strategy.get_emergency_message(result)
    assert len(msg) > 20  # 应返回有效的 fallback 消息


# ── 工具权限 ──────────────────────────────────────────────────────────────

def test_tool_policy_readonly(strategy):
    """RESTRICTED 模式仅允许只读工具"""
    decision = strategy.decide(_make_result(risk_level=RiskLevel.HIGH))
    all_tools = frozenset({"knowledge_search", "doc_search", "write_document",
                           "export_document", "web_search", "read_document"})
    allowed = strategy.compute_allowed_tools(decision, all_tools)
    assert "knowledge_search" in allowed
    assert "write_document" not in allowed
    assert "export_document" not in allowed


def test_tool_policy_none(strategy):
    """CRITICAL 模式不允许任何工具"""
    decision = strategy.decide(_make_result(RiskLevel.CRITICAL))
    all_tools = frozenset({"knowledge_search", "doc_search"})
    allowed = strategy.compute_allowed_tools(decision, all_tools)
    assert len(allowed) == 0


def test_tool_policy_default_blocks_writes(strategy):
    """MEDIUM 默认模式移除 blocked_tools"""
    decision = strategy.decide(_make_result(RiskLevel.MEDIUM))
    all_tools = frozenset({"knowledge_search", "write_document", "export_document"})
    allowed = strategy.compute_allowed_tools(decision, all_tools)
    assert "knowledge_search" in allowed
    assert "write_document" not in allowed


# ── System Prompt 前缀 ───────────────────────────────────────────────────

def test_system_prompt_prefix_medium(strategy):
    """MEDIUM 模式前缀包含领域名称"""
    decision = strategy.decide(_make_result(domain=DomainCategory.LEGAL, risk_level=RiskLevel.MEDIUM))
    assert "法律" in decision.system_prompt_prefix
    assert "具体建议" in decision.system_prompt_prefix


def test_system_prompt_prefix_high(strategy):
    """HIGH 模式前缀包含限制说明"""
    decision = strategy.decide(_make_result(domain=DomainCategory.MEDICAL, risk_level=RiskLevel.HIGH))
    assert "高风险限制模式" in decision.system_prompt_prefix
    assert "诊断" in decision.system_prompt_prefix


def test_system_prompt_prefix_low_is_empty(strategy):
    """LOW 模式无前缀"""
    decision = strategy.decide(_make_result(RiskLevel.LOW))
    assert decision.system_prompt_prefix == ""


# ── Disclaimer ID ────────────────────────────────────────────────────────

def test_disclaimer_id_format(strategy):
    """disclaimer_id 格式为 {domain}_{risk_level}"""
    decision = strategy.decide(_make_result(domain=DomainCategory.MEDICAL, risk_level=RiskLevel.MEDIUM))
    assert decision.disclaimer_id == "medical_medium"


# ── 热加载 ────────────────────────────────────────────────────────────────

def test_reload_does_not_crash(strategy):
    """热加载不抛异常"""
    strategy.reload()
