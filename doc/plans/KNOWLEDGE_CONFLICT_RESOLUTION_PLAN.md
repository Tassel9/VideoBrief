# DocFlow 知识冲突处理 — 实施方案

日期：2026-07-03

> 文档定位：DocFlow 知识冲突检测与消解全链路的详细实施方案，包含阶段划分、文件级改动清单、代码示例和测试策略。
> 何时阅读：开始实施 R-KCR01 ~ R-KCR06 任一需求时阅读。
> 不负责：不重复需求定义；需求背景和验收标准见 `../requirements/KNOWLEDGE_CONFLICT_RESOLUTION_REQUIREMENT.md`。
> 关联方案：本方案是 `RAG_UPGRADE_PLAN.md` Phase 4（Agentic RAG 增强）中 R-RAG04/05 的细化实施方案。

---

## 1. 总体策略

### 1.1 实施原则

1. **渐进式叠加，不破坏现有链路**：加权和冲突检测作为可选层插入现有检索→rerank→prompt 链路，可通过环境变量独立开关。
2. **每 Phase 可独立上线**：Phase 1（元数据 + 加权）完成后即可部署，Phase 2（冲突检测）叠加，Phase 3（前端 + 审核）为增强。
3. **失败降级不中断**：任何新组件异常时，自动回退到已有路径——加权失败回退原始排序，冲突检测失败回退无冲突。
4. **评测可量化**：复用现有 RAG 量化评测框架的冲突检测 10 case，实施后对比 Precision 和冲突召回变化。

### 1.2 阶段划分

```text
Phase 1   ✅ 已完成   元数据增强 + 权威性时效性加权    (R-KCR01, R-KCR02)
Phase 2   ✅ 已完成   冲突检测 + Prompt 注入           (R-KCR03, R-KCR04)
Phase 3   ✅ 已完成   全链路透传 + 审核工具            (R-KCR05, R-KCR06)
```

### 1.3 环境变量总览

```bash
# ── 加权配置 ──
RAG_AUTHORITY_WEIGHTS='{"official":1.0,"draft":0.7,"community":0.6,"archived":0.4,"unknown":0.8}'
RAG_RECENCY_HALFLIFE_DAYS=180          # 时效性半衰期（天）
RAG_RECENCY_MIN_WEIGHT=0.3             # 时效性衰减下限
RAG_AUTHORITY_BOOST_ENABLED=true       # 加权总开关

# ── 冲突检测配置 ──
CONFLICT_DETECT_ENABLED=true           # 冲突检测总开关
CONFLICT_DETECT_TIMEOUT_S=3            # LLM 层超时（秒）
CONFLICT_DETECT_MIN_CHUNKS=3           # 最少 chunk 数触发检测
CONFLICT_DETECT_MODEL=deepseek-v4-flash  # 检测用轻量模型（传入 ConflictDetector 构造函数，未直接读环境变量）
```

---

## 2. Phase 1：元数据增强 + 权威性时效性加权

**对应需求**：R-KCR01, R-KCR02
**目标**：统一索引入口元数据契约；检索结果按权威性和时效性加权排序。
**预计工作量**：1.5d

### 2.1 文件改动清单

| 文件 | 改动 | 说明 |
|---|---|---|
| `mcp/document_knowledge_base.py` | 修改 `index_document()` 参数校验；新增 `_apply_authority_boost()` | 索引入口强制元数据；加权逻辑 |
| `mcp/knowledge_base.py` | 修改 `add_documents()` 参数校验；新增 `_apply_authority_boost()` | 同上，全局知识库路径（改动镜像 `document_knowledge_base.py`） |
| `mcp/hybrid_retriever.py` | 在 `search()` 返回前调用 `_apply_authority_boost()` | 混合检索入口集成（确保 RRF 融合结果也经过加权） |
| `api/main.py` | `knowledge_hybrid_handler()` 接受 `prefer_recent` 参数 | API 层透传 |
| `scripts/backfill_doc_metadata.py` | **新增** | 已有文档元数据回填 |
| `tests/test_authority_boost.py` | **新增** | 加权逻辑单元测试 |

