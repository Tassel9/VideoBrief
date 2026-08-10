"""Deterministic query routing helpers for RAG precision optimization."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List


_CODE_RE = re.compile(
    r"\b(?:[A-Z]{1,12}(?:-[A-Z]{0,8})?-\d{3,4}(?:-\d{3})?|"
    r"[A-Z]{2,}\d+(?:-\d+)?|"
    r"[A-Z_]{4,}|"
    r"S-(?:BJ|SH)-\d{3}|"
    r"/[A-Za-z0-9_./-]+)\b"
)

_EXACT_HINT_RE = re.compile(r"(字段|接口|规则|制度|编号|版本|门店|城市|券|订单号|API|Header|header)")
_CONFLICT_RE = re.compile(r"(冲突|矛盾|互相|新旧规则|允许.*不允许|不允许.*允许|相反)")
_REFUSAL_RE = re.compile(r"(不存在|没有上下文|缺少上下文|文档信息不足|无法支持|不能编造|未知|没提到)")
_EXPIRED_RE = re.compile(r"(过期|失效|旧规则|归档|历史规则|2023|2024|2025)")
_CITY_STORE_RE = re.compile(r"(北京|上海|BJ-|SH-|S-BJ|S-SH|门店|城市|跨城市)")
_CHANNEL_RE = re.compile(r"(App|APP|线下|POS|抖音|小程序|SSO|企业)")


@dataclass(frozen=True)
class RagQueryRoute:
    """Routing decision used by retrieval/eval code."""

    intent: str
    retrieval_mode: str
    use_rerank: bool = True
    metadata_filter: Dict[str, str] = field(default_factory=dict)
    preferred_rule_types: List[str] = field(default_factory=list)
    entities: List[str] = field(default_factory=list)
    reason: str = ""


def extract_query_entities(query: str) -> List[str]:
    """Extract deterministic business/code entities from a query."""
    entities: List[str] = []
    for match in _CODE_RE.finditer(query or ""):
        entities.append(match.group(0))

    city_aliases = {
        "北京": "BJ",
        "上海": "SH",
        "BJ": "BJ",
        "SH": "SH",
        "S-BJ": "S-BJ",
        "S-SH": "S-SH",
    }
    for term, value in city_aliases.items():
        if term in (query or ""):
            entities.append(value)

    for term in ("MEMBER10", "FULL200-20", "NEWUSER50", "API_KEY_HEADER", "api_field_name"):
        if term.lower() in (query or "").lower():
            entities.append(term)

    return list(dict.fromkeys(entities))


def _preferred_rule_types(query: str) -> List[str]:
    lowered = (query or "").lower()
    mapping = [
        ("refund", ("退款", "售后", "rf-", "核销")),
        ("deposit", ("押金", "dep-")),
        ("promo", ("优惠", "叠加", "member", "newuser", "full200", "券")),
        ("time_window", ("时段", "早餐", "晚餐", "time-")),
        ("city_store", ("城市", "门店", "北京", "上海", "bj-", "sh-", "s-bj", "s-sh")),
        ("channel", ("渠道", "抖音", "pos", "sso", "企业")),
        ("delivery", ("配送", "冷链", "dl-")),
        ("order", ("订单", "ord-", "库存", "支付", "回调", "退款审核")),
        ("access", ("权限", "租户", "隐私", "脱敏", "审计", "acl-", "pii-", "aud-")),
        ("media", ("ocr", "asr", "caption", "图片", "音频", "媒体", "表格")),
        ("cache", ("缓存", "阈值", "切片", "chunk", "score-", "cache-", "rerank-")),
        ("api", ("api", "header", "字段", "/documents/chat", "api_field")),
        ("project", ("项目", "里程碑", "风险", "张三", "李四", "王五", "时间表")),
        ("conflict", ("冲突", "矛盾", "c-007", "conflict-")),
        ("refusal", ("拒答", "信息不足", "缺少上下文", "noctx-")),
    ]
    rule_types: List[str] = []
    for rule_type, terms in mapping:
        if any(term in lowered for term in terms):
            rule_types.append(rule_type)
    return list(dict.fromkeys(rule_types))


def route_rag_query(query: str) -> RagQueryRoute:
    """Classify a query and choose a retrieval route.

    This router is deliberately deterministic so it can be used in offline eval
    and production traces without LLM judge variance.
    """
    text = query or ""
    entities = extract_query_entities(text)
    rule_types = _preferred_rule_types(text)
    metadata_filter: Dict[str, str] = {}

    if _CITY_STORE_RE.search(text):
        if "北京" in text or "BJ" in text:
            metadata_filter["city_code"] = "BJ"
        if "上海" in text or "SH" in text:
            metadata_filter["city_code"] = "SH"

    if _CHANNEL_RE.search(text):
        if "抖音" in text:
            metadata_filter["channel"] = "douyin"
        elif "POS" in text or "线下" in text:
            metadata_filter["channel"] = "pos"
        elif "SSO" in text or "企业" in text:
            metadata_filter["channel"] = "sso"
        elif "App" in text or "APP" in text:
            metadata_filter["channel"] = "app"

    wants_expired = bool(_EXPIRED_RE.search(text))
    if wants_expired:
        metadata_filter["status"] = "expired"
    else:
        metadata_filter["status"] = "active"

    if _CONFLICT_RE.search(text):
        return RagQueryRoute(
            intent="conflict_candidate",
            retrieval_mode="hybrid",
            use_rerank=True,
            metadata_filter=metadata_filter,
            preferred_rule_types=rule_types or ["conflict", "promo", "refund"],
            entities=entities,
            reason="conflict keyword",
        )

    if _REFUSAL_RE.search(text):
        return RagQueryRoute(
            intent="refusal_candidate",
            retrieval_mode="hybrid",
            use_rerank=True,
            metadata_filter=metadata_filter,
            preferred_rule_types=rule_types or ["refusal"],
            entities=entities,
            reason="refusal keyword",
        )

    exact_signal = bool(entities or _EXACT_HINT_RE.search(text) or _CITY_STORE_RE.search(text) or _CHANNEL_RE.search(text))
    if exact_signal:
        return RagQueryRoute(
            intent="exact_term",
            retrieval_mode="lexical_heavy",
            use_rerank=True,
            metadata_filter=metadata_filter,
            preferred_rule_types=rule_types,
            entities=entities,
            reason="exact business/code signal",
        )

    return RagQueryRoute(
        intent="semantic",
        retrieval_mode="hybrid",
        use_rerank=True,
        metadata_filter=metadata_filter,
        preferred_rule_types=rule_types,
        entities=entities,
        reason="semantic fallback",
    )
