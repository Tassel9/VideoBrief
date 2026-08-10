# DocFlow Small-to-Big 句子窗口检索 — 实施方案

日期：2026-06-27

> 文档定位：Small-to-Big 检索的详细实施方案，包含阶段划分、技术选型、文件级改动清单、关键代码设计和测试策略。
> 何时阅读：开始实施 R-S2B01 ~ R-S2B07 任一需求时阅读。
> 不负责：不重复需求定义；需求背景和验收标准见 `../requirements/SMALL_TO_BIG_RETRIEVAL_REQUIREMENT.md`。
> 关联文档：本方案是 `RAG_UPGRADE_PLAN.md` Phase 9 的展开版本；Phase 9 在此文档中作为阶段入口保留，详细实施步骤以本文档为准。

---

## 1. 总体策略

### 1.1 实施原则

1. **增量叠加，不推倒重来**：现有 `index_document()` 和 `search()` 保留不变，新增 `index_document_sentence_window()` 和 `search(expand_to_parent=True)` 作为可选路径。
2. **双模式共存**：允许同一 ChromaDB collection 中同时存在句子索引（`indexing_mode=sentence_window`）和老 chunk 索引（`indexing_mode=chunk`），通过 metadata 字段区分。
3. **灰度开关**：所有新行为通过环境变量控制，默认关闭。`SENTENCE_WINDOW_INDEXING_ENABLED=0` 时行为与当前完全一致。
4. **失败降级不中断**：Redis 父块查不到 → 回退返回句子；切分器异常 → 降级为普通 chunk 模式；ChromaDB 写入失败 → 走现有重试/死信链路。
5. **评测驱动**：每个 Phase 完成后用 R-RAG07 的 100 case 评测套件验证，输出 `small_to_big` variant 行到对比报告。

### 1.2 阶段划分

```text
Phase S2B-1   🔴 未开始    句子切分器 (R-S2B01)       ← core/sentence_window_chunker.py + 单元测试
Phase S2B-2   🔴 未开始    双粒度入库 (R-S2B02)        ← DocumentKnowledgeBase + DocumentWorker 改造
Phase S2B-3   🔴 未开始    检索展开 (R-S2B03)           ← search() 父块展开 + Redis 回源
Phase S2B-4   🔴 未开始    窗口扩展 (R-S2B04)           ← 前后相邻父块上下文
Phase S2B-4.5 🔴 未开始    Token 预算管线 (R-S2B07)     ← 全量保留父块 + trim_rag_context 全局预算 + 整条丢弃
Phase S2B-5   🔴 未开始    共存降级 + 迁移脚本 (R-S2B05) ← 灰度开关 + CLI 重建工具
Phase S2B-6   🔴 未开始    量化评测 (R-S2B06)           ← 100 case eval + 对比报告
```

---

## 2. Phase S2B-1：句子切分器

**对应需求**：R-S2B01
**目标**：实现 `core/sentence_window_chunker.py`，将文档按"段落→句子"两层切分，建立句子到父块的映射。

### 2.1 文件变更

| 操作 | 文件 | 说明 |
|------|------|------|
| 新增 | `core/sentence_window_chunker.py` | 核心切分逻辑 |
| 新增 | `tests/test_sentence_window_chunker.py` | 单元测试 |

### 2.2 关键设计