### 2.2 核心实现

#### 2.2.1 元数据校验（R-KCR01）

在 `DocumentKnowledgeBase.index_document()` 和 `KnowledgeBase.add_documents()` 入口处调用 `_validate_metadata_contract()` 校验元数据，校验通过后再写入 ChromaDB：

```python
# 在 index_document() / add_documents() 中调用示例：
# doc_date, source_authority, version, status = _validate_metadata_contract(
#     doc_date=doc_date, source_authority=source_authority,
#     version=version, status=status,
# )
# 然后用规范化后的值写入 metadata

# mcp/document_knowledge_base.py — 校验函数定义

VALID_AUTHORITIES = {"official", "draft", "community", "archived", "unknown"}
VALID_STATUSES = {"active", "draft", "expired", "archived", "unknown"}

def _validate_metadata_contract(
    *,
    doc_date: str,
    source_authority: str,
    version: str,
    status: str,
) -> tuple:
    """校验并规范化元数据字段。缺失时使用安全默认值并告警。

    Returns:
        (doc_date, source_authority, version, status) — 规范化后的四元组
    """
    warnings: Dict[str, str] = {}

    if not doc_date or doc_date == "unknown":
        doc_date = datetime.now().isoformat()
        warnings["doc_date"] = "missing, using current time"

    if source_authority not in VALID_AUTHORITIES:
        old = source_authority
        source_authority = _infer_authority(source_authority)  # 根据上传来源推断（见下方说明）
        warnings["source_authority"] = f"invalid '{old}', inferred '{source_authority}'"

    if status not in VALID_STATUSES:
        old = status
        status = "active"
        warnings["status"] = f"invalid '{old}', defaulting to 'active'"

    if warnings:
        logger.warning("metadata contract warnings: %s", warnings)

    return doc_date, source_authority, version or "unknown", status


def _infer_authority(raw: str) -> str:
    """根据上下文推断 source_authority。

    推断规则（按优先级）：
    - 系统内置/预置文档 → "official"
    - API 上传无明确标记 → "unknown"
    - 含"草稿"/"draft"关键字 → "draft"
    - 含"归档"/"archive"关键字 → "archived"
    - 其余 → "unknown"

    具体实现时通过调用上下文（如是否来自 upload API）判断。
    """
    raw_lower = (raw or "").lower()
    if "草稿" in raw_lower or "draft" in raw_lower:
        return "draft"
    if "归档" in raw_lower or "archive" in raw_lower:
        return "archived"
    return "unknown"
```

#### 2.2.2 权威性 + 时效性加权（R-KCR02）

