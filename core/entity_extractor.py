"""实体提取器 — L1 规则提取 + L2 LLM 深度提取（R-MT02）"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


@dataclass
class EntityRecord:
    """会话级实体记录。"""
    name: str
    type: str
    aliases: List[str] = field(default_factory=list)
    last_referenced_at: float = 0.0
    occurrence_count: int = 1
    source_chunk_ref: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


# ── L1 正则模式（制度编号 / 文档编号 / 日期 / 金额 / 百分比 / 手机 / 邮箱）──
L1_PATTERNS = [
    ("regulation_id", re.compile(r'ZD-\d{4}-\d{3}')),
    ("doc_id",        re.compile(r'[A-Z]{2,8}-\d{4,8}')),
    ("date_iso",      re.compile(r'\d{4}-\d{2}-\d{2}')),
    ("money_cny",     re.compile(r'人民币?\s*[\d,]+\.?\d*\s*[万元亿]')),
    ("percentage",    re.compile(r'[\d.]+\s*%\s*(以[上下])?')),
    ("phone_cn",      re.compile(r'1[3-9]\d{9}')),
    ("email",         re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')),
]


def extract_entities_l1(text: str) -> List[EntityRecord]:
    """L1 快速提取：正则匹配确定型实体。延迟目标 < 5ms。"""
    results: List[EntityRecord] = []
    seen: set = set()
    now = time.time()

    for entity_type, pattern in L1_PATTERNS:
        for match in pattern.finditer(text):
            name = match.group(0).strip()
            if name in seen:
                continue
            seen.add(name)
            rec = EntityRecord(
                name=name,
                type=entity_type,
                last_referenced_at=now,
            )
            # 为制度编号自动生成别名（去掉 ZD- 前缀）
            if entity_type == "regulation_id":
                rec.aliases.append(name.replace("ZD-", ""))
            results.append(rec)

    logger.debug("entity_extract_l1 count=%d text_len=%d", len(results), len(text))
    return results


async def extract_entities_l2(
    client: Any,
    model: str,
    text: str,
    *,
    timeout: float = 3.0,
) -> List[EntityRecord]:
    """L2 深度提取：LLM 识别复杂实体（人名/产品名/项目名）+ 生成别名。

    延迟目标 < 500ms，有超时保底，失败返回空列表。
    """
    prompt = (
        "从以下文本中提取关键实体，返回 JSON 数组。\n"
        "每个实体包含: name(规范名称), type(实体类型), aliases(常见简称/指代词列表)。\n\n"
        f"文本:\n{text[:2000]}\n\n"
        '返回格式: [{"name": "ZD-2024-003", "type": "制度", "aliases": ["那个制度", "003号文件"]}]\n'
        "如果没有实体，返回 []。"
    )

    try:
        import asyncio as _asyncio
        resp = await _asyncio.wait_for(
            client.messages.create(
                model=model, max_tokens=300, temperature=0.0,
                messages=[{"role": "user", "content": prompt}],
            ),
            timeout=timeout,
        )
        raw = resp.content[0].text
        s, e = raw.find("["), raw.rfind("]") + 1
        if s >= 0 and e > s:
            data = json.loads(raw[s:e])
            now = time.time()
            return [
                EntityRecord(
                    name=item.get("name", ""),
                    type=item.get("type", "unknown"),
                    aliases=item.get("aliases", []),
                    last_referenced_at=now,
                )
                for item in data if item.get("name")
            ]
    except Exception as ex:
        logger.debug("entity_extract_l2_failed reason=%s", ex)

    return []