```python
# core/sentence_window_chunker.py
from __future__ import annotations

import hashlib
from typing import Dict, List, Tuple


# 默认句子分隔符：中英文句号、问号、感叹号、分号
DEFAULT_SENTENCE_SEPS = "。！？；!?;"
# 英文缩写白名单：这些词后的 "." 不是句子边界
EN_ABBREVIATIONS = frozenset({
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr",
    "vs", "etc", "inc", "ltd", "co", "corp",
    "e.g", "i.e", "a.d", "b.c", "a.m", "p.m",
})


def _is_sentence_boundary(text: str, pos: int) -> bool:
    """判断 pos 位置的句号是否是真正的句子边界（排除英文缩写）。"""
    ch = text[pos]
    if ch not in DEFAULT_SENTENCE_SEPS:
        return False

    # 中文标点永远是边界
    if ch in "。！？；":
        return True

    # 英文标点需要上下文判断
    if ch == '.':
        # 向前找最近的空白/行首
        start = pos - 1
        while start >= 0 and text[start].isalpha():
            start -= 1
        word = text[start + 1:pos].lower()
        if word in EN_ABBREVIATIONS:
            return False
        # 判断后面是空格+大写字母或换行符
        after = text[pos + 1:pos + 3]
        if after and (after[0] in ' \n\r' or (after[0].isupper() and len(after) > 1 and after[1].islower())):
            return True
        return False

    # ! ? ; 视为边界
    return True


def _split_sentences(paragraph: str) -> List[str]:
    """将段落按句子分隔符切分为句子列表。"""
    sentences: List[str] = []
    start = 0
    for i, ch in enumerate(paragraph):
        if _is_sentence_boundary(paragraph, i):
            sent = paragraph[start:i + 1].strip()
            if sent:
                sentences.append(sent)
            start = i + 1
    # 尾部残余文本
    tail = paragraph[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences if sentences else [paragraph]


def _make_hash(text: str, prefix: int = 80) -> str:
    """生成短文本的内容 hash（幂等，不依赖顺序）。"""
    return hashlib.md5(text[:prefix].encode("utf-8")).hexdigest()[:12]


def chunk_to_sentence_windows(
    text: str,
    parent_max_chars: int = 500,
) -> Tuple[List[str], List[str], Dict[str, str]]:
    """
    将文档文本拆为两层结构：句子（用于索引）+ 父块（用于 LLM 上下文）。

    Args:
        text: 原始文档文本
        parent_max_chars: 父块最大字符数。超长段落按句子边界拆分为多个父块（不截断）

    Returns:
        sentences: 句子列表，每个 ~50-100 字，用于写入 ChromaDB 向量索引
        parent_chunks: 父块列表，每个 ≤ parent_max_chars 字，用于 LLM 上下文
        sentence_to_parent: {sentence_hash: parent_chunk_hash} 映射表
    """
    clean = (text or "").strip()
    if not clean:
        return [], [], {}

    # Step 1: 按段落切分
    raw_paragraphs = [p.strip() for p in clean.split("\n") if p.strip()]

    # Step 2: 组装父块
    # - 正常段落：累积直到超过 parent_max_chars，然后开始新父块
    # - 超长段落（单段 > parent_max_chars）：按句子边界拆为多个父块
    parent_chunks: List[str] = []
    current_parent = ""
    for para in raw_paragraphs:
        # 单段落超长 → 按句子拆分为多个父块
        if len(para) > parent_max_chars:
            # 先保存当前累积的父块
            if current_parent:
                parent_chunks.append(current_parent)
                current_parent = ""
            # 将超长段落按句子切分，再按 parent_max_chars 组装
            para_sentences = _split_sentences(para)
            para_current = ""
            for sent in para_sentences:
                if len(para_current) + len(sent) + 1 > parent_max_chars and para_current:
                    parent_chunks.append(para_current)
                    para_current = sent
                else:
                    para_current = sent if not para_current else para_current + "" + sent
            if para_current:
                parent_chunks.append(para_current)
        elif len(current_parent) + len(para) + 1 > parent_max_chars and current_parent:
            parent_chunks.append(current_parent)
            current_parent = para
        else:
            current_parent = para if not current_parent else current_parent + "\n" + para
    if current_parent:
        parent_chunks.append(current_parent)

    # Step 3: 每个父块内按句子切分
    sentences: List[str] = []
    sentence_to_parent: Dict[str, str] = {}

    for parent in parent_chunks:
        parent_hash = _make_hash(parent)
        parent_sentences = _split_sentences(parent)
        for sent in parent_sentences:
            sent_hash = _make_hash(sent)
            sentences.append(sent)
            sentence_to_parent[sent_hash] = parent_hash

    return sentences, parent_chunks, sentence_to_parent
```

### 2.3 与现有 chunk_utils 的关系

```
core/chunk_utils.py          → chunk_text(text, chunk_size=600, chunk_overlap=60)
                                用于当前的扁平 chunk 模式（保留不变）

core/sentence_window_chunker.py → chunk_to_sentence_windows(text, ...)
                                    用于 Small-to-Big 模式（新增）
```

两个模块**独立共存**，不互相依赖。`DocumentKnowledgeBase` 根据 `indexing_mode` 参数选择调用哪个。

### 2.4 测试策略

| 测试场景 | 输入 | 期望输出 |
|---------|------|---------|
| 空文本 | `""` | 三个空列表 |
| 单句 | `"这是测试。"` | 1 句子, 1 父块, 映射正确 |
| 单段多句 | `"第一句。第二句。第三句。"` | 3 句子, 1 父块, 所有句子映射到同一父块 |
| 多段 | `"段落一。\n段落二。"` | 2 句子, 2 父块, 各自映射 |
| 超长句 | 1500 字无标点 | 父块按 parent_max_chars 拆分 |
| 纯英文 | `"Hello world. This is a test. Dr. Smith agrees."` | `Dr.` 后的 `.` 不切分 |
| 中英混合 | `"我们使用 Python 3.11。这是第二句。"` | `3.11` 不被误切 |

---

## 3. Phase S2B-2：双粒度入库

**对应需求**：R-S2B02
**目标**：修改入库链路，支持句子写入 ChromaDB + 父块缓存到 Redis。

### 3.1 文件变更

| 操作 | 文件 | 说明 |
|------|------|------|
| 修改 | `mcp/document_knowledge_base.py` | 新增 `index_document_sentence_window()` 方法 |
| 修改 | `workers/document_worker.py` | `_process_ingest()` 中根据 `SENTENCE_WINDOW_INDEXING_ENABLED` 选择索引模式 |
| 修改 | `.env.example` | 新增环境变量 |

### 3.2 DocumentKnowledgeBase 改动