```python
# mcp/document_knowledge_base.py — 新增方法

# 默认权威权重（可通过环境变量 RAG_AUTHORITY_WEIGHTS 覆盖）
_DEFAULT_AUTHORITY_WEIGHTS: Dict[str, float] = {
    "official": 1.0,
    "draft": 0.7,
    "community": 0.6,
    "archived": 0.4,
    "unknown": 0.8,
}

def _load_authority_weights() -> Dict[str, float]:
    """从环境变量加载权威权重配置。"""
    import json as _json
    raw = os.getenv("RAG_AUTHORITY_WEIGHTS", "")
    if not raw:
        return dict(_DEFAULT_AUTHORITY_WEIGHTS)
    try:
        custom = _json.loads(raw)
        merged = dict(_DEFAULT_AUTHORITY_WEIGHTS)
        merged.update(custom)
        return merged
    except (_json.JSONDecodeError, TypeError):
        logger.warning("invalid RAG_AUTHORITY_WEIGHTS, using defaults")
        return dict(_DEFAULT_AUTHORITY_WEIGHTS)


def _apply_authority_boost(
    items: List[Dict[str, Any]],
    *,
    prefer_recent: bool = True,
) -> List[Dict[str, Any]]:
    """对检索结果应用权威性和时效性加权。

    加权公式: boosted_score = raw_similarity_score × authority_weight × recency_weight

    - authority_weight: 根据 source_authority 查表
    - recency_weight: 指数衰减 0.5^(days_old / halflife)，最小不低于 min_weight
    - 原始 score 字段不变，新增 boosted_score 字段
    - 返回按 boosted_score 降序排列的结果
    """
    if not items:
        return items

    authority_weights = _load_authority_weights()
    halflife_days = float(os.getenv("RAG_RECENCY_HALFLIFE_DAYS", "180"))
    min_recency = float(os.getenv("RAG_RECENCY_MIN_WEIGHT", "0.3"))

    now = datetime.now()
    for item in items:
        meta = item.get("metadata", {})

        # 1. 权威性权重
        authority = meta.get("source_authority", "unknown")
        auth_w = authority_weights.get(authority, authority_weights["unknown"])

        # 2. 时效性权重（指数衰减）
        recency_w = 1.0
        if prefer_recent:
            # 优先取 item 顶层 doc_date（由 _items_from_results 填充），回退到 metadata
            doc_date_str = item.get("doc_date") or meta.get("doc_date") or meta.get("created_at", "")
            if doc_date_str and doc_date_str != "unknown":
                try:
                    doc_date = datetime.fromisoformat(doc_date_str.replace("Z", "+00:00"))
                    # 处理时区感知的 datetime
                    if doc_date.tzinfo is not None:
                        doc_date = doc_date.replace(tzinfo=None)
                    days_old = max(0, (now - doc_date).days)
                    recency_w = max(min_recency, 0.5 ** (days_old / halflife_days))
                except (ValueError, TypeError):
                    recency_w = 1.0

        # 3. 计算 boosted_score（使用 raw_similarity_score 保持语义一致性）
        base_score = float(item.get("raw_similarity_score", item.get("score", 0)))
        item["boosted_score"] = round(base_score * auth_w * recency_w, 6)
        item["authority_weight"] = round(auth_w, 3)
        item["recency_weight"] = round(recency_w, 3)
        # 保留原始 score 不变，供下游参考

    return sorted(items, key=lambda x: x.get("boosted_score", 0), reverse=True)
```

#### 2.2.3 集成到检索链路

```python
# mcp/document_knowledge_base.py — search() 方法末尾集成

def search(self, query: str, top_k: int = 5, min_score: float = 0.3,
           prefer_recent: bool = True) -> List[Dict[str, Any]]:
    # ... 现有检索逻辑 ...
    items = self._items_from_results(results, threshold=threshold)

    # R-KCR02: 权威性 + 时效性加权（可通过环境变量关闭）
    if os.getenv("RAG_AUTHORITY_BOOST_ENABLED", "true").lower() != "false":
        try:
            items = self._apply_authority_boost(items, prefer_recent=prefer_recent)
        except Exception:
            logger.warning("authority boost failed, falling back to original order", exc_info=True)
            # 降级：不做加权，保持原始排序

    return items[:top_k]
```

#### 2.2.4 已有数据回填脚本

```python
# scripts/backfill_doc_metadata.py（新增）

"""
回填已有文档的 metadata 字段（doc_date, source_authority, version, status）。

用法:
    python scripts/backfill_doc_metadata.py --dry-run     # 预览
    python scripts/backfill_doc_metadata.py               # 执行回填
    python scripts/backfill_doc_metadata.py --doc-id xxx  # 指定文档
"""
```

### 2.3 测试要点

| 测试场景 | 预期结果 |
|---|---|
| `source_authority=official` 的 chunk 排在同分数 `draft` chunk 前面 | `boosted_score` official > draft |
| 两年前文档的 `recency_weight` 接近 `RAG_RECENCY_MIN_WEIGHT` | `recency_weight ≈ 0.3` |
| 今天的文档 `recency_weight ≈ 1.0` | `recency_weight > 0.99` |
| `prefer_recent=False` 时所有 `recency_weight=1.0` | 时效性加权不生效 |
| `RAG_AUTHORITY_BOOST_ENABLED=false` 时加权不执行 | 原始排序不变 |
| 无 `doc_date` 的 chunk `recency_weight=1.0` | 不因缺字段报错 |
| 自定义 `RAG_AUTHORITY_WEIGHTS` JSON 覆盖默认权重 | 配置生效 |
| `index_document()` 缺 `source_authority` 时自动推断 | 日志告警，写入推断值 |

