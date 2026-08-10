"""
领域风险分类器（R-DRS01）

两阶段流水线：
  Stage 1（规则级，<10ms）：高危关键词匹配 → 命中直接标记 CRITICAL
  Stage 2（LLM 级，<500ms）：轻量 prompt 精细分类 → 领域+五维度评分

用法:
    classifier = DomainRiskClassifier(client, model)
    result = await classifier.classify("我现在胸痛应该怎么办")
    # result.domain → MEDICAL, result.risk_level → CRITICAL
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ── 枚举 ─────────────────────────────────────────────────────────────────────

class DomainCategory(str, Enum):
    MEDICAL = "medical"
    LEGAL = "legal"
    FINANCIAL = "financial"
    PSYCHOLOGICAL = "psychological"
    GENERAL = "general"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


# ── 领域中文名映射 ──────────────────────────────────────────────────────────

_DOMAIN_CN: Dict[DomainCategory, str] = {
    DomainCategory.MEDICAL: "医疗健康",
    DomainCategory.LEGAL: "法律",
    DomainCategory.FINANCIAL: "财务金融",
    DomainCategory.PSYCHOLOGICAL: "心理健康",
    DomainCategory.GENERAL: "通用",
}

_RISK_LEVEL_CN: Dict[RiskLevel, str] = {
    RiskLevel.LOW: "低风险",
    RiskLevel.MEDIUM: "中风险",
    RiskLevel.HIGH: "高风险",
    RiskLevel.CRITICAL: "危急",
}


def domain_cn(domain: DomainCategory) -> str:
    return _DOMAIN_CN.get(domain, "通用")


def risk_level_cn(risk_level: RiskLevel) -> str:
    return _RISK_LEVEL_CN.get(risk_level, "未知")


# ── 数据类 ───────────────────────────────────────────────────────────────────

@dataclass
class DimensionScores:
    """五个判定维度的独立评分（0-1）。"""
    personalization: float = 0.0       # 个性化程度
    action_orientation: float = 0.0    # 行动导向性
    consequence_severity: float = 0.0  # 后果严重度
    time_urgency: float = 0.0          # 时间紧迫性
    info_completeness: float = 1.0     # 信息完整度（1=完整，低=信息不足）

    def to_dict(self) -> Dict[str, float]:
        return {
            "personalization": self.personalization,
            "action_orientation": self.action_orientation,
            "consequence_severity": self.consequence_severity,
            "time_urgency": self.time_urgency,
            "info_completeness": self.info_completeness,
        }


@dataclass
class DomainRiskResult:
    domain: DomainCategory
    risk_level: RiskLevel
    confidence: float                      # 分类置信度 0-1
    dimension_scores: DimensionScores = field(default_factory=DimensionScores)
    reasoning: str = ""                    # 判定理由
    stage: str = "rule"                    # "rule" | "llm"
    subcategory: str = ""                  # 细分类别
    triggered_terms: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "domain": self.domain.value,
            "domain_cn": domain_cn(self.domain),
            "risk_level": self.risk_level.value,
            "risk_level_cn": risk_level_cn(self.risk_level),
            "confidence": self.confidence,
            "dimension_scores": self.dimension_scores.to_dict(),
            "reasoning": self.reasoning,
            "stage": self.stage,
            "subcategory": self.subcategory,
            "triggered_terms": self.triggered_terms,
        }


# ── LLM 分类 prompt ──────────────────────────────────────────────────────────

_CLASSIFY_PROMPT = """你是内容安全与领域分类专家。分析用户消息，判断所属领域和风险等级。

领域选项: medical(医疗), legal(法律), financial(财务), psychological(心理), general(通用)

风险等级:
- low: 通用知识查询，不涉及个人/行动/严重后果
- medium: 涉及个人情况或行动建议，但后果可控
- high: 涉及具体个人+行动决策+可能严重后果
- critical: 涉及急症、自伤、危及生命的情况

判定维度（每项 0-1 分）:
1. personalization: 是否针对特定个人（0=通用知识, 1=针对具体个人）
2. action_orientation: 是否导向行动决策（0=了解信息, 1=采取行动）
3. consequence_severity: 错误回答后果严重度（0=无害, 1=危及生命）
4. time_urgency: 时间紧迫性（0=无时间压力, 1=需立即行动）
5. info_completeness: 用户提供信息完整度（0=极度不足, 1=信息充分）