```python
# mcp/document_knowledge_base.py —— 新增方法

async def index_document_sentence_window(
    self,
    *,
    doc_id: str,
    title: str,
    file_type: str,
    text: str,
    parent_max_chars: int = 500,
    user_id: str = "legacy",
    tenant_id: str = "default",
    conv_id: str = "",
) -> List[Dict[str, Any]]:
    """
    句子窗口模式入库：句子写 ChromaDB 索引，父块写 Redis 缓存。

    与 index_document() 的区别：
    - 写入 ChromaDB 的是句子（~50-100 字），而非 600 字 chunk
    - 父块原文存入 Redis Hash，检索时按 parent_chunk_id 回源展开
    - metadata 中标记 indexing_mode="sentence_window"
    """
    from core.sentence_window_chunker import chunk_to_sentence_windows

    sentences, parent_chunks, s2p = chunk_to_sentence_windows(
        text,
        parent_max_chars=parent_max_chars,
    )
    if not sentences:
        logger.warning("document.index.no_sentences doc_id=%s", doc_id)
        return []

    # 前置清理
    self.delete_document(doc_id)

    # ── 写入父块到 Redis ──
    parent_cache_key = f"doc:{doc_id}:parents"
    index_map_key = f"doc:{doc_id}:parent_index_map"
    try:
        import redis.asyncio as redis_async
        _redis = redis_async.from_url(
            os.getenv("REDIS_URL", "redis://localhost:6379"),
            decode_responses=True,
        )
        parent_map = {}
        index_map = {}
        for i, parent in enumerate(parent_chunks):
            parent_hash = hashlib.md5(parent[:80].encode()).hexdigest()[:12]
            parent_map[parent_hash] = json.dumps({
                "text": parent,
                "parent_index": i,
                "total_parents": len(parent_chunks),
            })
            index_map[str(i)] = parent_hash
        if parent_map:
            await _redis.hset(parent_cache_key, mapping=parent_map)
        if index_map:
            await _redis.hset(index_map_key, mapping=index_map)
        parent_ttl = int(os.getenv("SENTENCE_WINDOW_PARENT_CACHE_TTL", str(86400 * 30)))
        await _redis.expire(parent_cache_key, parent_ttl)
        await _redis.expire(index_map_key, parent_ttl)
        await _redis.aclose()
    except Exception:
        logger.warning(
            "document.index.parent_cache_failed doc_id=%s, falling back to sentence-only",
            doc_id,
            exc_info=True,
        )

    # ── 写入句子到 ChromaDB ──
    created_at = datetime.now().isoformat()
    doc_metadata = self._metadata_contract(
        doc_id=doc_id, title=title, file_type=file_type,
        created_at=created_at, user_id=user_id,
        tenant_id=tenant_id, conv_id=conv_id,
    )

    ids, docs, metas, records = [], [], [], []
    total = len(sentences)

    for i, sent in enumerate(sentences):
        sent_hash = hashlib.md5(f"sent:{doc_id}:{i}:{sent[:80]}".encode()).hexdigest()
        chroma_id = f"sent_{sent_hash}"
        ids.append(chroma_id)
        docs.append(sent)
        metadata = dict(doc_metadata)
        metadata.update({
            "source_type": "document_chunk",
            "indexing_mode": "sentence_window",
            "sentence_index": i,
            "total_sentences": total,
            "parent_chunk_id": s2p.get(
                hashlib.md5(sent[:80].encode()).hexdigest()[:12], ""
            ),
            "chunk_index": i,  # 保留兼容字段，实际语义为 sentence_index
            "total_chunks": len(parent_chunks),
        })
        metas.append(self._clean_metadata(metadata))
        records.append({
            "id": sent_hash,
            "chroma_id": chroma_id,
            "sentence_index": i,
            "parent_chunk_id": metadata["parent_chunk_id"],
            "text_preview": sent[:240],
        })

    self._collection.add(ids=ids, documents=docs, metadatas=metas)
    logger.info("Indexed document %s (sentence_window): %s sentences in %s parents",
                doc_id, total, len(parent_chunks))
    return records
```

### 3.3 DocumentWorker 改动

在 `_process_ingest()` 的索引阶段，根据环境变量选择模式：

```python
# workers/document_worker.py —— _process_ingest() 中索引部分改动

# 原代码（Phase S2B-2 之前）:
chunks = self._kb.index_document(
    doc_id=doc_id, title=..., file_type=..., text=...,
    ...
)

# 改为:
import os as _os
if _os.getenv("SENTENCE_WINDOW_INDEXING_ENABLED", "0") == "1":
    chunks = await self._kb.index_document_sentence_window(
        doc_id=doc_id, title=..., file_type=..., text=...,
        ...
    )
else:
    chunks = self._kb.index_document(
        doc_id=doc_id, title=..., file_type=..., text=...,
        ...
    )
```

### 3.4 环境变量

```bash
# .env.example 新增
# Small-to-Big 句子窗口索引 (Phase S2B-2)
# 1=句子级写入 ChromaDB + 父块缓存 Redis; 0=传统 600 字 chunk 模式
SENTENCE_WINDOW_INDEXING_ENABLED=0

# 父块最大字符数（超限按句子边界再拆）
SENTENCE_WINDOW_PARENT_MAX_CHARS=500

# 父块 Redis 缓存 TTL（秒）
SENTENCE_WINDOW_PARENT_CACHE_TTL=2592000
```

---

## 4. Phase S2B-3：检索时父块展开

**对应需求**：R-S2B03
**目标**：修改 `DocumentKnowledgeBase.search()`，在向量检索命中后自动展开父块。

### 4.1 文件变更

| 操作 | 文件 | 说明 |
|------|------|------|
| 修改 | `mcp/document_knowledge_base.py` | `search()` 增加 `expand_to_parent` 参数 + 父块展开逻辑 |

### 4.2 关键设计