---

## 3. Phase 2：冲突检测 + Prompt 注入

**对应需求**：R-KCR03, R-KCR04
**目标**：检索后识别矛盾 chunk；冲突报告注入 LLM prompt。
**预计工作量**：2.5d

### 3.1 文件改动清单

| 文件 | 改动 | 说明 |
|---|---|---|
| `mcp/conflict_detector.py` | **新增** | 冲突检测器核心实现（Layer 1 规则 + Layer 2 LLM） |
| `agents/base.py` | 修改 `_build_system_prompt()` | 注入冲突处理指令 + 冲突报告 |
| `agents/synthesis_agent.py` | 修改 `SynthesisResult` | 新增 `conflict_report` 字段 |
| `mcp/hybrid_retriever.py` | 在 rerank 后调用冲突检测（同 document_skills 模式） | 确保混合检索路径也触发冲突检测 |
| `mcp/document_skills.py` | `search_handler()` 调用冲突检测 | 文档检索路径集成 |
| `tests/test_conflict_detector.py` | **新增** | 冲突检测单元测试 |
| `tests/test_conflict_prompt_injection.py` | **新增** | Prompt 注入测试 |

### 3.2 核心实现

#### 3.2.1 冲突检测器（R-KCR03）

```python
# mcp/conflict_detector.py（新增）

"""
知识冲突检测器 —— Layer 1 规则匹配 + Layer 2 LLM 语义判断。

用法:
    detector = ConflictDetector(client=llm_client)
    conflicts = await detector.detect(chunks, query="项目预算是多少？")
    # conflicts: List[Dict] — 空列表表示无冲突
"""

import asyncio
import json as _json
import logging
import os
import re
from datetime import datetime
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
    # 注意：当前关键词列表为示例集，生产环境应通过配置文件或环境变量扩展。
    # 未被关键词覆盖的数字冲突由 Layer 2 LLM 兜底检测。
    # Group 1 = 主题关键词（预算/费用/...），Group 2 = 数值
    _NUMBER_PATTERN = re.compile(
        r'(预算|费用|金额|成本|价格|数量|人数|比例|限额|阈值|天数|周期|期限|版本号?)\D{0,10}?(\d[\d,.]*)',
    )
    # 与数字相关的上下文词（"超过"、"不超过"、"至少"、"最多"等）
    _NUMBER_CONTEXT_PATTERN = re.compile(
        r'(超过|不超过|至少|最多|大于|小于|不低于|不高于|约为|约|大约|正好|刚好)',
    )

    # Layer 1：结论性短语（用于结论冲突检测）
    _CONCLUSION_POSITIVE = re.compile(
        r'(可行|通过|支持|建议|推荐|允许|合规|符合|满足|适用)',
    )
    _CONCLUSION_NEGATIVE = re.compile(
        r'(不可行|不通过|不支持|不建议|不推荐|不允许|不合规|不符合|不满足|不适用|禁止)',
    )

    # Layer 1：范围/枚举提取
    _SCOPE_PATTERN = re.compile(
        r'(支持|包含|覆盖|适用于|限于|包括)[：:\s]*([^。；\n]+)',
    )

    def __init__(self, client=None, model: str = "deepseek-v4-flash"):
        self._client = client          # AsyncLLMClient，Layer 2 用
        self._model = model
        self._timeout_s = float(os.getenv("CONFLICT_DETECT_TIMEOUT_S", "3"))
        self._min_chunks = int(os.getenv("CONFLICT_DETECT_MIN_CHUNKS", "3"))

    async def detect(
        self,
        chunks: List[Dict[str, Any]],
        query: str = "",
    ) -> List[Dict[str, Any]]:
        """检测检索片段间的矛盾，返回冲突列表。

        Args:
            chunks: 检索结果列表，每项需含 content/text、metadata（含 doc_id/title/source_authority/doc_date）
            query: 用户原始问题（可选，用于提高检测精度）

        Returns:
            冲突列表，无冲突时为空列表
        """
        if len(chunks) < self._min_chunks:
            return []

        # ── Layer 1: 规则层（同步，快速）─────────────────────────────
        rule_conflicts = self._detect_by_rules(chunks, query)

        # 如果规则层已经发现明确冲突，不再走 LLM 层（节省成本）
        if rule_conflicts:
            logger.info(
                "conflict_detect.rule_hit count=%d types=%s",
                len(rule_conflicts),
                [c["type"] for c in rule_conflicts],
            )
            return rule_conflicts

        # ── Layer 2: LLM 层（异步，有超时保护）────────────────────────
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

        # 1. 数字冲突检测
        num_conflicts = self._detect_number_conflicts(chunks)
        conflicts.extend(num_conflicts)

        # 2. 结论冲突检测
        conclusion_conflicts = self._detect_conclusion_conflicts(chunks)
        conflicts.extend(conclusion_conflicts)

        # 3. 范围不一致检测
        scope_conflicts = self._detect_scope_conflicts(chunks, query)
        conflicts.extend(scope_conflicts)

        # 去重（按 chunks 组合去重）
        return self._deduplicate_conflicts(conflicts)

    def _detect_number_conflicts(
        self, chunks: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """检测同一主题下数值不一致的冲突。

        分组策略：以主题关键词（预算/费用/...，来自 regex group 1）为一级分组键，
        上下文修饰词（超过/不超过/...，来自 _NUMBER_CONTEXT_PATTERN）为二级辅助信号。
        同一主题下数值差异 > 5% 即视为冲突。
        """
        conflicts: List[Dict[str, Any]] = []
        entries: List[Dict] = []

        for i, chunk in enumerate(chunks):
            text = self._chunk_text(chunk)
            for match in self._NUMBER_PATTERN.finditer(text):
                subject_keyword = match.group(1)       # 如 "预算"
                num_str = match.group(2).replace(",", "")
                try:
                    num_val = float(num_str)
                except ValueError:
                    continue

                # 提取数字前的上下文修饰词（如"不超过""至少"）
                prefix = text[max(0, match.start() - 30):match.start()]
                ctx_match = self._NUMBER_CONTEXT_PATTERN.search(prefix)
                modifier = ctx_match.group(1) if ctx_match else ""

                entries.append({
                    "chunk_idx": i,
                    "subject": subject_keyword,        # 一级分组键
                    "modifier": modifier,              # 二级辅助
                    "num_val": num_val,
                    "num_str": match.group(2),
                    "chunk": chunk,
                })

        # 同一主题 + 同一修饰词 → 数值差异 > 5% → 冲突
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
                        conflicts.append(self._build_conflict(
                            CONFLICT_NUMBER,
                            a["chunk"], b["chunk"],
                            description=(
                                f"同一主题'{a['subject']}'"
                                + (f"（{a['modifier']}）" if a["modifier"] else "")
                                + f"对应数值不一致: {a['num_str']} vs {b['num_str']}"
                            ),
                            field=a["subject"],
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

        # 交叉对比
        for pos in pos_chunks:
            for neg in neg_chunks:
                if pos["idx"] >= neg["idx"]:
                    continue
                # 简单判断：两个 chunk 讨论同一主题（通过 title 或关键词重叠）
                pos_text = self._chunk_text(pos["chunk"])
                neg_text = self._chunk_text(neg["chunk"])
                common_words = self._common_keywords(pos_text, neg_text)
                if len(common_words) >= 3:
                    conflicts.append(self._build_conflict(
                        CONFLICT_CONCLUSION,
                        pos["chunk"], neg["chunk"],
                        description=f"对同一主题得出相反结论（共同关键词: {', '.join(common_words[:5])})",
                        detection_method="rule",
                    ))

        return conflicts

    def _detect_scope_conflicts(
        self, chunks: List[Dict[str, Any]], query: str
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
                            CONFLICT_SCOPE,
                            a["chunk"], b["chunk"],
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
                temperature=0.0,  # 确定性输出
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
            # 尝试提取 JSON 数组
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
                continue  # 跳过无法解析的索引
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
        """提取两段文本的共同关键词（简单实现：按字符 n-gram 分词）。

        Args:
            min_len: 最小 n-gram 长度（默认 2）
        """
        # 简单实现：提取长度 ≥ min_len 的公共子串
        # 生产环境可替换为 jieba 分词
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
```

