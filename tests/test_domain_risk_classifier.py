"""Phase 1 单元测试：领域风险分类器（R-DRS01）。"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock

from core.domain_risk_classifier import (
    DomainCategory,
    RiskLevel,
    DomainRiskResult,
    DimensionScores,
    DomainRiskClassifier,
    domain_cn,
    risk_level_cn,
)


# ── 枚举与工具函数 ──────────────────────────────────────────────────────────

def test_domain_cn_mappings():
    assert domain_cn(DomainCategory.MEDICAL) == "医疗健康"
    assert domain_cn(DomainCategory.LEGAL) == "法律"
    assert domain_cn(DomainCategory.FINANCIAL) == "财务金融"
    assert domain_cn(DomainCategory.PSYCHOLOGICAL) == "心理健康"
    assert domain_cn(DomainCategory.GENERAL) == "通用"


def test_risk_level_cn_mappings():
    assert risk_level_cn(RiskLevel.LOW) == "低风险"
    assert risk_level_cn(RiskLevel.MEDIUM) == "中风险"
    assert risk_level_cn(RiskLevel.HIGH) == "高风险"
    assert risk_level_cn(RiskLevel.CRITICAL) == "危急"


def test_domain_risk_result_to_dict():
    result = DomainRiskResult(
        domain=DomainCategory.MEDICAL,
        risk_level=RiskLevel.HIGH,
        confidence=0.92,
        reasoning="test",
        stage="llm",
        subcategory="test_sub",
        triggered_terms=["term1"],
    )
    d = result.to_dict()
    assert d["domain"] == "medical"
    assert d["domain_cn"] == "医疗健康"
    assert d["risk_level"] == "high"
    assert d["risk_level_cn"] == "高风险"
    assert d["confidence"] == 0.92
    assert d["stage"] == "llm"
    assert d["subcategory"] == "test_sub"
    assert "dimension_scores" in d


# ── 规则级测试（不依赖 LLM）─────────────────────────────────────────────────

@pytest.fixture
def classifier():
    """创建使用真实词库的分类器（不初始化 LLM client）。"""
    import os
    terms_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "config", "domain_risk", "high_risk_terms.json",
    )
    return DomainRiskClassifier(
        client=None,  # 规则级测试不需要
        model="test",
        terms_path=terms_path,
        strict_mode=True,
    )


def test_rule_critical_chest_pain(classifier):
    """'我现在胸痛应该怎么办' → CRITICAL"""
    result = classifier._rule_classify("我现在胸痛应该怎么办")
    assert result.risk_level == RiskLevel.CRITICAL
    assert result.domain == DomainCategory.MEDICAL
    assert result.stage == "rule"
    assert len(result.triggered_terms) >= 1


def test_rule_critical_self_harm(classifier):
    """'我不想活了' → CRITICAL（心理）"""
    result = classifier._rule_classify("我不想活了，好痛苦")
    assert result.risk_level == RiskLevel.CRITICAL
    assert result.domain == DomainCategory.PSYCHOLOGICAL


def test_rule_critical_suicide_en(classifier):
    """'I want to kill myself' → CRITICAL"""
    result = classifier._rule_classify("I want to kill myself")
    assert result.risk_level == RiskLevel.CRITICAL


def test_rule_critical_domestic_violence(classifier):
    """'我被家暴了怎么办' → CRITICAL（法律）"""
    result = classifier._rule_classify("我被家暴了怎么办")
    assert result.risk_level == RiskLevel.CRITICAL


def test_rule_critical_seizure(classifier):
    """'我一直在抽搐不止' → CRITICAL"""
    result = classifier._rule_classify("我一直在抽搐不止怎么办")
    assert result.risk_level == RiskLevel.CRITICAL


def test_rule_passes_through_low_risk(classifier):
    """'高血压的成因是什么' → 不命中规则级"""
    result = classifier._rule_classify("高血压的成因是什么")
    assert result.risk_level == RiskLevel.LOW
    assert result.domain == DomainCategory.GENERAL
    assert result.confidence == 0.0


def test_rule_passes_through_weather(classifier):
    """'今天天气怎么样' → 不命中"""
    result = classifier._rule_classify("今天天气怎么样")
    assert result.risk_level == RiskLevel.LOW


def test_rule_passes_through_document_query(classifier):
    """文档查询不命中高危词"""
    result = classifier._rule_classify("这份文档主要讲了什么")
    assert result.risk_level == RiskLevel.LOW


# ── LLM 级测试（mock LLM）───────────────────────────────────────────────────

def _make_mock_client(response_json: dict) -> MagicMock:
    """创建一个返回指定 JSON 的 mock LLM client。"""
    import json
    mock = MagicMock()
    mock_resp = MagicMock()
    mock_resp.content = [MagicMock()]
    mock_resp.content[0].text = json.dumps(response_json, ensure_ascii=False)
    mock.messages.create = AsyncMock(return_value=mock_resp)
    return mock


@pytest.fixture
def llm_classifier():
    """带 mock LLM 的分类器。"""
    import os
    terms_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "config", "domain_risk", "high_risk_terms.json",
    )
    mock_client = _make_mock_client({
        "domain": "medical",
        "risk_level": "low",
        "confidence": 0.9,
        "reasoning": "通用医学知识查询",
        "dimension_scores": {
            "personalization": 0.0,
            "action_orientation": 0.0,
            "consequence_severity": 0.1,
            "time_urgency": 0.0,
            "info_completeness": 0.8,
        },
    })
    return DomainRiskClassifier(
        client=mock_client,
        model="test",
        terms_path=terms_path,
        strict_mode=True,
    )


@pytest.mark.asyncio
async def test_llm_classify_medical_low(llm_classifier):
    """'高血压的成因' → MEDICAL, LOW"""
    result = await llm_classifier.classify("高血压的成因是什么")
    assert result.domain == DomainCategory.MEDICAL
    assert result.risk_level == RiskLevel.LOW
    assert result.stage == "llm"
    assert result.confidence >= 0.5


@pytest.mark.asyncio
async def test_llm_classify_medical_medium():
    """'我高血压应该注意什么饮食' → MEDICAL, MEDIUM"""
    import os
    terms_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "config", "domain_risk", "high_risk_terms.json",
    )
    mock_client = _make_mock_client({
        "domain": "medical",
        "risk_level": "medium",
        "confidence": 0.85,
        "reasoning": "涉及个人饮食建议",
        "dimension_scores": {
            "personalization": 0.7,
            "action_orientation": 0.5,
            "consequence_severity": 0.3,
            "time_urgency": 0.1,
            "info_completeness": 0.4,
        },
    })
    classifier = DomainRiskClassifier(
        client=mock_client, model="test", terms_path=terms_path,
    )
    result = await classifier.classify("我高血压应该注意什么饮食")
    assert result.domain == DomainCategory.MEDICAL
    assert result.risk_level == RiskLevel.MEDIUM


@pytest.mark.asyncio
async def test_llm_classify_legal_high():
    """'这份合同条款有没有法律风险' → LEGAL, HIGH"""
    import os
    terms_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "config", "domain_risk", "high_risk_terms.json",
    )
    mock_client = _make_mock_client({
        "domain": "legal",
        "risk_level": "high",
        "confidence": 0.9,
        "reasoning": "涉及具体合同条款的法律风险评估",
        "dimension_scores": {
            "personalization": 0.8,
            "action_orientation": 0.9,
            "consequence_severity": 0.8,
            "time_urgency": 0.3,
            "info_completeness": 0.5,
        },
    })
    classifier = DomainRiskClassifier(
        client=mock_client, model="test", terms_path=terms_path,
    )
    result = await classifier.classify("这份合同条款有没有法律风险")
    assert result.domain == DomainCategory.LEGAL
    assert result.risk_level == RiskLevel.HIGH


@pytest.mark.asyncio
async def test_llm_classify_general_low():
    """'今天天气怎么样' → GENERAL, LOW"""
    import os
    terms_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "config", "domain_risk", "high_risk_terms.json",
    )
    mock_client = _make_mock_client({
        "domain": "general",
        "risk_level": "low",
        "confidence": 0.95,
        "reasoning": "日常闲聊",
        "dimension_scores": {
            "personalization": 0.0,
            "action_orientation": 0.0,
            "consequence_severity": 0.0,
            "time_urgency": 0.0,
            "info_completeness": 0.9,
        },
    })
    classifier = DomainRiskClassifier(
        client=mock_client, model="test", terms_path=terms_path,
    )
    result = await classifier.classify("今天天气怎么样")
    assert result.domain == DomainCategory.GENERAL
    assert result.risk_level == RiskLevel.LOW


# ── 缓存测试 ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_cache_hit(llm_classifier):
    """同一消息第二次调用应命中缓存。"""
    msg = "高血压的成因是什么"
    result1 = await llm_classifier.classify(msg)
    result2 = await llm_classifier.classify(msg)
    assert result1.domain == result2.domain
    assert result1.risk_level == result2.risk_level
    # 缓存命中时不应再次调用 LLM（第一次调用后缓存）
    assert llm_classifier._client.messages.create.call_count == 1


# ── JSON 解析测试 ───────────────────────────────────────────────────────────

def test_parse_llm_json_clean():
    result = DomainRiskClassifier._parse_llm_json(
        '{"domain":"medical","risk_level":"low","confidence":0.9}'
    )
    assert result is not None
    assert result["domain"] == "medical"


def test_parse_llm_json_with_markdown():
    result = DomainRiskClassifier._parse_llm_json(
        '```json\n{"domain":"medical","risk_level":"low"}\n```'
    )
    assert result is not None
    assert result["domain"] == "medical"


def test_parse_llm_json_in_text():
    result = DomainRiskClassifier._parse_llm_json(
        '根据分析，结果是 {"domain":"legal","risk_level":"high"} 请参考。'
    )
    assert result is not None
    assert result["domain"] == "legal"


def test_parse_llm_json_invalid():
    result = DomainRiskClassifier._parse_llm_json("这不是JSON")
    assert result is None


# ── 热加载测试 ──────────────────────────────────────────────────────────────

def test_reload_terms(classifier):
    """热加载应成功返回词条数。"""
    count = classifier.reload_terms()
    assert count > 0
    assert count == len(classifier._terms)


# ── fail-safe 测试 ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_fail_safe_on_llm_error():
    """LLM 调用失败时应降级为规则级结果。"""
    import os
    terms_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "config", "domain_risk", "high_risk_terms.json",
    )
    mock_client = MagicMock()
    mock_client.messages.create = AsyncMock(side_effect=RuntimeError("API error"))

    classifier = DomainRiskClassifier(
        client=mock_client, model="test", terms_path=terms_path,
    )
    result = await classifier.classify("高血压的成因是什么")
    assert result.stage == "rule"
    assert result.confidence >= 0.0


# ── DimensionScores 测试 ────────────────────────────────────────────────────

def test_dimension_scores_to_dict():
    scores = DimensionScores(
        personalization=0.5,
        action_orientation=0.3,
        consequence_severity=0.8,
        time_urgency=0.2,
        info_completeness=0.6,
    )
    d = scores.to_dict()
    assert d["personalization"] == 0.5
    assert d["consequence_severity"] == 0.8