```python
# mcp/document_knowledge_base.py —— search() 方法增强

def search(
    self,
    query: str,
    top_k: int = 5,
    doc_id: Optional[str] = None,
    min_score: float = 0.3,
    expand_to_parent: bool = True,     # 新增：是否展开父块
    window_size: int = 1,               # 新增：窗口扩展（Phase S2B-4），默认前后各1个父块
    user_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
    conv_id: Optional[str] = None,
    allowed_doc_ids: Optional[List[str]] = None,
    allowed_media_ids: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """
    语义检索文档片段。

    当 expand_to_parent=True 且检索结果包含 indexing_mode=sentence_window 的条目时：
    1. 在 Redis 中查找对应的父块原文
    2. 用父块替换句子原文
    3. 同一父块的多个句子命中时，去重保留最高分
    """
    # ... 现有检索逻辑（与当前代码一致）...
    items = self._items_from_results(results, threshold=threshold)
    # ... 媒体过滤 / 排序 ...

    # ── Phase S2B-3: 父块展开 ──
    if expand_to_parent and _os.getenv("SENTENCE_WINDOW_SEARCH_ENABLED", "0") == "1":
        items = self._expand_to_parent_chunks(items, window_size=window_size, top_k=requested_top_k)

    return self._dedupe_results(items)[:requested_top_k]


def _expand_to_parent_chunks(
    self,
    items: List[Dict[str, Any]],
    window_size: int = 0,
    top_k: int = 5,
) -> List[Dict[str, Any]]:
    """
    将句子窗口检索结果展开为父块。

    步骤：
    1. 按 indexing_mode 分流：sentence_window 模式走展开，其他模式原样返回
    2. 按 parent_chunk_id 去重：同一父块的多个句子只保留最高分
    3. 批量查 Redis 取父块原文
    4. Redis 未命中 → 回退返回原始句子
    """
    import redis
    import json as _json

    expanded: List[Dict[str, Any]] = []
    sentence_items: List[Dict[str, Any]] = []

    for item in items:
        meta = item.get("metadata", {})
        if meta.get("indexing_mode") == "sentence_window":
            sentence_items.append(item)
        else:
            expanded.append(item)  # 老 chunk 模式，原样保留

    if not sentence_items:
        return expanded

    # Step 1: 按 parent_chunk_id 去重，保留最高分
    parent_best: Dict[str, Dict[str, Any]] = {}
    for item in sentence_items:
        meta = item.get("metadata", {})
        pid = meta.get("parent_chunk_id", "")
        doc_id = meta.get("doc_id", "")
        if not pid:
            expanded.append(item)  # 无 parent_chunk_id → 降级原样返回
            continue
        key = f"{doc_id}:{pid}"
        if key not in parent_best or item.get("score", 0) > parent_best[key].get("score", 0):
            parent_best[key] = item

    # Step 2: 按 doc_id 分组，批量查 Redis
    from collections import defaultdict
    doc_parents: Dict[str, List[str]] = defaultdict(list)
    for key, item in parent_best.items():
        doc_id = item.get("metadata", {}).get("doc_id", "")
        pid = item.get("metadata", {}).get("parent_chunk_id", "")
        doc_parents[doc_id].append(pid)

    try:
        _redis = redis.from_url(
            os.getenv("REDIS_URL", "redis://localhost:6379"),
            decode_responses=True,
        )
        for doc_id, pid_list in doc_parents.items():
            cache_key = f"doc:{doc_id}:parents"
            try:
                parent_data = _redis.hmget(cache_key, pid_list)
            except Exception:
                parent_data = [None] * len(pid_list)

            for pid, raw in zip(pid_list, parent_data):
                key = f"{doc_id}:{pid}"
                item = parent_best[key]
                if raw:
                    try:
                        parent_obj = _json.loads(raw)
                        parent_text = parent_obj.get("text", "")
                        parent_index = parent_obj.get("parent_index", 0)
                        total_parents = parent_obj.get("total_parents", 0)
                        if parent_text:
                            item["content"] = parent_text
                            item["metadata"]["expanded_from_sentence"] = True
                            item["metadata"]["parent_index"] = parent_index
                            item["metadata"]["total_parents"] = total_parents
                    except (_json.JSONDecodeError, TypeError):
                        pass  # 解析失败 → 保留原始句子
                expanded.append(item)
        _redis.close()
    except Exception:
        logger.warning("Parent chunk expansion failed, falling back to raw sentences",
                       exc_info=True)
        expanded.extend(sentence_items)  # Redis 不可用 → 降级返回所有句子

    return expanded
```

### 4.3 降级路径

```
┌─ 检索命中句子 ─────────────────────────────────────────────────┐
│                                                                  │
│  metadata.indexing_mode == "sentence_window" ?                  │
│     │                                                            │
│     ├─ YES → parent_chunk_id 存在 ?                              │
│     │         ├─ YES → Redis 可用 ?                               │
│     │         │         ├─ YES → HMGET 命中 ?                     │
│     │         │         │         ├─ YES → ✅ 返回父块原文         │
│     │         │         │         └─ NO  → ⚠️ 返回原始句子         │
│     │         │         └─ NO  → ⚠️ 返回所有原始句子               │
│     │         └─ NO  → ⚠️ 返回原始句子（按 chunk 模式处理）        │
│     └─ NO  → 老 chunk 模式 ──→ ✅ 原样返回（行为不变）             │
│                                                                  │
└──────────────────────────────────────────────────────────────────┘
```

---

## 5. Phase S2B-4：窗口上下文扩展

**对应需求**：R-S2B04
**目标**：在父块展开的基础上，附加前后相邻父块，提供更完整的上下文。