#### 3.2.2 冲突感知 Prompt 注入（R-KCR04）

```python
# agents/base.py — _build_system_prompt() 中新增冲突处理指令块

# 在工具调用规则之后、Skill 指令之前插入
CONFLICT_HANDLING_INSTRUCTION = """
## 上下文冲突处理

你收到的上下文中可能包含 **[冲突报告]**，其中标注了来源之间存在矛盾的信息点。

处理原则：
1. **识别并显式指出冲突的存在**，说明各方来源及文档时间。
2. **如果能判断权威性**（官方文档 > 正式版 > 草稿 > 非官方整理），给出倾向性判断并说明理由。
3. **如果无法判断**，如实呈现多方观点，让用户自行决策。
4. **不要静默选择一个版本**——冲突本身可能是有价值的信息。
5. **不要忽略冲突**——即使用户只问了其中一个版本的内容，也应主动指出存在其他版本。

输出格式（有冲突时在回答末尾追加）：
---
⚠️ **信息冲突提示**
- **[冲突类型]**：具体描述
  - 来源 A：[文档名]（[权威等级]·[日期]）：观点/数值 A
  - 来源 B：[文档名]（[权威等级]·[日期]）：观点/数值 B
  - 倾向性判断：[如有]；[理由]
---
"""

# 在 _build_system_prompt() 中插入位置说明：
# 1. CONFLICT_HANDLING_INSTRUCTION（静态规则）→ 追加到 base_prompt 末尾（与其他静态规则并列）
# 2. _format_conflict_report(conflicts)（动态冲突报告）→ 插入到检索结果与用户问题之间
#    即 context 组装顺序：[检索结果] → [冲突报告（如有）] → [用户问题]


def _format_conflict_report(conflicts: List[Dict]) -> str:
    """将冲突报告格式化为 Markdown 表格，注入 LLM prompt。

    仅在有冲突时输出，无冲突时返回空字符串。
    """
    if not conflicts:
        return ""

    lines = [
        "## ⚠️ 上下文冲突报告",
        "",
        "系统检测到以下信息点在不同来源中存在冲突：",
        "",
        "| # | 冲突类型 | 描述 | 来源 A | 来源 B |",
        "|---|---------|------|--------|--------|",
    ]

    for i, c in enumerate(conflicts, 1):
        chunks = c.get("chunks", [])
        src_a = _format_chunk_source(chunks[0]) if len(chunks) > 0 else "—"
        src_b = _format_chunk_source(chunks[1]) if len(chunks) > 1 else "—"
        lines.append(
            f"| {i} | {c.get('type', '')} | {c.get('description', '')} | {src_a} | {src_b} |"
        )

    lines.extend([
        "",
        "请在回答中明确指出上述冲突，并标注各方来源。",
        "",
    ])
    return "\n".join(lines)


def _format_chunk_source(chunk: Dict) -> str:
    """格式化单个 chunk 的来源信息。"""
    title = chunk.get("title", "未知文档")
    authority = chunk.get("source_authority", "unknown")
    date = chunk.get("doc_date", "")[:10] if chunk.get("doc_date") else "未知日期"
    authority_label = {"official": "🏛️ 官方", "draft": "📝 草稿",
                       "community": "👥 社区", "archived": "📦 归档"}.get(authority, "❓ 未知")
    return f"[{authority_label}] {title} ({date})"
```

