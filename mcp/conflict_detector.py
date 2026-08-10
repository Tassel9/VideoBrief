"""
知识冲突检测器 —— Layer 1 规则匹配 + Layer 2 LLM 语义判断。

用法:
    detector = ConflictDetector(client=llm_client)
    conflicts = await detector.detect(chunks, query="项目预算是多少？")
    # conflicts: List[Dict] — 空列表表示无冲突
"""
from __future__ import annotations

import asyncio
import json as _json
import logging
import os
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ── 冲突类型枚举 ────────────────────────────────────────────────────────

CONFLICT_NUMBER = "数字矛盾"        # 同一指标的数值不一致
CONFLICT_CONCLUSION = "结论冲突"     # 对同一事项得出相反结论
CONFLICT_SCOPE = "范围不一致"        # 对同一事物的描述范围不同
CONFLICT_DEFINITION = "术语定义冲突"  # 同一术语有不同定义


class ConflictDetector:
    """LLM 驱动的知识冲突检测器。

    两层检测策略：
    1. Layer 1（规则层，同步，<10ms）：结构化字段（数字、日期、枚举）的正则匹配
    2. Layer 2（LLM 层，异步，≤3s）：语义级矛盾的轻量模型判断
    """

    # Layer 1：数字提取正则（v1 使用领域关键词前缀；v2 可扩展为通用数字提取 + NER）
    # Group 1 = 主题关键词（预算/费用/...），Group 2 = 数值
    _NUMBER_PATTERN = re.compile(
        r'(预算|费用|金额|成本|价格|数量|人数|比例|限额|阈值|天数|周期|期限|版本号?)\D{0,10}?(\d[\d,.]*)',
    )
    _NUMBER_CONTEXT_PATTERN = re.compile(
        r'(超过|不超过|至少|最多|大于|小于|不低于|不高于|约为|约|大约|正好|刚好)',
    )

    # Layer 1：结论性短语
    # 使用否定预查避免"不建议""不可行"中的正向词被误匹配
    _CONCLUSION_POSITIVE = re.compile(
        r'(?<!不)(可行|通过|支持|建议|推荐|允许|合规|符合|满足|适用)',
    )
    _CONCLUSION_NEGATIVE = re.compile(
        r'(不可行|不通过|不支持|不建议|不推荐|不允许|不合规|不符合|不满足|不适用|禁止)',
    )

    # Layer 1：范围/枚举提取
    _SCOPE_PATTERN = re.compile(
        r'(支持|包含|覆盖|适用于|限于|包括)[：:\s]*([^。；\n]+)',
    )

    def __init__(self, client=None, model: str = ""):
        self._client = client
        self._model = model or os.getenv("CONFLICT_DETECT_MODEL", "deepseek-v4-flash")
        self._timeout_s = float(os.getenv("CONFLICT_DETECT_TIMEOUT_S", "3"))
        self._min_chunks = int(os.getenv("CONFLICT_DETECT_MIN_CHUNKS", "3"))

    # ── 公共接口 ──────────────────────────────────────────────────────────

    async def detect(
        self,
        chunks: List[Dict[str, Any]],
        query: str = "",
    ) -> List[Dict[str, Any]]:
        """检测检索片段间的矛盾，返回冲突列表。"""
        if len(chunks) < self._min_chunks:
            return []

        # Layer 1: 规则层（同步，快速）
        rule_conflicts = self._detect_by_rules(chunks, query)
        if rule_conflicts:
            logger.info(
                "conflict_detect.rule_hit count=%d types=%s",
                len(rule_conflicts),
                [c["type"] for c in rule_conflicts],
            )
            return rule_conflicts

        # Layer 2: LLM 层（异步，有超时保护）
        if self._client is None:
            return []

        try:
            llm_conflicts = await asyncio.wait_for(
                self._detect_by_llm(chunks, query),
                timeout=self._timeout_s,
            )
            if llm_conflicts:
                logger.info(
                    "conflict_detect.llm_hit count=%d types=%s",
                    len(llm_conflicts),
                    [c["type"] for c in llm_conflicts],
                )
            return llm_conflicts
        except asyncio.TimeoutError:
            logger.warning("conflict_detect.llm_timeout after %.1fs", self._timeout_s)
            return []
        except Exception:
            logger.warning("conflict_detect.llm_error", exc_info=True)
            return []

    # ── Layer 1: 规则检测 ────────────────────────────────────────────────

    def _detect_by_rules(
        self, chunks: List[Dict[str, Any]], query: str
    ) -> List[Dict[str, Any]]:
        """基于正则和字段比对的确定性冲突检测。

        注意：四种冲突类型中，数字矛盾、结论冲突、范围不一致由 Layer 1 规则检测；
        术语定义冲突因涉及语义理解，主要由 Layer 2 LLM 检测。
        """
        conflicts: List[Dict[str, Any]] = []
        conflicts.extend(self._detect_number_conflicts(chunks))
        conflicts.extend(self._detect_conclusion_conflicts(chunks))
        conflicts.extend(self._detect_scope_conflicts(chunks))
        return self._deduplicate_conflicts(conflicts)

    def _detect_number_conflicts(
        self, chunks: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """检测同一主题下数值不一致的冲突。

        分组策略：以主题关键词（预算/费用/...，来自 regex group 1）为一级分组键，
        上下文修饰词（超过/不超过/...）为二级辅助信号。
        """
        conflicts: List[Dict[str, Any]] = []
        entries: List[Dict] = []

        for i, chunk in enumerate(chunks):
            text = self._chunk_text(chunk)
            for match in self._NUMBER_PATTERN.finditer(text):
                subject_keyword = match.group(1)
                num_str = match.group(2).replace(",", "")
                try:
                    num_val = float(num_str)
                except ValueError:
                    continue

                full = match.group(0)  # e.g. "预算不得超过 50,000"
                # 在关键词与数字之间的文本中查找修饰词
                middle = full[len(subject_keyword):-len(num_str)] if num_str else full[len(subject_keyword):]
                ctx_match = self._NUMBER_CONTEXT_PATTERN.search(middle)
                modifier = ctx_match.group(1) if ctx_match else ""

                entries.append({
                    "chunk_idx": i,
                    "subject": subject_keyword,
                    "modifier": modifier,
                    "num_val": num_val,
                    "num_str": match.group(2),
                    "chunk": chunk,
                })

        for a in entries:
            for b in entries:
                if a["chunk_idx"] >= b["chunk_idx"]:
                    continue
                if (
                    a["subject"] == b["subject"]
                    and a["modifier"] == b["modifier"]
                    and b["num_val"] != 0
                ):
                    diff_ratio = abs(a["num_val"] - b["num_val"]) / abs(b["num_val"])
                    if diff_ratio > 0.05:
                        desc = (
                            f"同一主题'{a['subject']}'"
                            + (f"（{a['modifier']}）" if a["modifier"] else "")
                            + f"对应数值不一致: {a['num_str']} vs {b['num_str']}"
                        )
                        conflicts.append(self._build_conflict(
                            CONFLICT_NUMBER, a["chunk"], b["chunk"],
                            description=desc, field=a["subject"],
                            detection_method="rule",
                        ))
        return conflicts

    def _detect_conclusion_conflicts(
        self, chunks: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """检测对同一事项得出相反结论的冲突。"""
        conflicts: List[Dict[str, Any]] = []
        pos_chunks: List[Dict] = []
        neg_chunks: List[Dict] = []

        for i, chunk in enumerate(chunks):
            text = self._chunk_text(chunk)
            if self._CONCLUSION_POSITIVE.search(text) and not self._CONCLUSION_NEGATIVE.search(text):
                pos_chunks.append({"idx": i, "chunk": chunk})
            elif self._CONCLUSION_NEGATIVE.search(text) and not self._CONCLUSION_POSITIVE.search(text):
                neg_chunks.append({"idx": i, "chunk": chunk})

        for pos in pos_chunks:
            for neg in neg_chunks:
                if pos["idx"] >= neg["idx"]:
                    continue
                pos_text = self._chunk_text(pos["chunk"])
                neg_text = self._chunk_text(neg["chunk"])
                common_words = self._common_keywords(pos_text, neg_text)
                if len(common_words) >= 3:
                    conflicts.append(self._build_conflict(
                        CONFLICT_CONCLUSION, pos["chunk"], neg["chunk"],
                        description=f"对同一主题得出相反结论（共同关键词: {', '.join(common_words[:5])})",
                        detection_method="rule",
                    ))
        return conflicts

    def _detect_scope_conflicts(
        self, chunks: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """检测描述范围不一致的冲突。"""
        conflicts: List[Dict[str, Any]] = []
        scope_entries: List[Dict] = []

        for i, chunk in enumerate(chunks):
            text = self._chunk_text(chunk)
            for match in self._SCOPE_PATTERN.finditer(text):
                scope_items = self._extract_list_items(match.group(2))
                if len(scope_items) >= 2:
                    scope_entries.append({
                        "chunk_idx": i,
                        "items": set(scope_items),
                        "prefix": match.group(1),
                        "chunk": chunk,
                    })

        for a in scope_entries:
            for b in scope_entries:
                if a["chunk_idx"] >= b["chunk_idx"]:
                    continue
                if a["prefix"] == b["prefix"] and a["items"] != b["items"]:
                    only_a = a["items"] - b["items"]
                    only_b = b["items"] - a["items"]
                    if only_a or only_b:
                        conflicts.append(self._build_conflict(
                            CONFLICT_SCOPE, a["chunk"], b["chunk"],
                            description=f"'{a['prefix']}'覆盖范围不一致: "
                                        f"A 有但 B 无: {only_a}, B 有但 A 无: {only_b}",
                            detection_method="rule",
                        ))
        return conflicts

    # ── Layer 2: LLM 检测 ─────────────────────────────────────────────────

    async def _detect_by_llm(
        self, chunks: List[Dict[str, Any]], query: str
    ) -> List[Dict[str, Any]]:
        """使用轻量 LLM 进行语义级冲突检测。"""
        prompt = self._build_detection_prompt(chunks, query)
        try:
            response = await self._client.messages.create(
                model=self._model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=1024,
            )
            raw = response.content if hasattr(response, "content") else str(response)
            return self._parse_llm_response(raw, chunks)
        except Exception:
            logger.warning("conflict_detect.llm_call_failed", exc_info=True)
            return []

    def _build_detection_prompt(self, chunks: List[Dict[str, Any]], query: str) -> str:
        """构建冲突检测 prompt。"""
        formatted = []
        for i, chunk in enumerate(chunks):
            meta = chunk.get("metadata", {})
            formatted.append(
                f"[片段 {i+1}]\n"
                f"来源: {meta.get('title', '未知')}\n"
                f"权威性: {meta.get('source_authority', 'unknown')}\n"
                f"日期: {meta.get('doc_date', '未知')}\n"
                f"内容: {self._chunk_text(chunk)[:500]}\n"
            )

        return f"""对比以下文档片段，识别其中存在的矛盾或冲突。

{f'用户问题：{query}' if query else ''}

文档片段：
{chr(10).join(formatted)}

请识别以下类型的冲突：
- 数字矛盾（同一指标的数值不一致）
- 结论冲突（对同一事项得出相反结论）
- 范围不一致（对同一事物的描述范围不同）
- 术语定义冲突（同一术语有不同定义）

返回 JSON 数组（无冲突返回空数组 []）：
[{{"type": "数字矛盾|结论冲突|范围不一致|术语定义冲突",
   "chunk_a": 片段编号,
   "chunk_b": 片段编号,
   "description": "具体矛盾描述"}}]

只返回 JSON 数组，不要添加任何其他文字。"""

    def _parse_llm_response(
        self, raw: str, chunks: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """解析 LLM 返回的冲突 JSON。"""
        try:
            start = raw.find("[")
            end = raw.rfind("]")
            if start == -1 or end == -1:
                return []
            data = _json.loads(raw[start:end + 1])
        except (_json.JSONDecodeError, TypeError):
            logger.warning("conflict_detect.parse_failed raw=%s", raw[:200])
            return []

        conflicts = []
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                chunk_a_idx = int(item.get("chunk_a", 0)) - 1
                chunk_b_idx = int(item.get("chunk_b", 0)) - 1
            except (ValueError, TypeError):
                continue
            if 0 <= chunk_a_idx < len(chunks) and 0 <= chunk_b_idx < len(chunks):
                conflicts.append(self._build_conflict(
                    item.get("type", "未知冲突"),
                    chunks[chunk_a_idx],
                    chunks[chunk_b_idx],
                    description=item.get("description", ""),
                    detection_method="llm",
                ))
        return conflicts

    # ── 辅助方法 ──────────────────────────────────────────────────────────

    @staticmethod
    def _chunk_text(chunk: Dict[str, Any]) -> str:
        return chunk.get("content") or chunk.get("text") or ""

    @staticmethod
    def _chunk_meta(chunk: Dict[str, Any]) -> Dict[str, Any]:
        return chunk.get("metadata", {})

    @staticmethod
    def _build_conflict(
        conflict_type: str,
        chunk_a: Dict[str, Any],
        chunk_b: Dict[str, Any],
        *,
        description: str = "",
        field: str = "",
        detection_method: str = "rule",
    ) -> Dict[str, Any]:
        """构造标准冲突报告条目。"""
        meta_a = ConflictDetector._chunk_meta(chunk_a)
        meta_b = ConflictDetector._chunk_meta(chunk_b)
        return {
            "type": conflict_type,
            "field": field,
            "chunks": [
                {
                    "chunk_id": meta_a.get("doc_id", "") + f":{meta_a.get('chunk_index', 0)}",
                    "doc_id": meta_a.get("doc_id", ""),
                    "title": meta_a.get("title", ""),
                    "source_authority": meta_a.get("source_authority", "unknown"),
                    "doc_date": meta_a.get("doc_date", ""),
                    "text_preview": ConflictDetector._chunk_text(chunk_a)[:200],
                },
                {
                    "chunk_id": meta_b.get("doc_id", "") + f":{meta_b.get('chunk_index', 0)}",
                    "doc_id": meta_b.get("doc_id", ""),
                    "title": meta_b.get("title", ""),
                    "source_authority": meta_b.get("source_authority", "unknown"),
                    "doc_date": meta_b.get("doc_date", ""),
                    "text_preview": ConflictDetector._chunk_text(chunk_b)[:200],
                },
            ],
            "description": description,
            "detection_method": detection_method,
        }

    @staticmethod
    def _common_keywords(text_a: str, text_b: str, min_len: int = 2) -> List[str]:
        """提取两段文本的共同关键词（简单实现：按字符 n-gram 分词）。"""
        words_a = set(text_a[i:i+min_len] for i in range(len(text_a)-min_len+1))
        words_b = set(text_b[i:i+min_len] for i in range(len(text_b)-min_len+1))
        return list(words_a & words_b)

    @staticmethod
    def _extract_list_items(text: str) -> List[str]:
        """从文本中提取列表项（逗号/顿号/分号分隔）。"""
        return [item.strip() for item in re.split(r'[，,、;；]', text) if item.strip()]

    @staticmethod
    def _deduplicate_conflicts(conflicts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """按冲突类型 + chunk 对去重。"""
        seen = set()
        unique = []
        for c in conflicts:
            chunk_ids = tuple(sorted(
                ch["chunk_id"] for ch in c.get("chunks", [])
            ))
            key = (c["type"], chunk_ids)
            if key not in seen:
                seen.add(key)
                unique.append(c)
        return unique