### 5.1 文件变更

| 操作 | 文件 | 说明 |
|------|------|------|
| 修改 | `mcp/document_knowledge_base.py` | `_expand_to_parent_chunks()` 增加窗口扩展逻辑 |

### 5.2 关键设计

```python
# 在 _expand_to_parent_chunks() 中追加窗口扩展逻辑
# 注意：窗口父块全量保留不做截断，token 预算由 Phase S2B-4.5 统一控制

def _assemble_window_context(
    *,
    redis_client,
    doc_id: str,
    parent_index: int,
    total_parents: int,
    window_size: int,
    index_data: Dict[str, str],
) -> str:
    """
    组装窗口上下文：命中父块 + 前后 window_size 个邻居父块。

    所有父块全量保留，不做截断。返回拼接后的完整文本。
    顺序：前置邻居 → 命中父块 → 后置邻居（按文档原始顺序）。

    window_size=1 → 返回 [parent_{i-1}] + [parent_i] + [parent_{i+1}] 拼接文本
    """
    import json as _json

    if window_size <= 0 or total_parents <= 1:
        return ""

    cache_key = f"doc:{doc_id}:parents"

    # 计算窗口范围
    start = max(0, parent_index - window_size)
    end = min(total_parents - 1, parent_index + window_size)

    # 按文档顺序排列：前置邻居 → 命中父块 → 后置邻居
    ordered_pids = []
    for idx in range(start, end + 1):
        pid = index_data.get(str(idx))
        if pid:
            ordered_pids.append(pid)

    if not ordered_pids:
        return ""

    try:
        raw_texts = redis_client.hmget(cache_key, ordered_pids)
    except Exception:
        return ""

    parts = []
    for raw in (raw_texts or []):
        if not raw:
            continue
        try:
            obj = _json.loads(raw)
            text = obj.get("text", "")
            if text:
                parts.append(text)
        except (_json.JSONDecodeError, TypeError):
            pass

    return "\n\n".join(parts).strip()
```

### 5.3 窗口扩展的存储依赖

`_assemble_window_context()` 通过 `doc:{doc_id}:parent_index_map`（`{parent_index → parent_chunk_id}` 映射）按序号反查父块。该映射已在 Phase S2B-2 的 `index_document_sentence_window()` 中与父块数据一同写入 Redis，无需额外步骤。

---

## 5.5. Phase S2B-4.5：Token 预算管线

**对应需求**：R-S2B07
**目标**：确保父块展开 + 窗口扩展后的上下文总量不超 LLM token 预算，且不因 `MAX_CHUNK_CHARS=600` 把展开后的父块重新切碎。

### 5.5.1 核心原则：检索时绝不截断父块

Small-to-Big 展开后上下文体积暴涨。但**父块是 LLM 理解的最小完整单元**——截断父块等于丢弃可能包含关键信息的后半段。因此：

- **入库时** `parent_max_chars=500` 通过**拆分段落**（而非截断）控制父块大小
- **检索时**父块全量保留，不做任何截断
- **预算不够** → 整条丢弃低分命中，不砍残高分命中

### 5.5.2 文件变更

| 操作 | 文件 | 说明 |
|------|------|------|
| 修改 | `mcp/document_knowledge_base.py` | `_expand_to_parent_chunks()` 最终版：全量保留父块 + 窗口组装（调用 `_assemble_window_context`，定义见 Phase S2B-4 §5.2）+ 按 score 排序后交由 `trim_rag_context` 控制全局预算 |
| 修改 | `mcp/tool_manager.py` | `trim_rag_context()` 识别 expanded parent，不套用 `MAX_CHUNK_CHARS` 硬截断 |
| 新增 | `tests/test_sentence_window_budget.py` | 预算管线单元测试 |

### 5.5.3 关键设计

**Step 1 — `trim_rag_context()` 改造：expanded parent 不受单条截断**

```python
# mcp/tool_manager.py —— trim_rag_context() 中单条截断逻辑修改

# expanded parent 不受 MAX_CHUNK_CHARS 约束
# 父块在入库时已通过 parent_max_chars 控制大小，检索时全量保留
is_expanded = chunk.get("metadata", {}).get("expanded_from_sentence") is True
if not is_expanded and len(content) > max_chunk_chars:
    content = content[:max_chunk_chars] + "…"
# expanded parent 按实际长度估算 token，不做单条硬截断
```

**Step 2 — `_expand_to_parent_chunks()` 全量保留 + 全局预算**