#### 3.2.3 集成到检索链路

```python
# mcp/document_skills.py — search_handler() 集成

# 模块级单例（懒加载）
_conflict_detector: Optional[ConflictDetector] = None

def get_conflict_detector(client=None) -> ConflictDetector:
    """获取 ConflictDetector 单例。首次调用时需传入 LLM client。"""
    global _conflict_detector
    if _conflict_detector is None:
        from mcp.conflict_detector import ConflictDetector
        _conflict_detector = ConflictDetector(client=client)
    return _conflict_detector


async def search_handler(self, query: str, top_k: int = 5, ...):
    # ... 现有检索 + 混合检索 + rerank 逻辑 ...

    # R-KCR03: 冲突检测（在 rerank 之后、返回之前）
    conflicts = []
    if os.getenv("CONFLICT_DETECT_ENABLED", "true").lower() != "false":
        try:
            detector = get_conflict_detector()  # 单例
            conflicts = await detector.detect(final_items, query=query)
        except Exception:
            logger.warning("conflict detection failed, continuing", exc_info=True)

    return {
        "items": final_items,
        "conflicts": conflicts,    # R-KCR05: 全链路透传
        ...
    }
```

### 3.3 测试要点

| 测试场景 | 预期结果 |
|---|---|
| 两个 chunk 分别说"预算 50,000"和"预算 65,000" | Layer 1 命中，返回数字矛盾 |
| 一个 chunk 说"方案可行"，另一个说"方案不可行"，且有 ≥3 个共同关键词 | Layer 1 命中，返回结论冲突 |
| 一个 chunk 说"支持 A/B/C"，另一个说"支持 A/B" | Layer 1 命中，返回范围不一致 |
| 只有 2 个 chunk 时不触发检测 | 返回空列表 |
| LLM 层超时（3s）| 返回空列表，日志告警 |
| LLM 返回非法 JSON | 返回空列表，静默降级 |
| `CONFLICT_DETECT_ENABLED=false` | 跳过检测，`conflicts=[]` |
| 无冲突时 prompt 不注入冲突报告 | `_format_conflict_report([])` 返回 `""` |
| 有冲突时 prompt 注入格式化表格 | 表格包含类型、描述、来源 A/B |

