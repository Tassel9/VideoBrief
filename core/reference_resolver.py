"""指代消解与实体引用追踪（R-MT04）"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ── 指代词词表 ──
DEMONSTRATIVE_NEAR = ["这个", "此", "该", "本"]
DEMONSTRATIVE_FAR  = ["那个", "上次那个", "之前那个", "上面那个"]
PRONOUN_IT         = ["它", "其"]
PRONOUN_SEQUENCE   = ["前者", "后者"]
DEMONSTRATIVE_PREV = ["上一个", "上一个版本", "之前那个版本"]
# 合并为单一检测集合
_ALL_REFERENCES = set(
    DEMONSTRATIVE_NEAR + DEMONSTRATIVE_FAR + PRONOUN_IT
    + PRONOUN_SEQUENCE + DEMONSTRATIVE_PREV
)

# "那个XXX" 模式：指代词 + 类别词
CATEGORIZED_REF_PATTERN = re.compile(
    r'(那个|这个|该)\s*(制度|文档|文件|报告|合同|项目|产品|版本|规则|规范|条款|字段|接口)'
)

# 类别词到实体 type 的映射
_CATEGORY_TYPE_MAP = {
    "制度": "regulation_id",
    "文档": "doc_id",
    "文件": "doc_id",
    "报告": "doc_id",
    "合同": "doc_id",
    "项目": "doc_id",
    "产品": "doc_id",
    "版本": "doc_id",
    "规则": "regulation_id",
    "规范": "regulation_id",
    "条款": "regulation_id",
    "字段": "doc_id",
    "接口": "doc_id",
}


@dataclass
class ResolvedRef:
    """一条指代消解记录。"""
    mention: str         # 原文中的指代词
    resolved: str        # 解析后的实体名称
    source: str          # 解析来源：reference_stack / entity_cache / fallback
    confidence: float    # 置信度 0~1


def resolve_references(
    query: str,
    entity_cache: Dict[str, Any],
    reference_stack: List[str],
    *,
    recent_agent_reply: str = "",
) -> Tuple[str, List[ResolvedRef]]:
    """解析查询中的指代词，返回（解析后查询, 解析记录列表）。

    延迟目标 < 5ms（纯内存操作，不调 LLM 不调 DB）。
    解析失败时返回原始 query + 空解析记录。
    """
    if not entity_cache and not reference_stack:
        return query, []

    resolved: List[ResolvedRef] = []
    result = query

    # ── 1. 解析"那个XXX"模式（指代 + 类别词）──
    for match in CATEGORIZED_REF_PATTERN.finditer(result):
        category = match.group(2)
        mapped_type = _CATEGORY_TYPE_MAP.get(category, category)
        best: Optional[Any] = None
        best_time = 0.0
        for rec in entity_cache.values():
            rec_type = getattr(rec, 'type', '')
            if rec_type == mapped_type or rec_type == category:
                rec_time = getattr(rec, 'last_referenced_at', 0.0)
                if rec_time > best_time:
                    best = rec
                    best_time = rec_time
        if best is not None:
            best_name = getattr(best, 'name', '')
            replacement = f"{best_name} {category}"
            result = result.replace(match.group(0), replacement)
            resolved.append(ResolvedRef(
                mention=match.group(0), resolved=best_name,
                source="entity_cache", confidence=0.8,
            ))

    # ── 2. 解析"前者/后者"──
    for seq_word in PRONOUN_SEQUENCE:
        if seq_word in result and recent_agent_reply:
            entities_in_reply = _extract_entities_from_text(
                recent_agent_reply, entity_cache
            )
            if seq_word == "前者" and len(entities_in_reply) >= 1:
                result = result.replace("前者", entities_in_reply[0])
                resolved.append(ResolvedRef(
                    mention="前者", resolved=entities_in_reply[0],
                    source="agent_reply", confidence=0.6,
                ))
            elif seq_word == "后者" and len(entities_in_reply) >= 2:
                result = result.replace("后者", entities_in_reply[1])
                resolved.append(ResolvedRef(
                    mention="后者", resolved=entities_in_reply[1],
                    source="agent_reply", confidence=0.6,
                ))

    # ── 3. 解析"这个/此/该"（reference_stack[-1]）──
    for word in DEMONSTRATIVE_NEAR:
        if word in result and reference_stack:
            target = reference_stack[-1]
            result = result.replace(word, target)
            resolved.append(ResolvedRef(
                mention=word, resolved=target,
                source="reference_stack", confidence=0.9,
            ))

    # ── 4. 解析"那个/上次那个"（reference_stack[-2] 或 LRU 倒数第二）──
    for word in DEMONSTRATIVE_FAR:
        if word in result:
            target = None
            if len(reference_stack) >= 2:
                target = reference_stack[-2]
            elif entity_cache:
                sorted_recs = sorted(
                    entity_cache.values(),
                    key=lambda r: getattr(r, 'last_referenced_at', 0.0),
                    reverse=True,
                )
                if len(sorted_recs) >= 2:
                    target = getattr(sorted_recs[1], 'name', None)
            if target:
                result = result.replace(word, target)
                resolved.append(ResolvedRef(
                    mention=word, resolved=target,
                    source="reference_stack", confidence=0.7,
                ))

    # ── 5. 解析"它/其"（reference_stack[-1]）──
    for word in PRONOUN_IT:
        if word in result and reference_stack:
            result = result.replace(word, reference_stack[-1])
            resolved.append(ResolvedRef(
                mention=word, resolved=reference_stack[-1],
                source="reference_stack", confidence=0.6,
            ))

    if resolved:
        logger.info(
            "reference_resolved query_len=%d resolved=%d",
            len(query), len(resolved),
        )

    return result, resolved


def _extract_entities_from_text(
    text: str, entity_cache: Dict[str, Any]
) -> List[str]:
    """从文本中提取已在 entity_cache 中存在的实体名（按出现顺序）。"""
    found = []
    for name in entity_cache:
        if name in text:
            found.append((text.index(name), name))
    found.sort(key=lambda x: x[0])
    return [name for _, name in found]