```python
# mcp/document_knowledge_base.py —— 最终版 _expand_to_parent_chunks()

def _expand_to_parent_chunks(
    self,
    items: List[Dict[str, Any]],
    window_size: int = 0,
    top_k: int = 5,
) -> List[Dict[str, Any]]:
    """
    将句子窗口检索结果展开为父块。

    核心原则：
    - 父块全量保留，不做任何截断
    - 窗口邻居全量保留，不做任何截断
    - token 预算由下游 trim_rag_context() 通过整条丢弃来控制
    """
    import json as _json
    import redis

    # ── 分流 ──
    expanded: List[Dict[str, Any]] = []
    sentence_items: List[Dict[str, Any]] = []
    for item in items:
        if item.get("metadata", {}).get("indexing_mode") == "sentence_window":
            sentence_items.append(item)
        else:
            expanded.append(item)

    if not sentence_items:
        return expanded

    # ── 父块去重（同 parent_chunk_id 保留最高分）──
    parent_best: Dict[str, Dict[str, Any]] = {}
    for item in sentence_items:
        meta = item.get("metadata", {})
        pid = meta.get("parent_chunk_id", "")
        doc_id = meta.get("doc_id", "")
        if not pid:
            expanded.append(item)
            continue
        key = f"{doc_id}:{pid}"
        if key not in parent_best or item.get("score", 0) > parent_best[key].get("score", 0):
            parent_best[key] = item

    # ── 批量取 Redis 父块 ──
    from collections import defaultdict
    doc_parents: Dict[str, List[str]] = defaultdict(list)
    for key, item in parent_best.items():
        doc_id = item.get("metadata", {}).get("doc_id", "")
        pid = item.get("metadata", {}).get("parent_chunk_id", "")
        doc_parents[doc_id].append(pid)

    try:
        _redis = redis.from_url(
            os.getenv("REDIS_URL", "redis://localhost:6379"),
            decode_responses=True,
        )

        for doc_id, pid_list in doc_parents.items():
            cache_key = f"doc:{doc_id}:parents"
            index_key = f"doc:{doc_id}:parent_index_map"
            try:
                parent_data = _redis.hmget(cache_key, pid_list)
                index_data = _redis.hgetall(index_key) if window_size > 0 else {}
            except Exception:
                parent_data = [None] * len(pid_list)
                index_data = {}

            for pid, raw in zip(pid_list, parent_data):
                key = f"{doc_id}:{pid}"
                item = parent_best[key]
                if not raw:
                    expanded.append(item)  # Redis 未命中 → 降级返回句子
                    continue

                try:
                    parent_obj = _json.loads(raw)
                    parent_text = parent_obj.get("text", "")
                    parent_index = parent_obj.get("parent_index", 0)
                    total_parents = parent_obj.get("total_parents", 0)
                except (_json.JSONDecodeError, TypeError):
                    expanded.append(item)
                    continue

                if not parent_text:
                    expanded.append(item)
                    continue

                # ── 窗口上下文组装（全量保留，不做截断）──
                # _assemble_window_context 定义见 Phase S2B-4 §5.2
                if window_size > 0 and index_data:
                    window_text = _assemble_window_context(
                        redis_client=_redis,
                        doc_id=doc_id,
                        parent_index=parent_index,
                        total_parents=total_parents,
                        window_size=window_size,
                        index_data=index_data,
                    )
                    # 窗口文本可能为空（如 index_data 不完整），回退到父块
                    combined = window_text if window_text else parent_text
                else:
                    combined = parent_text

                item["content"] = combined
                item["metadata"]["expanded_from_sentence"] = True
                item["metadata"]["parent_index"] = parent_index
                item["metadata"]["total_parents"] = total_parents
                expanded.append(item)

        _redis.close()
    except Exception:
        logger.warning("Parent chunk expansion failed, falling back", exc_info=True)
        expanded.extend(sentence_items)

    # ── 按 score 降序排序（下游 trim_rag_context 按此顺序做预算控制）──
    expanded.sort(
        key=lambda x: x.get("raw_similarity_score", x.get("score", 0)),
        reverse=True,
    )
    return expanded
```

**Step 3 — 全局预算由 `trim_rag_context()` 控制**

展开后的结果列表按 score 降序排列，进入 `trim_rag_context()`：

```text
展开后结果（已按 score 降序）:
  hit_1 (score=0.92): 父块 + 窗口 = 1200 chars ≈ 600 tokens
  hit_2 (score=0.85): 父块 + 窗口 = 900 chars ≈ 450 tokens
  hit_3 (score=0.71): 父块 = 500 chars ≈ 250 tokens
  hit_4 (score=0.63): 父块 = 480 chars ≈ 240 tokens
  hit_5 (score=0.55): 父块 = 450 chars ≈ 225 tokens
  总计: 3530 chars ≈ 1765 tokens ✅ 在 2048 预算内

另一个场景:
  hit_1: 1500 chars, hit_2: 1400 chars, hit_3: 1300 chars, ...
  总计 > 2048 tokens
  → trim_rag_context 从 hit_5 开始丢弃 → hit_4 → ...
  → 最少保留 3 条（或直到预算内）
  → 被丢弃的命中记录日志: hit_dropped_due_to_budget
```

**`trim_rag_context()` 中 expanded parent 的特殊处理**：

```python
# mcp/tool_manager.py —— trim_rag_context() 末尾追加

# 极端情况：仅剩 1 条 expanded parent 且其单条就超过总预算
# → 保留该条，但在末尾追加省略说明，提示用户还有其他相关片段被省略
if len(trimmed) == 1 and trimmed[0].get("metadata", {}).get("expanded_from_sentence"):
    sole_content = trimmed[0].get("content", "")
    if len(sole_content) // 2 > max_tokens:
        trimmed[0]["content"] = (
            sole_content
            + "\n\n[注：为控制上下文长度，已省略其他相关片段。"
            + "可缩小查询范围或指定文档以获取更精确的结果。]"
        )
        logger.warning(
            "single_expanded_parent_exceeds_budget chars=%s tokens_est=%s budget=%s",
            len(sole_content), len(sole_content) // 2, max_tokens,
        )
```

### 5.5.4 与现有 `trim_rag_context()` 的集成点