---

## 4. Phase 3：全链路透传 + 审核工具

**对应需求**：R-KCR05, R-KCR06
**目标**：metadata 从索引到前端不丢失；提供知识库审核脚本。
**预计工作量**：1.5d

### 4.1 文件改动清单

| 文件 | 改动 | 说明 |
|---|---|---|
| `api/main.py` | 修改 `/api/chat` 响应 `sources` 结构 | 新增 `source_authority`、`doc_date`、`version` |
| `frontend/src/App.tsx` 或新建来源面板组件 | 展示权威等级图标 + 时间 | 前端来源展示增强（具体组件视前端架构决定） |
| `scripts/audit_knowledge_base.py` | **新增** | 知识库审核脚本 |
| `core/route_trace.py` | 修改 trace 结构 | 新增 `conflict_detected`、`conflict_count` 字段 |

### 4.2 API 响应增强

```python
# api/main.py — /api/chat 响应 sources 增强

"sources": [
    {
        "doc_id": "xxx",
        "chunk_index": 12,
        "text_preview": "...",
        "score": 0.89,
        "source_type": "document_chunk",
        "source_authority": "official",     # R-KCR05 新增
        "doc_date": "2025-06-01",           # R-KCR05 新增
        "version": "v2.3",                  # R-KCR05 新增
    },
],
"conflicts": [                               # R-KCR05 新增（如有）
    {
        "type": "数字矛盾",
        "description": "...",
        "chunks": [...],
    },
],
```

### 4.3 审核脚本

```python
# scripts/audit_knowledge_base.py（新增）

"""
知识库过期/矛盾条目审核工具。

用法:
    python scripts/audit_knowledge_base.py --dry-run              # 预览模式
    python scripts/audit_knowledge_base.py --auto-archive         # 自动归档超期文档
    python scripts/audit_knowledge_base.py --output report.md     # 输出 Markdown 报告
    python scripts/audit_knowledge_base.py --max-age-days 180     # 自定义过期阈值

功能:
    1. 列出 status=expired 或 doc_date 超过 N 天的文档
    2. 按 title 分组，标记存在多版本的文档组
    3. 输出结构化审核报告
"""
```