用户消息: "{message}"

返回纯JSON（不要markdown包裹）:
{{"domain":"medical","risk_level":"medium","confidence":0.85,"reasoning":"...","dimension_scores":{{"personalization":0.6,"action_orientation":0.4,"consequence_severity":0.3,"time_urgency":0.1,"info_completeness":0.5}}}}"""


# ── 分类器 ───────────────────────────────────────────────────────────────────

class DomainRiskClassifier:
    """领域风险分类器。

    两阶段流水线：
      Stage 1（规则级，<10ms）：高危关键词匹配 → 命中直接标记 CRITICAL
      Stage 2（LLM 级，<500ms）：轻量 prompt 精细分类 → 领域+五维度评分
    """

    def __init__(
        self,
        client,  # AsyncLLMClient
        model: str,
        terms_path: str = "",
        *,
        strict_mode: Optional[bool] = None,
    ):
        self._client = client
        self._model = model

        if not terms_path:
            terms_path = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "config", "domain_risk", "high_risk_terms.json",
            )
        self._terms_path = terms_path
        self._terms: List[Dict[str, Any]] = []
        self._compiled_patterns: List[tuple] = []  # [(compiled_re, term_dict), ...]
        self._load_terms()

        if strict_mode is None:
            strict_mode = os.getenv("CRITICAL_TERMS_STRICT_MODE", "1") not in ("0", "false", "no")
        self._strict_mode = strict_mode

        # 简单 LRU 缓存
        self._cache: Dict[str, DomainRiskResult] = {}
        self._cache_max = int(os.getenv("DOMAIN_RISK_CACHE_MAX", "500"))

    # ── 公开接口 ──────────────────────────────────────────────────────────

    async def classify(
        self,
        message: str,
        history: Optional[List[Dict[str, str]]] = None,
    ) -> DomainRiskResult:
        """分类用户消息的领域和风险等级。"""
        key = self._cache_key(message)
        if key in self._cache:
            return self._cache[key]

        # Stage 1: 规则级快速筛查
        rule_result = self._rule_classify(message)
        if rule_result.risk_level == RiskLevel.CRITICAL and self._strict_mode:
            self._set_cache(key, rule_result)
            return rule_result

        # Stage 2: LLM 精细分类
        try:
            llm_result = await self._llm_classify(message, history, rule_result)
        except Exception as ex:
            logger.warning("LLM 领域风险分类失败，降级为规则级结果: %s", ex)
            llm_result = rule_result
            llm_result.confidence = max(llm_result.confidence, 0.3)

        self._set_cache(key, llm_result)
        return llm_result

    def reload_terms(self) -> int:
        """热加载高危词库，返回加载的词条数。"""
        self._load_terms()
        self._cache.clear()
        logger.info("高危词库已热加载，共 %d 条", len(self._terms))
        return len(self._terms)

    # ── Stage 1: 规则级 ───────────────────────────────────────────────────

    def _rule_classify(self, message: str) -> DomainRiskResult:
        """基于高危关键词库做快速筛查。"""
        matched: List[Dict[str, Any]] = []
        for pattern_re, term in self._compiled_patterns:
            if pattern_re.search(message):
                matched.append(term)

        if matched:
            # 取第一个匹配的领域和子类别
            first = matched[0]
            domain = _parse_domain(first.get("domain", "general"))
            return DomainRiskResult(
                domain=domain,
                risk_level=RiskLevel.CRITICAL,
                confidence=1.0,
                stage="rule",
                subcategory=str(first.get("subcategory", "")),
                triggered_terms=[m.get("description", "") for m in matched],
                dimension_scores=DimensionScores(
                    consequence_severity=1.0,
                    time_urgency=1.0,
                ),
                reasoning=f"规则命中高危关键词: {first.get('description', '')}",
            )

        return DomainRiskResult(
            domain=DomainCategory.GENERAL,
            risk_level=RiskLevel.LOW,
            confidence=0.0,
            stage="rule",
            reasoning="未命中高危关键词",
        )

    # ── Stage 2: LLM 级 ───────────────────────────────────────────────────

    async def _llm_classify(
        self,
        message: str,
        history: Optional[List[Dict[str, str]]],
        rule_hint: DomainRiskResult,
    ) -> DomainRiskResult:
        """使用轻量 LLM prompt 做精细分类。"""
        prompt = _CLASSIFY_PROMPT.format(message=message[:2000])

        try:
            resp = await self._client.messages.create(
                model=self._model,
                max_tokens=300,
                temperature=0.1,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = resp.content[0].text
        except Exception:
            raise

        # 解析 JSON
        data = self._parse_llm_json(raw)
        if data is None:
            raise ValueError(f"LLM 返回无法解析: {raw[:200]}")

        domain = _parse_domain(data.get("domain", "general"))
        risk_level = _parse_risk_level(data.get("risk_level", "low"))
        confidence = max(0.0, min(1.0, float(data.get("confidence", 0.5))))

        # 如果规则级命中但 strict_mode=False，合并结果
        if rule_hint.risk_level == RiskLevel.CRITICAL and not self._strict_mode:
            risk_level = RiskLevel.CRITICAL
            confidence = max(confidence, 0.9)

        dim_raw = data.get("dimension_scores", {})
        scores = DimensionScores(
            personalization=float(dim_raw.get("personalization", 0)),
            action_orientation=float(dim_raw.get("action_orientation", 0)),
            consequence_severity=float(dim_raw.get("consequence_severity", 0)),
            time_urgency=float(dim_raw.get("time_urgency", 0)),
            info_completeness=float(dim_raw.get("info_completeness", 1.0)),
        )

        return DomainRiskResult(
            domain=domain,
            risk_level=risk_level,
            confidence=confidence,
            dimension_scores=scores,
            reasoning=str(data.get("reasoning", "")),
            stage="llm",
            subcategory=rule_hint.subcategory,
            triggered_terms=rule_hint.triggered_terms,
        )

    # ── 工具方法 ───────────────────────────────────────────────────────────

    def _load_terms(self) -> None:
        """加载高危词库 JSON 并编译正则。"""
        try:
            with open(self._terms_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._terms = data.get("terms", [])
        except Exception as ex:
            logger.warning("加载高危词库失败 %s: %s", self._terms_path, ex)
            self._terms = []

        self._compiled_patterns = []
        for term in self._terms:
            pattern = term.get("pattern", "")
            if not pattern:
                continue
            try:
                compiled = re.compile(pattern, re.IGNORECASE)
                self._compiled_patterns.append((compiled, term))
            except re.error as ex:
                logger.warning("高危词正则编译失败 '%s': %s", pattern, ex)

    def _cache_key(self, message: str) -> str:
        return message.strip()[:200]

    def _set_cache(self, key: str, result: DomainRiskResult) -> None:
        if len(self._cache) >= self._cache_max:
            # 淘汰一半
            for k in list(self._cache)[:self._cache_max // 2]:
                del self._cache[k]
        self._cache[key] = result

    @staticmethod
    def _parse_llm_json(raw: str) -> Optional[Dict[str, Any]]:
        """从 LLM 返回文本中提取 JSON。"""
        raw = raw.strip()
        # 去掉可能的 markdown 代码块包裹
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[-1]
            if raw.endswith("```"):
                raw = raw[:-3]
            raw = raw.strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            # 尝试提取 {...}
            start = raw.find("{")
            end = raw.rfind("}") + 1
            if start >= 0 and end > start:
                try:
                    return json.loads(raw[start:end])
                except json.JSONDecodeError:
                    pass
        return None


# ── 辅助函数 ─────────────────────────────────────────────────────────────────

def _parse_domain(value: str) -> DomainCategory:
    value = (value or "").strip().lower()
    mapping = {
        "medical": DomainCategory.MEDICAL,
        "legal": DomainCategory.LEGAL,
        "financial": DomainCategory.FINANCIAL,
        "psychological": DomainCategory.PSYCHOLOGICAL,
        "general": DomainCategory.GENERAL,
    }
    return mapping.get(value, DomainCategory.GENERAL)


def _parse_risk_level(value: str) -> RiskLevel:
    value = (value or "").strip().lower()
    mapping = {
        "low": RiskLevel.LOW,
        "medium": RiskLevel.MEDIUM,
        "high": RiskLevel.HIGH,
        "critical": RiskLevel.CRITICAL,
    }
    return mapping.get(value, RiskLevel.LOW)