| 维度 | 老 chunk 模式 | Small-to-Big expanded parent |
|------|-------------|---------------------------|
| 单条截断 | `MAX_CHUNK_CHARS=600` 硬切 | **不受限**（父块全量保留） |
| token 估算 | `len(content) // 2` | 同左，content 是完整父块+窗口 |
| 去重 | 按 content[:120] hash | 同一父块已在展开阶段去重 |
| 最少保留 | 3 条 | 同左（极端情况可降到 1 条） |
| 超预算丢弃 | 按 score 从低到高丢 | 同左，整条丢弃（不截断） |

### 5.5.5 降级路径总览

```
检索命中句子
  │
  ├─ Redis 不可用 → 返回原始句子（token 小，安全）
  │
  ├─ Redis 可用，父块取到 → 父块全量保留
  │     │
  │     ├─ window_size=0 → 返回命中父块（全量）
  │     └─ window_size>0 → 调用 _assemble_window_context()
  │           │
  │           ├─ index_data 完整 → 返回命中父块 + 窗口邻居（全量）
  │           └─ index_data 缺失 → 回退返回命中父块（全量）
  │
  └─ 全部展开结果 → trim_rag_context(MAX_RAG_CONTEXT_TOKENS=2048)
       │
       ├─ 总量 ≤ 2048 tokens → 全部注入 LLM context ✅
       └─ 总量 > 2048 tokens → 按 score 从低到高整条丢弃
            │
            ├─ 丢弃后 ≤ 预算 → 注入 ✅
            └─ 丢弃到仅剩 1 条仍超预算（极端情况）→ 注入该条 +
               "[注：为控制上下文长度，已省略其他相关片段]"
```

### 5.5.6 极端情况处理

| 场景 | 概率 | 处理 |
|------|------|------|
| 单父块 > 整个预算 | 极低（入库时 parent_max_chars=500 ≈ 250 tokens，远小于 2048） | 全量保留该父块，丢弃其他所有命中，附加省略说明 |
| 所有父块总和在预算内 | 常见 | 全部注入，无任何截断 |
| 多个高分命中竞争预算 | 常见 | 按 score 从低到高整条丢弃，日志记录被丢弃的 doc_id 和 score |

### 5.5.7 测试策略

| 测试场景 | 输入 | 期望行为 |
|---------|------|---------|
| 所有父块在预算内 | 3 条 expanded parent 共 1500 chars | 全部保留，无截断，无丢弃 |
| 超预算丢弃低分 | 5 条 expanded parent 共 5000 chars, MAX_RAG_CONTEXT_TOKENS=2048 | score 最低的 2 条被整条丢弃，日志记录 `hit_dropped_due_to_budget` |
| 单条极端长度 | 1 条 expanded parent 5000 chars | 全量保留（极端但不截断），附加省略说明 |
| 老 chunk 模式不受影响 | metadata 无 expanded_from_sentence | trim_rag_context 行为不变（MAX_CHUNK_CHARS=600 截断仍生效） |
| expanded parent 不被 CHUNK_CHARS 约束 | content 800 chars, expanded_from_sentence=True | 不做 600 字截断，全量保留 |
| Redis 不可用降级 | Redis 连接拒绝 | 返回原始句子，不做展开 |

---

## 6. Phase S2B-5：共存降级 + 迁移脚本

**对应需求**：R-S2B05
**目标**：保证新旧模式平滑共存，提供 CLI 重建工具。

### 6.1 文件变更

| 操作 | 文件 | 说明 |
|------|------|------|
| 新增 | `scripts/migrate_to_sentence_window.py` | CLI 迁移脚本 |
| 修改 | `.env.example` | 新增 `SENTENCE_WINDOW_SEARCH_ENABLED` |

### 6.2 迁移脚本设计

```bash
# 预览模式：显示将重建的文档数量和预计句子数
python scripts/migrate_to_sentence_window.py --dry-run

# 单文档重建
python scripts/migrate_to_sentence_window.py --doc-id <doc_id> --yes

# 全量重建
python scripts/migrate_to_sentence_window.py --all --yes

# 限制文档长度（超大文档跳过句子窗口模式，降级为普通 chunk）
python scripts/migrate_to_sentence_window.py --all --yes --max-doc-chars 100000
```

```python
# scripts/migrate_to_sentence_window.py 核心逻辑
async def migrate_document(doc: dict, kb: DocumentKnowledgeBase, store: DocumentStore):
    doc_id = doc["doc_id"]
    text = extract_document_text(doc["file_path"])

    # 超长文档降级为普通 chunk 模式（避免 ChromaDB 条目爆炸）
    if len(text) > MAX_DOC_CHARS:
        logger.info("Document %s too long (%s chars), skipping sentence window mode",
                    doc_id, len(text))
        return {"doc_id": doc_id, "mode": "chunk", "reason": "too_long"}

    # 清理旧索引
    kb.delete_document(doc_id)

    # 按句子窗口模式重建
    await kb.index_document_sentence_window(
        doc_id=doc_id,
        title=doc["title"],
        file_type=doc["file_type"],
        text=text,
        user_id=doc.get("user_id", "legacy"),
        tenant_id=doc.get("tenant_id", "default"),
    )
    return {"doc_id": doc_id, "mode": "sentence_window", "reason": "migrated"}
```

### 6.3 降级开关汇总