### 4.4 测试要点

| 测试场景 | 预期结果 |
|---|---|
| API 响应 `sources[].source_authority` 非空 | 值 ∈ {official, draft, community, archived, unknown} |
| `--dry-run` 不修改任何数据 | 仅输出报告 |
| `--auto-archive` 将超期文档标记为 archived | 状态变更，不删除数据 |
| 同一 title 多版本被标记为"需审核" | 报告中列出所有版本及日期 |

---

## 5. 回滚与降级策略

### 5.1 功能开关

所有新功能通过环境变量独立控制，支持热关闭：

| 环境变量 | 默认值 | 关闭后行为 |
|---|---|---|
| `RAG_AUTHORITY_BOOST_ENABLED` | `true` | 检索按原始相似度排序，无加权 |
| `CONFLICT_DETECT_ENABLED` | `true` | 跳过冲突检测，`conflicts=[]`，prompt 不注入冲突报告 |

### 5.2 降级路径

```text
加权计算异常 → 回退到原始 score 排序，日志告警
              ↓
冲突检测异常 → conflicts=[]，不注入冲突报告，日志告警
              ↓
LLM 层超时   → 回退到 Layer 1 规则结果（如有），日志告警
              ↓
所有路径失败 → 等价于关闭所有新功能，不影响现有检索回答链路
```

---

## 6. 测试策略

### 6.1 单元测试

| 测试文件 | 覆盖内容 | 预计 case 数 |
|---|---|---|
| `tests/test_authority_boost.py` | 加权计算正确性、边界值、环境变量覆盖、降级行为 | 8 |
| `tests/test_conflict_detector.py` | Layer 1 四种冲突类型、Layer 2 mock、超时、空输入、降级 | 12 |
| `tests/test_conflict_prompt_injection.py` | Prompt 注入格式、无冲突时零开销、冲突报告 Markdown | 6 |

### 6.2 集成测试

- 端到端测试：上传含冲突文档 → 提问 → 验证回答中包含冲突标注
- 降级测试：关闭开关 → 验证不影响正常问答
- 性能测试：加权计算 <1ms，冲突检测 Layer 1 <10ms

### 6.3 回归测试

- 复用现有 RAG 量化评测 100 case，确保加权 + 冲突检测不降低 Recall@5
- 冲突检测 10 case 作为专项评测，验证冲突召回率 ≥ 80%

---

## 7. Definition of Done

**Phase 1（R-KCR01 + R-KCR02）**：

- [ ] 所有索引入口接受并校验完整 metadata 字段
- [ ] `_apply_authority_boost()` 单元测试全部通过
- [ ] 加权可通过 `RAG_AUTHORITY_BOOST_ENABLED=false` 关闭
- [ ] 已有文档 backfill 脚本可正常运行（dry-run 模式验证通过）
- [ ] RAG 量化评测 Recall@5 不下降

**Phase 2（R-KCR03 + R-KCR04）**：

- [ ] `ConflictDetector` Layer 1 能检测数字矛盾、结论冲突两种核心类型
- [ ] Layer 2 LLM 检测可通过 mock 验证 prompt 格式
- [ ] 超时降级验证通过
- [ ] 冲突报告正确注入 prompt（有冲突时）
- [ ] 无冲突时 prompt 不含冲突报告块（零开销）
- [ ] `CONFLICT_DETECT_ENABLED=false` 完全跳过检测

**Phase 3（R-KCR05 + R-KCR06）**：

- [ ] API 响应 `sources` 包含 `source_authority`、`doc_date`、`version`
- [ ] 前端来源面板展示权威等级和时间
- [ ] 审核脚本 `--dry-run` 输出正确
- [ ] 审核脚本 `--auto-archive` 状态变更可逆