| 环境变量 | 默认值 | 作用范围 | 说明 |
|---------|--------|---------|------|
| `SENTENCE_WINDOW_INDEXING_ENABLED` | `0` | Worker 入库 | 控制新入库文档是否使用句子窗口模式 |
| `SENTENCE_WINDOW_SEARCH_ENABLED` | `0` | 检索链路 | 控制检索时是否做父块展开。即使索引是句子模式，关闭后仍返回原始句子 |
| `SENTENCE_WINDOW_PARENT_MAX_CHARS` | `500` | 入库切分 | 父块最大字符数（超长段落按句子边界拆分为多个父块，不截断） |
| `MAX_RAG_CONTEXT_TOKENS` | `2048` | 检索展开 | 全局 RAG token 预算（复用现有变量）。超预算时整条丢弃低分命中 |

---

## 7. Phase S2B-6：量化评测

**对应需求**：R-S2B06
**目标**：用 100 case 评测套件验证 Small-to-Big 模式的检索和生成效果。

### 7.1 评测方法

复用 `scripts/run_rag_quant_eval.py`（R-RAG07），新增 `small_to_big` 和 `small_to_big_window` 两个 variant：

```bash
# 基线：当前 hybrid_rewrite_rerank 模式
python scripts/run_rag_quant_eval.py --variant hybrid_rewrite_rerank

# Small-to-Big：句子索引 + 父块展开（不含窗口扩展）
python scripts/run_rag_quant_eval.py --variant small_to_big

# Small-to-Big + 窗口：句子索引 + 父块展开 + 前后各 1 父块窗口
python scripts/run_rag_quant_eval.py --variant small_to_big_window

# 生成对比报告
python scripts/compare_rag_quant_reports.py
```

### 7.2 评测环境

- 使用独立的 ChromaDB PersistentClient（`data/chroma_eval/`），不污染生产数据
- 评测文档从 `evaluation/test_docs/` 加载，按 `sentence_window` 模式重建索引
- Redis 父块缓存使用独立的 Redis DB（`REDIS_URL` 的 `/1` 数据库）或 mock

### 7.3 预期提升（基于业界数据）

| 指标 | 当前 (hybrid_rewrite_rerank) | 目标 (small_to_big) | 目标 (small_to_big_window) |
|------|------|------|------|
| Context Precision@5 | 0.2980 | ≥ 0.40 | ≥ 0.45 |
| Precision@5 | 0.2420 | ≥ 0.32 | ≥ 0.35 |
| Context Recall@5 | 0.9617 | ≥ 0.95 | ≥ 0.96 |
| NDCG@5 | TBD | 提升 ≥ 5pp | 提升 ≥ 8pp |
| MRR@5 | 0.9178 | ≥ 0.92 | ≥ 0.93 |
| Faithfulness | 1.0000 | ≥ 0.98 | ≥ 0.98 |

> 注意：以上目标值是从业界 SentenceWindowNodeParser 的效果推导的估计值，实际以评测结果为准。若 Context Precision@5 提升 < 5pp，需分析原因（如中文句子边界切分质量、父块大小选择等）并记录到报告。

---

## 8. 上线检查清单

在上线到生产环境前，必须确认以下事项：

- [ ] Phase S2B-6 评测通过：Context Precision@5 ≥ 0.40，Context Recall@5 ≥ 0.95
- [ ] 索引条目数评估：典型文档从 N 个 600 字 chunk 变为 M 个句子，M/N 比值在 3-8 倍范围内
- [ ] ChromaDB 查询延迟无显著退化（P99 < 500ms）
- [ ] Redis 父块缓存内存占用在预算内（估算：文档数 × 平均父块数 × 500 字 × 2 bytes/char × 1.5 JSON 开销）
- [ ] 降级路径已测试：Redis 不可用、无 parent_chunk_id 的老数据、ChromaDB 无 sentence_window 条目
- [ ] Token 预算管线已端到端验证：展开后上下文在各种 top_k/window_size 组合下不超 MAX_RAG_CONTEXT_TOKENS
- [ ] 整条丢弃逻辑已触发验证：构造超预算场景，确认低分命中被整条丢弃（日志 `hit_dropped_due_to_budget`），高分命中父块完整保留
- [ ] Expanded parent 不被 MAX_CHUNK_CHARS=600 二次截断（通过检查返回 content 长度 > 600 来验证）
- [ ] 极端场景验证：单条父块 > 整个预算时全量保留 + 附加省略说明，不崩溃
- [ ] `SENTENCE_WINDOW_INDEXING_ENABLED=0` 时所有行为与当前完全一致
- [ ] 监控指标已配置：句子索引文档数、父块展开命中率、Redis 缓存命中率

---

## 9. 后续演进：向命题级索引过渡

Small-to-Big 是命题级索引（R-RAG16）的前置步骤。两者的关系：

```
Phase S2B (本文档)           → Phase 10 (RAG_UPGRADE_PLAN.md §12)
句子级索引 + 父块展开           → 命题级索引（LLM 提取原子事实）
────────────────────────────────────────────────────────────────
- 句子切分是确定性的（规则）     - 命题提取需要 LLM（有成本）
- 句子保留原文表述               - 命题是自包含的原子事实
- 父块是段落窗口                 - 父块可以跨段落（同一事实的多个来源）
- 适用：所有文档                 - 适用：需要精确事实检索的场景
```

Small-to-Big 落地后，命题级索引可以复用其"父块展开 + Redis 缓存"的基础设施，只需替换"句子切分器 → 命题提取器"。
