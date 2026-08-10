# DocFlow 多轮对话记忆增强 — 执行计划

日期：2026-06-22（最后更新：Phase A 已落地，新增 35 条单元测试 + 核心 46 条回归通过）

> 对照 `../requirements/MULTI_TURN_MEMORY_ENHANCEMENT_REQUIREMENT.md`。
> 当前状态：Phase A（A1/A2/A3）已完成；Phase B/C 待实施。

---

## 0. 必须先固定的代码事实

当前 DocFlow 的真实链路决定了本计划的切入点：

1. `memory/conversation_memory.py` 是唯一的多轮记忆管理入口。`MemoryManager.add_message()` 写入工作记忆，`get_context()` 构建完整上下文，`_compress()` 做 LLM 摘要压缩。
2. `core/embedding_factory.py` 提供 `create_embedding_function()`，返回 ChromaDB 兼容的 embedding function。R-MT01 的话题 embedding 计算必须复用此工厂，**不能引入新的 embedding 模型依赖**。
3. `mcp/tool_manager.py` 的 `rewrite_query()` 和 `search_with_rewrite()` 是查询改写入口。R-MT04 指代消解必须在 `rewrite_query()` 之前调用，确保改写器看到的是已解析的明确查询。
4. `agents/context_compactor.py` 的 `compact_message_window()` 是上下文压缩入口。R-MT03 的话题感知摘要需要与此管线配合，而不是替代它。
5. `api/main.py` 的 `/chat` 和 `/documents/chat` 端点是 MemoryManager 的调用方。所有新增功能默认通过 `MULTI_TURN_MEMORY_ENABLED` 环境变量控制开关。
6. `memory/conversation_memory.py` 当前**未 import asyncio**。A1-A3 中所有 `asyncio.create_task()` 调用都需要在文件头部加上 `import asyncio`。
7. `MemoryManager` 实例在 `api/main.py` 中创建，非模块级全局变量。A2 中 `ToolManager` 获取 `entity_cache` / `reference_stack` 需通过依赖注入，不可假设 `from memory.conversation_memory import _memory`。

---

## 1. 总览

```text
Phase A（P0 — 核心闭环，3 个新建文件 + 1 个修改文件）
  A1  关键实体实时缓存（entity_cache + L1/L2 提取 + LRU）       → R-MT02
  A2  指代消解与实体引用追踪（reference_resolver + stack）       → R-MT04
  A3  话题切换检测与旧意图清理（topic_embedding + 余弦阈值）     → R-MT01
       ── 约 4 个文件，~350 行

Phase B（P1 — 增强，1 个修改文件）
  B1  会话级摘要滚动窗口（topic_summaries + session_constraints） → R-MT03
       ── 约 1 个文件，~120 行

Phase C（P2 — 持久化）
  C1  跨会话实体生命周期管理（entity_store + 版本追踪 + TTL）   → R-MT05
       ── 约 1 个文件，~150 行
```

**依赖关系**：

```mermaid
flowchart TB
    subgraph Phase A["Phase A (P0)"]
        A1["A1: 实体缓存<br/>R-MT02"]
        A2["A2: 指代消解<br/>R-MT04"]
        A3["A3: 话题切换<br/>R-MT01"]
    end
    subgraph Phase B["Phase B (P1)"]
        B1["B1: 摘要滚动窗口<br/>R-MT03"]
    end
    subgraph Phase C["Phase C (P2)"]
        C1["C1: 跨会话实体<br/>R-MT05"]
    end

    A1 --> A2
    A3 --> B1
    A1 --> C1
```

> ⚠️ **A2 必须在 A1 之后**（指代消解依赖 entity_cache + reference_stack）。
> A1 和 A3 无相互依赖，可并行开发。
> B1 依赖 A3 的话题边界判定来生成 topic_summaries。

---

## 2. Phase A1 — 关键实体实时缓存

> 目标：`MemoryManager` 中新增会话级 `entity_cache`，实时追踪用户和 Agent 提及的关键实体。
> 需求：R-MT02
> 产出：新增 `core/entity_extractor.py`，修改 `memory/conversation_memory.py`

### ⚠️ 风险点

- L1 正则提取依赖 jieba，需确认 jieba 已安装（`requirements.txt` 已含则无需操作）
- L2 异步 LLM 提取不应阻塞消息写入；需用 `asyncio.create_task()` 或等价机制
- entity_cache 上限 50 条，LRU 淘汰逻辑需单测覆盖边界（满容量插入、同实体更新不触发淘汰）

### 2.1 新建 `core/entity_extractor.py`

**文件：** `core/entity_extractor.py`（新建）

**职责：**

- 定义 `EntityRecord` dataclass
- 提供 `extract_entities_l1(text: str) -> List[EntityRecord]`：确定性规则提取
- 提供 `extract_entities_l2(client, model, text: str) -> List[EntityRecord]`：LLM 异步提取

**实现要点：**

```python
"""实体提取器 — L1 规则提取 + L2 LLM 深度提取（R-MT02）"""
from __future__ import annotations

import re
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

@dataclass
class EntityRecord:
    name: str
    type: str
    aliases: List[str] = field(default_factory=list)
    last_referenced_at: float = 0.0
    occurrence_count: int = 1
    source_chunk_ref: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

# ── L1 正则模式（制度编号 / 日期 / 金额 / 百分比 / 邮件 / 手机）──────────
L1_PATTERNS = [
    ("regulation_id", re.compile(r'ZD-\d{4}-\d{3}')),
    ("doc_id", re.compile(r'[A-Z]{2,8}-\d{4,8}')),
    ("date_iso", re.compile(r'\d{4}-\d{2}-\d{2}')),
    ("money_cny", re.compile(r'人民币?\s*[\d,]+\.?\d*\s*[万元亿]')),
    ("percentage", re.compile(r'[\d.]+\s*%\s*(以[上下])?')),
    ("phone_cn", re.compile(r'1[3-9]\d{9}')),
    ("email", re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')),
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
            # 为制度编号自动生成别名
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
    prompt = f"""从以下文本中提取关键实体，返回 JSON 数组。
每个实体包含: name(规范名称), type(实体类型), aliases(常见简称/指代词列表)。

文本:
{text[:2000]}

返回格式: [{{"name": "ZD-2024-003", "type": "制度", "aliases": ["那个制度", "003号文件"]}}]
如果没有实体，返回 []。"""

    try:
        import asyncio
        resp = await asyncio.wait_for(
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
```

### 2.2 修改 `MemoryManager` — 集成 entity_cache

**文件：** `memory/conversation_memory.py`

**改动清单：**

| 位置 | 改动 |
|---|---|
| `__init__()` | 新增 `self._entity_cache: Dict[str, Dict[str, EntityRecord]] = {}` |
| `__init__()` | 新增 `self._reference_stack: Dict[str, List[str]] = {}`（为 A2 预置） |
| 新增 `_update_entity_cache(user_id, conv_id, text)` | L1 同步提取 → 更新 entity_cache → LRU 淘汰 |
| 新增 `_update_entity_cache_l2(user_id, conv_id, text)` | L2 异步提取，作为后台任务 |
| 新增 `resolve_entity(conv_id, mention) → Optional[EntityRecord]` | O(1) 实体查找（为 A2 预置接口） |
| `add_message()` | 在写入后调用 `_update_entity_cache()`；异步触发 `_update_entity_cache_l2()` |
| 新增 `_evict_lru_entity(conv_id)` | LRU 淘汰：删除 `last_referenced_at` 最小的实体 |

> ⚠️ **必须先在文件头部加上 `import asyncio`**——当前 `conversation_memory.py` 未导入。

**关键代码：**

```python
# ── MemoryManager.__init__() 中新增 ──
self._entity_cache: Dict[str, Dict[str, EntityRecord]] = {}
self._reference_stack: Dict[str, List[str]] = {}

# ── 新增方法 ──
def _update_entity_cache(self, user_id: str, conv_id: str, text: str) -> None:
    """L1 同步提取实体并更新缓存（add_message 中调用）。"""
    if not self._mt_enabled():
        return
    from core.entity_extractor import extract_entities_l1, EntityRecord
    entities = extract_entities_l1(text)
    cache = self._entity_cache.setdefault(conv_id, {})

    for rec in entities:
        if rec.name in cache:
            cache[rec.name].last_referenced_at = rec.last_referenced_at
            cache[rec.name].occurrence_count += 1
            # 合并别名
            for alias in rec.aliases:
                if alias not in cache[rec.name].aliases:
                    cache[rec.name].aliases.append(alias)
        else:
            if len(cache) >= self._env_int("ENTITY_CACHE_MAX_SIZE", 50):
                self._evict_lru_entity(conv_id)
            cache[rec.name] = rec
        # 推入引用栈（为 A2 预置）
        self._push_reference(conv_id, rec.name)

    logger.debug("entity_cache_update conv=%s added=%d total=%d",
                 conv_id, len(entities), len(cache))

async def _update_entity_cache_l2(self, user_id: str, conv_id: str, text: str) -> None:
    """L2 异步 LLM 深度提取（Agent 回复后触发）。"""
    if not self._mt_enabled():
        return
    if os.getenv("ENTITY_EXTRACT_L2_ENABLED", "1") in ("0", "false", "no"):
        return
    from core.entity_extractor import extract_entities_l2
    try:
        records = await extract_entities_l2(self._client, self._model, text)
    except Exception:
        return
    cache = self._entity_cache.setdefault(conv_id, {})
    for rec in records:
        if rec.name in cache:
            cache[rec.name].last_referenced_at = rec.last_referenced_at
            cache[rec.name].occurrence_count += 1
            for alias in rec.aliases:
                if alias not in cache[rec.name].aliases:
                    cache[rec.name].aliases.append(alias)
        else:
            if len(cache) >= self._env_int("ENTITY_CACHE_MAX_SIZE", 50):
                self._evict_lru_entity(conv_id)
            cache[rec.name] = rec

def resolve_entity(self, conv_id: str, mention: str) -> Optional[Any]:
    """O(1) 查找实体（先精确匹配 name，再匹配 aliases）。

    为 A2 reference_resolver 提供底层接口。
    """
    cache = self._entity_cache.get(conv_id, {})
    if mention in cache:
        return cache[mention]
    for rec in cache.values():
        if mention in rec.aliases:
            return rec
    return None

def _push_reference(self, conv_id: str, entity_name: str) -> None:
    """将实体推入引用栈（A2 依赖）。"""
    stack = self._reference_stack.setdefault(conv_id, [])
    max_depth = self._env_int("REFERENCE_STACK_MAX_DEPTH", 10)
    # 去重：如果已在栈中，移到栈顶
    if entity_name in stack:
        stack.remove(entity_name)
    stack.append(entity_name)
    if len(stack) > max_depth:
        stack.pop(0)

def _evict_lru_entity(self, conv_id: str) -> None:
    """淘汰最久未引用的实体。"""
    cache = self._entity_cache.get(conv_id, {})
    if not cache:
        return
    lru = min(cache.values(), key=lambda r: r.last_referenced_at)
    cache.pop(lru.name, None)

def _mt_enabled(self) -> bool:
    """检查多轮记忆增强总开关。"""
    return os.getenv("MULTI_TURN_MEMORY_ENABLED", "1") not in ("0", "false", "no")

@staticmethod
def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (ValueError, TypeError):
        return default
```

**`add_message()` 修改点：**

```python
# 在现有 add_message() 末尾，写入 Redis 之后追加：
async def add_message(self, user_id, conv_id, role, content, metadata=None):
    # ... 现有逻辑 ...
    self._redis.lpush(key, json.dumps({...}))
    self._redis.expire(key, 86400)

    # ── 新增：L1 实体提取 ──
    self._update_entity_cache(user_id, conv_id, content)

    # 超过压缩阈值时触发压缩
    if self._redis.llen(key) >= self.COMPRESS_AT:
        await self._compress(user_id, conv_id)

    # ── 新增：异步 L2 实体提取（user 和 assistant 消息都触发）──
    if role in (MsgRole.USER, MsgRole.ASSISTANT):
        try:
            asyncio.create_task(self._update_entity_cache_l2(user_id, conv_id, content))
        except RuntimeError:
            pass  # 无事件循环时跳过
```

### 2.3 话题切换时清空 entity_cache

在 A3 实施后，`_handle_topic_switch()` 中追加：

```python
# 清空当前会话的实体缓存
self._entity_cache.pop(conv_id, None)
self._reference_stack.pop(conv_id, None)
```

> A1 实施时如果 A3 尚未就绪，entity_cache 不清空也无害——实体随时间自然进入 LRU 淘汰。

---

## 3. Phase A2 — 指代消解与实体引用追踪

> 目标：用户查询中的指代词（"这个/那个/它/该"）自动解析为明确实体，解析后的查询替代原始查询进入检索链路。
> 需求：R-MT04
> 产出：新增 `core/reference_resolver.py`，修改 `mcp/tool_manager.py`（在 `rewrite_query()` 前调用）

### ⚠️ 风险点

- `resolve_references()` 必须在 `rewrite_query()` 之前调用，且必须同步执行（不能异步），否则会增加检索链路延迟
- 指代词词表需覆盖中文口语化表达，可通过 `REFERENCE_PATTERNS` JSON 文件扩展
- reference_stack 不足时（新会话无历史），必须优雅降级为返回原始查询

### 3.1 新建 `core/reference_resolver.py`

**文件：** `core/reference_resolver.py`（新建）

**职责：**

- 定义指代词词表
- 提供 `resolve_references(query, entity_cache, reference_stack) -> Tuple[str, List[ResolvedRef]]` 方法
- 支持 `"那个XXX"` 模式（指代 + 类别词联合解析）

**实现要点：**

```python
"""指代消解与实体引用追踪（R-MT04）"""
from __future__ import annotations

import re
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ── 指代词词表 ──
DEMONSTRATIVE_NEAR = ["这个", "此", "该", "本"]
DEMONSTRATIVE_FAR  = ["那个", "上次那个", "之前那个", "上面那个"]
PRONOUN_IT         = ["它", "其"]
PRONOUN_SEQUENCE   = ["前者", "后者"]
DEMONSTRATIVE_PREV = ["上一个", "上一个版本", "之前那个版本"]
# 合并为单一检测集合
ALL_REFERENCES = set(DEMONSTRATIVE_NEAR + DEMONSTRATIVE_FAR + PRONOUN_IT +
                     PRONOUN_SEQUENCE + DEMONSTRATIVE_PREV)

# "那个XXX" 模式：指代词 + 类别词
CATEGORIZED_REF_PATTERN = re.compile(
    r'(那个|这个|该)\s*(制度|文档|文件|报告|合同|项目|产品|版本|规则|规范|条款|字段|接口)'
)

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

    Args:
        query: 原始用户查询
        entity_cache: {规范名称: EntityRecord}，来自 MemoryManager.entity_cache[conv_id]
        reference_stack: 最近被引用的实体规范名称列表（栈顶=最新）
        recent_agent_reply: 上一条 Agent 回复（用于解析"前者/后者"）
    """
    if not entity_cache and not reference_stack:
        return query, []

    resolved: List[ResolvedRef] = []
    result = query

    # ── 1. 解析"那个XXX"模式（指代 + 类别词）──
    for match in CATEGORIZED_REF_PATTERN.finditer(result):
        category = match.group(2)
        # 在 entity_cache 中按 type 匹配最近实体
        best: Optional[Any] = None
        best_time = 0.0
        for rec in entity_cache.values():
            if rec.type == category or category in str(rec.metadata.get("category", "")):
                if rec.last_referenced_at > best_time:
                    best = rec
                    best_time = rec.last_referenced_at
        if best:
            replacement = f"{best.name} {category}"
            result = result.replace(match.group(0), replacement)
            resolved.append(ResolvedRef(
                mention=match.group(0), resolved=best.name,
                source="entity_cache", confidence=0.8,
            ))

    # ── 2. 解析"前者/后者"──
    for seq_word in PRONOUN_SEQUENCE:
        if seq_word in result and recent_agent_reply:
            # 从上一条 Agent 回复中提取前两个实体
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
                # 取 LRU 倒数第二的实体
                sorted_recs = sorted(
                    entity_cache.values(),
                    key=lambda r: r.last_referenced_at, reverse=True,
                )
                if len(sorted_recs) >= 2:
                    target = sorted_recs[1].name
            if target:
                result = result.replace(word, target)
                resolved.append(ResolvedRef(
                    mention=word, resolved=target,
                    source="reference_stack", confidence=0.7,
                ))

    # ── 5. 解析"它/其"（reference_stack[-1]，需验证类型）──
    for word in PRONOUN_IT:
        if word in result and reference_stack:
            result = result.replace(word, reference_stack[-1])
            resolved.append(ResolvedRef(
                mention=word, resolved=reference_stack[-1],
                source="reference_stack", confidence=0.6,
            ))

    if resolved:
        logger.info("reference_resolved query_len=%d resolved=%d",
                     len(query), len(resolved))

    return result, resolved


def _extract_entities_from_text(text: str, entity_cache: Dict[str, Any]) -> List[str]:
    """从文本中提取已在 entity_cache 中存在的实体名（按出现顺序）。"""
    found = []
    for name in entity_cache:
        if name in text:
            found.append((text.index(name), name))
    found.sort(key=lambda x: x[0])
    return [name for _, name in found]
```

### 3.2 修改 `mcp/tool_manager.py` — 在 rewrite 前调用

**文件：** `mcp/tool_manager.py`

**改动位置：** `search_with_rewrite()` 方法（约 L1205 行）

> ⚠️ **依赖注入要点**：`ToolManager` 无法直接 `from memory.conversation_memory import _memory`（不存在模块级全局）。
> 方案 A（推荐）：在 `ToolManager.__init__()` 新增可选参数 `memory_manager: Optional[Any] = None`，由 `api/main.py` 在创建 `_tool_manager` 时注入。
> 方案 B（临时）：在 `mcp/tool_manager.py` 中通过 `ToolContext` 透传 `conv_id`，`resolve_references()` 改为接受 `conv_id` + `memory_manager` 两个参数。
> 以下代码示例按方案 A 编写。

**现状：**
```python
async def search_with_rewrite(self, query: str, ...):
    sub_queries = await self.rewrite_query(query, n=3)
    # ... 并行检索 ...
```

**改为：** 在 `rewrite_query()` 之前插入指代消解：

```python
async def search_with_rewrite(self, query: str, ...):
    # ── 新增：指代消解（R-MT04）──
    original_query = query
    if os.getenv("REFERENCE_RESOLVE_ENABLED", "1") not in ("0", "false", "no"):
        try:
            from core.reference_resolver import resolve_references
            # 通过依赖注入获取 MemoryManager 引用（方案 A）
            mem_mgr = getattr(self, '_memory_manager', None)
            if mem_mgr is not None and hasattr(mem_mgr, '_entity_cache'):
                conv_id = getattr(self, '_current_conv_id', '')
                cache = mem_mgr._entity_cache.get(conv_id, {})
                stack = mem_mgr._reference_stack.get(conv_id, [])
                query, resolved = resolve_references(query, cache, stack)
                if resolved:
                    logger.info("reference_resolved original=%s resolved=%s items=%d",
                                 original_query[:80], query[:80], len(resolved))
        except Exception:
            pass  # 降级：保留原始查询

    sub_queries = await self.rewrite_query(query, n=3)
    # ... 并行检索 ...
```

> ⚠️ **注意**：此处 `self._current_conv_id` 需要通过 `ToolContext` 传入。如果当前 `ToolManager` 尚未暴露 conv_id，需在 A2 实施时同步在 `ToolManager.call()` 的参数中增加 `conv_id` 透传。

### 3.3 测试：参考解析器单元测试

**建议新增文件：** `tests/test_reference_resolver.py`

覆盖场景：
- 空缓存 + 空栈 → 返回原始查询
- "这个" → reference_stack[-1]
- "那个制度" → entity_cache 中 type=制度 的最近实体
- "它" → reference_stack[-1]
- "前者/后者" → agent_reply 中前两个实体
- 无匹配时保留原始查询

---

## 4. Phase A3 — 话题切换检测与旧意图清理

> 目标：`MemoryManager.add_message()` 中增加 topic embedding 余弦相似度检测，低于阈值时自动触发压缩归档。
> 需求：R-MT01
> 产出：修改 `memory/conversation_memory.py`

### ⚠️ 风险点

- embedding 计算复用 `create_embedding_function()`，需确认其返回的 EF 可直接调用 `ef([text])` 获取向量
- 首个 topic_embedding 未建立时不能误触发（会话刚开始）
- cosine_similarity 计算需自行实现（numpy 依赖），或使用纯 Python 实现避免引入重依赖
- 显式切换关键词硬匹配存在误判风险：用户说"不说这个了，继续分析 ZD-2024-003"会被判定为切换，但实际是同一话题的延续。这是设计权衡——宁可多清一次缓存，也比旧上下文污染新话题代价小。后续可通过在显式匹配时额外检查语义相似度来降低误判率。

### 4.1 修改 `MemoryManager` — 话题切换检测

**文件：** `memory/conversation_memory.py`

> ⚠️ **必须在文件头部加上 `import asyncio`**（A1 实施时一并处理）。

**改动清单：**

| 位置 | 改动 |
|---|---|
| `__init__()` | 新增 `self._topic_embedding: Dict[str, List[float]] = {}`（会话级 topic embedding） |
| 新增 `_detect_topic_switch(conv_id, text) -> bool` | 计算余弦相似度，返回是否切换 |
| 新增 `_handle_topic_switch(user_id, conv_id)` | 触发压缩 + 清空 entity_cache + 更新 topic embedding |
| 新增 `_compute_embedding(text) -> List[float]` | 调用 ChromaDB EF 生成向量 |
| 新增 `_cosine_similarity(a, b) -> float` | 纯 Python 余弦相似度 |
| `add_message()` | 在写入前调用 `_detect_topic_switch()`；切换时触发 `_handle_topic_switch()` |

**关键代码：**

```python
# ── MemoryManager.__init__() 中新增 ──
self._topic_embedding: Dict[str, List[float]] = {}  # key=conv_id, value=embedding vector
self._embedding_fn = None  # 惰性初始化

# ── 新增方法 ──

def _get_embedding_fn(self):
    """惰性获取 embedding function，复用现有工厂。"""
    if self._embedding_fn is None:
        from core.embedding_factory import create_embedding_function
        self._embedding_fn = create_embedding_function()
    return self._embedding_fn

def _compute_embedding(self, text: str) -> List[float]:
    """计算单条文本的 embedding 向量。延迟目标 < 10ms。"""
    ef = self._get_embedding_fn()
    if ef is None:
        return []
    try:
        result = ef([text])
        if isinstance(result, list) and len(result) > 0:
            vec = result[0]
            if hasattr(vec, 'tolist'):
                return vec.tolist()
            return list(vec) if isinstance(vec, (list, tuple)) else []
    except Exception as ex:
        logger.warning("topic_embedding_compute_failed reason=%s", ex)
    return []

@staticmethod
def _cosine_similarity(a: List[float], b: List[float]) -> float:
    """纯 Python 余弦相似度（不依赖 numpy）。"""
    if not a or not b or len(a) != len(b):
        return 1.0  # 无法计算时假设未切换
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(x * x for x in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 1.0
    return dot / (norm_a * norm_b)

# ── 显式话题切换信号 ──
EXPLICIT_SWITCH_PATTERNS = [
    re.compile(r'换(?:个|一[下个])?话题'),
    re.compile(r'不说这个了'),
    re.compile(r'聊点别的'),
    re.compile(r'新话题'),
    re.compile(r'换个问题'),
    re.compile(r'先不[谈说聊]'),
]

def _detect_topic_switch(self, conv_id: str, text: str) -> bool:
    """检测话题是否切换。首次调用返回 False（无历史 topic 可比较）。

    检测策略（两级）：
      1. 硬匹配：显式切换信号 → 直接返回 True
      2. 软匹配：embedding 余弦相似度 < 阈值 → 返回 True
    """
    if not self._mt_enabled():
        return False
    if os.getenv("TOPIC_SWITCH_ENABLED", "1") in ("0", "false", "no"):
        return False

    # ── 级别 1：显式话题切换信号 ──
    for pattern in EXPLICIT_SWITCH_PATTERNS:
        if pattern.search(text):
            logger.info("topic_switch_explicit conv=%s pattern=%s", conv_id, pattern.pattern)
            return True

    # ── 级别 2：embedding 余弦相似度 ──
    current_topic = self._topic_embedding.get(conv_id)
    if current_topic is None:
        # 首次消息，建立 topic embedding 但不算切换
        new_vec = self._compute_embedding(text)
        if new_vec:
            self._topic_embedding[conv_id] = new_vec
        return False

    new_vec = self._compute_embedding(text)
    if not new_vec:
        return False  # embedding 计算失败，降级为不切换

    similarity = self._cosine_similarity(current_topic, new_vec)
    threshold = float(os.getenv("TOPIC_SIMILARITY_THRESHOLD", "0.5"))

    if similarity < threshold:
        logger.info(
            "topic_switch_detected conv=%s similarity=%.4f threshold=%.2f",
            conv_id, similarity, threshold,
        )
        return True

    # 未切换：更新 topic embedding 为当前消息的向量（渐进式漂移跟踪）
    self._topic_embedding[conv_id] = new_vec
    return False

async def _handle_topic_switch(self, user_id: str, conv_id: str, current_text: str) -> None:
    """话题切换时：归档旧意图 + 清空实体缓存 + 重建 topic embedding。

    current_text: 触发切换的当前用户消息内容（用于建立新 topic embedding）。
    """
    # 1. 主动压缩归档旧意图
    try:
        await self._compress(user_id, conv_id)
    except Exception as ex:
        logger.warning("topic_switch_compress_failed reason=%s", ex)

    # 2. 清空实体缓存和引用栈（旧话题实体不再对新话题有效）
    self._entity_cache.pop(conv_id, None)
    self._reference_stack.pop(conv_id, None)

    # 3. 用当前消息的 embedding 立即建立新 topic（避免新话题首条消息无 embedding）
    new_vec = self._compute_embedding(current_text)
    if new_vec:
        self._topic_embedding[conv_id] = new_vec
    else:
        self._topic_embedding.pop(conv_id, None)

    logger.info("topic_switch_handled conv=%s user=%s", conv_id, user_id)
```

**`add_message()` 修改点：**

```python
async def add_message(self, user_id, conv_id, role, content, metadata=None):
    user_id = self._safe_text(user_id)
    conv_id = self._safe_text(conv_id)
    clean_metadata = { ... }
    msg = Message(role=role, content=self._safe_text(content), metadata=clean_metadata)

    # ... 现有写入逻辑（先写 Redis，确保消息不丢失）...
    key = self._wm_key(user_id, conv_id)
    self._redis.lpush(key, json.dumps({...}))
    self._redis.expire(key, 86400)

    # ── 新增：话题切换检测（仅对用户消息，写入 Redis 之后检测——
    #          即使 _compress 失败，当前消息也已安全落盘）──
    if role == MsgRole.USER:
        topic_switched = self._detect_topic_switch(conv_id, content)
        if topic_switched:
            await self._handle_topic_switch(user_id, conv_id, content)

    # ── 新增：L1 实体提取（话题切换之后执行，确保切换不会误清当前消息的实体）──
    self._update_entity_cache(user_id, conv_id, content)

    # 被动压缩（数量阈值）
    if self._redis.llen(key) >= self.COMPRESS_AT:
        await self._compress(user_id, conv_id)

    # ── 新增：异步 L2 实体提取 ──
    if role in (MsgRole.USER, MsgRole.ASSISTANT):
        try:
            asyncio.create_task(self._update_entity_cache_l2(user_id, conv_id, content))
        except RuntimeError:
            pass
```

> ⚠️ **调序说明（修订）**：
> 1. Redis 写入在最前——即使后续任何步骤失败，消息已安全落盘。
> 2. 话题切换检测在实体提取**之前**——因为 `_handle_topic_switch` 会清空 `entity_cache`，如果先提取实体再切换，当前消息的实体白提取了。
> 3. L1 实体提取在话题切换**之后**——确保新话题的首条消息的实体被正确缓存，立即可用于指代消解。

> ⚠️ **需要额外 `import asyncio`**——当前 `conversation_memory.py` 未导入 asyncio，需在文件头部加上。

---

## 5. Phase B1 — 会话级摘要滚动窗口

> 目标：工作记忆分层——当前话题完整上下文 + 历史话题摘要 + 关键实体清单 + 会话约束。
> 需求：R-MT03
> 产出：修改 `memory/conversation_memory.py`（MemoryContext + get_context + 新增方法）

### ⚠️ 风险点

- `MemoryContext.to_prompt_text()` 中新增 `topic_summaries` 和 `session_constraints` 段，需与 A5 的去重框架（`_add_section()`）兼容
- `topic_summaries` 合并逻辑需递归 LLM 摘要，有失败降级路径
- `session_constraints` 提取在 `add_message()` 中触发，不能用昂贵的 LLM 调用——用关键词启发式 + 可选 LLM 复核

### 5.1 修改 `MemoryContext`

**文件：** `memory/conversation_memory.py`，约第 50 行

**现状：**
```python
@dataclass
class MemoryContext:
    recent_messages:  List[Message]
    relevant_history: List[str]
    user_profile:     Dict[str, Any]
    summary:          str
    agent_memories:   List[str] = field(default_factory=list)
```

**改为：**
```python
@dataclass
class MemoryContext:
    recent_messages:    List[Message]
    relevant_history:   List[str]
    user_profile:       Dict[str, Any]
    summary:            str
    agent_memories:     List[str] = field(default_factory=list)
    topic_summaries:    List[str] = field(default_factory=list)
    session_constraints: List[str] = field(default_factory=list)
```

### 5.2 修改 `to_prompt_text()` — 注入新段

**文件：** `memory/conversation_memory.py`，`MemoryContext.to_prompt_text()`

在现有的 `_add_section("相关分析结论", ...)` 之前插入 `session_constraints` 段（优先级最高）：

```python
# session_constraints 优先级最高——硬约束不能丢
_add_section("会话约束", self.session_constraints, max_items=5)
# 然后是历史话题摘要
_add_section("历史话题摘要", self.topic_summaries, max_items=3)
# 然后是现有的 agent_memories / summary / history / profile / working_memory
_add_section("相关分析结论", self.agent_memories, max_items=3)
# ... 其余不变 ...
```

### 5.3 新增 `_summarize_topic()` 方法

**文件：** `memory/conversation_memory.py`，`MemoryManager`

```python
async def _summarize_topic(self, messages: List[Message]) -> str:
    """将当前话题的对话历史总结为 ≤ 200 字摘要。"""
    text = self._safe_text("\n".join(
        f"{m.role.value}: {m.content}" for m in messages[-20:]
    ))
    if not text.strip():
        return ""

    prompt = self._safe_text(
        "用 ≤ 200 字总结以下对话话题的关键结论、重要约束和待办事项。"
        "只返回摘要文本，不要加前缀。\n\n" + text[:4000]
    )
    try:
        resp = await self._client.messages.create(
            model=self._model, max_tokens=200, temperature=0.0,
            messages=[{"role": "user", "content": prompt}],
        )
        return self._safe_text(resp.content[0].text).strip()[:200]
    except Exception as ex:
        logger.warning("topic_summarize_failed reason=%s", ex)
        return f"话题摘要生成失败 ({len(messages)} 条消息)"

async def _merge_topic_summaries(
    self, summaries: List[str]
) -> str:
    """合并最旧的两条 topic 摘要为新摘要（递归 LLM 调用）。"""
    if len(summaries) < 2:
        return summaries[0] if summaries else ""
    text = "\n---\n".join(summaries[:2])
    prompt = self._safe_text(
        "将以下两条话题摘要合并为一条 ≤ 200 字的统一摘要。"
        "保留关键结论，去除重复。\n\n" + text
    )
    try:
        resp = await self._client.messages.create(
            model=self._model, max_tokens=200, temperature=0.0,
            messages=[{"role": "user", "content": prompt}],
        )
        return self._safe_text(resp.content[0].text).strip()[:200]
    except Exception:
        return summaries[0][:200]
```

### 5.4 修改 `_handle_topic_switch()` — 生成 topic_summary

在 A3 的 `_handle_topic_switch()` 中，压缩旧意图**之前**先生成 topic_summary：

```python
async def _handle_topic_switch(self, user_id: str, conv_id: str, current_text: str) -> None:
    # 0. 生成话题摘要（在压缩之前——压缩后消息只剩 5 条）
    messages = await self._get_working_memory(user_id, conv_id)
    if messages:
        topic_summary = await self._summarize_topic(messages)
        if topic_summary:
            # 存到 Redis（与现有 summary key 不同）
            tkey = f"topic_summaries:{user_id}:{conv_id}"
            existing = json.loads(self._redis.get(tkey) or "[]")
            max_count = self._env_int("TOPIC_SUMMARIES_MAX_COUNT", 3)
            existing.append(topic_summary)
            if len(existing) > max_count:
                # 合并最旧的两条
                merged = await self._merge_topic_summaries(existing[:2])
                existing = [merged] + existing[2:]
            self._redis.setex(tkey, 86400, json.dumps(existing, ensure_ascii=False))

    # 1-3: 压缩 + 清空缓存 + 重建 topic_embedding（同 A3）
    try:
        await self._compress(user_id, conv_id)
    except Exception as ex:
        logger.warning("topic_switch_compress_failed reason=%s", ex)
    self._entity_cache.pop(conv_id, None)
    self._reference_stack.pop(conv_id, None)
    # 用当前消息 embedding 立即建立新 topic
    new_vec = self._compute_embedding(current_text)
    if new_vec:
        self._topic_embedding[conv_id] = new_vec
    else:
        self._topic_embedding.pop(conv_id, None)
```

### 5.5 修改 `get_context()` — 加载 topic_summaries 和 session_constraints

```python
# 在 get_context() 中，加载 summary 之后追加：
topic_summaries_raw = self._redis.get(f"topic_summaries:{user_id}:{conv_id}") or "[]"
try:
    topic_summaries = json.loads(topic_summaries_raw)
except (json.JSONDecodeError, TypeError):
    topic_summaries = []

constraints_raw = self._redis.get(f"session_constraints:{user_id}:{conv_id}") or "[]"
try:
    session_constraints = json.loads(constraints_raw)
except (json.JSONDecodeError, TypeError):
    session_constraints = []

return MemoryContext(
    recent_messages=recent,
    relevant_history=history,
    user_profile=profile,
    summary=summary,
    agent_memories=agent_mems,
    topic_summaries=topic_summaries,         # 新增
    session_constraints=session_constraints,  # 新增
)
```

### 5.6 会话约束提取（启发式 + 可选 LLM）

```python
# ── 启发式约束检测模式 ──
CONSTRAINT_PATTERNS = [
    (re.compile(r'(预算|费用|成本).{0,10}(不能|不超过|上限|限制).{0,15}(\d+)'), "预算约束"),
    (re.compile(r'(用|使用|必须用|只能用).{0,5}(中文|英文|日文)'), "语言约束"),
    (re.compile(r'(不要|不能|禁止|别).{0,5}(猜测|瞎猜|编造|胡编)'), "回答约束"),
]

def _extract_constraints_l1(self, text: str) -> List[str]:
    """L1 启发式提取会话约束（add_message 中同步调用）。"""
    constraints = []
    for pattern, ctype in CONSTRAINT_PATTERNS:
        for match in pattern.finditer(text):
            constraints.append(f"[{ctype}] {match.group(0)}")
    return constraints

# 在 add_message() 中追加：
if role == MsgRole.USER:
    l1_constraints = self._extract_constraints_l1(content)
    if l1_constraints:
        ckey = f"session_constraints:{user_id}:{conv_id}"
        existing = json.loads(self._redis.get(ckey) or "[]")
        max_c = self._env_int("SESSION_CONSTRAINTS_MAX_COUNT", 5)
        for c in l1_constraints:
            if c not in existing:
                existing.append(c)
        if len(existing) > max_c:
            existing = existing[-max_c:]
        self._redis.setex(ckey, 86400, json.dumps(existing, ensure_ascii=False))
```

> ⚠️ **集成注意**：以上约束提取代码是 `add_message()` 的**额外追加片段**——必须与 A3 中已修改的 `add_message()` 合并。建议放在 L1 实体提取之后、被动压缩之前（此时 `role` 已知且为 `MsgRole.USER`，content 已 safe_text）。

---

## 6. Phase C1 — 跨会话实体生命周期管理

> 目标：会话结束时高频实体自动持久化；新会话开始时自动加载。
> 需求：R-MT05
> 产出：新增 `core/entity_store.py`，修改 `memory/conversation_memory.py`

### 6.1 新建 `core/entity_store.py`

**文件：** `core/entity_store.py`（新建）

**职责：**
- 封装 ChromaDB `entity_store` collection 的读写
- 提供 `persist_entities(user_id, entities)` → 去重 + 更新
- 提供 `load_entities(user_id, limit=20)` → 按 `importance` 排序返回
- 支持 TTL 过期标记（`expires_at` metadata 字段）

**实现要点：**

```python
"""跨会话实体持久化存储（R-MT05）"""
from __future__ import annotations

import json
import time
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_TTL_DAYS = 30


class EntityStore:
    """跨会话实体存储，基于 ChromaDB collection。"""

    def __init__(self, chroma_client: Any):
        self._collection = chroma_client.get_or_create_collection("entity_store")

    def persist_entities(
        self,
        user_id: str,
        entities: Dict[str, Any],  # {name: EntityRecord}
        *,
        min_occurrences: int = 3,
        ttl_days: int = DEFAULT_TTL_DAYS,
    ) -> int:
        """将会话级实体持久化。仅保存出现次数 ≥ min_occurrences 的实体。

        返回持久化的实体数量。
        """
        persisted = 0
        expires_at = (datetime.now() + timedelta(days=ttl_days)).isoformat()
        for name, rec in entities.items():
            occurrences = getattr(rec, 'occurrence_count', 1)
            if occurrences < min_occurrences:
                continue

            doc_id = f"{user_id}:{name}"
            metadata = {
                "user_id": user_id,
                "entity_name": name,
                "entity_type": getattr(rec, 'type', 'unknown'),
                "occurrences": occurrences,
                "last_referenced_at": getattr(rec, 'last_referenced_at', time.time()),
                "expires_at": expires_at,
            }
            # 去重：先删除旧版本再写入
            try:
                self._collection.delete(ids=[doc_id])
            except Exception:
                pass

            doc_text = json.dumps({
                "name": name,
                "type": getattr(rec, 'type', 'unknown'),
                "aliases": getattr(rec, 'aliases', []),
                "versions": getattr(rec, 'metadata', {}).get('versions', [name]),
            }, ensure_ascii=False)

            try:
                self._collection.add(
                    ids=[doc_id],
                    documents=[doc_text],
                    metadatas=[metadata],
                )
                persisted += 1
            except Exception as ex:
                logger.warning("entity_persist_failed entity=%s reason=%s", name, ex)

        logger.info("entity_persist_complete user=%s persisted=%d total=%d",
                    user_id, persisted, len(entities))
        return persisted

    def load_entities(self, user_id: str, *, limit: int = 20) -> List[Dict[str, Any]]:
        """加载用户的持久实体（未过期的）。"""
        now_iso = datetime.now().isoformat()
        try:
            results = self._collection.get(
                where={"user_id": user_id},
                limit=limit,
            )
        except Exception:
            return []

        entities = []
        for doc, meta in zip(results.get("documents", []), results.get("metadatas", [])):
            expires = meta.get("expires_at", "")
            if expires and expires < now_iso:
                continue  # 已过期，跳过
            try:
                data = json.loads(doc)
                data["occurrences"] = meta.get("occurrences", 0)
                data["last_referenced_at"] = meta.get("last_referenced_at", 0)
                entities.append(data)
            except (json.JSONDecodeError, TypeError):
                continue

        # 按 occurrences 降序
        entities.sort(key=lambda e: e.get("occurrences", 0), reverse=True)
        return entities[:limit]

    def cleanup_expired(self, user_id: str) -> int:
        """清理过期实体，返回清理数量。"""
        now_iso = datetime.now().isoformat()
        try:
            results = self._collection.get(where={"user_id": user_id})
        except Exception:
            return 0

        expired_ids = []
        for doc_id, meta in zip(results.get("ids", []), results.get("metadatas", [])):
            expires = meta.get("expires_at", "")
            if expires and expires < now_iso:
                expired_ids.append(doc_id)

        if expired_ids:
            try:
                self._collection.delete(ids=expired_ids)
            except Exception:
                pass
        return len(expired_ids)
```

### 6.2 集成到 `MemoryManager`

**文件：** `memory/conversation_memory.py`

**改动清单：**

| 位置 | 改动 |
|---|---|
| `__init__()` | 新增 `self._entity_store: Optional[EntityStore] = None`，通过参数注入 |
| 新增 `_persist_frequent_entities(user_id, conv_id)` | 会话结束时调用 |
| 新增 `_load_persisted_entities(user_id, conv_id)` | 新会话开始时调用 |
| `get_context()` | 在构建上下文前调用 `_load_persisted_entities()`，加载高频实体到 entity_cache |

```python
# ── __init__() 中新增 ──
entity_store: Optional[Any] = None,  # 新增参数
# ...
if entity_store is not None:
    self._entity_store = entity_store
else:
    self._entity_store = None

# ── 新增方法 ──
async def _persist_frequent_entities(self, user_id: str, conv_id: str) -> None:
    """会话结束时，将高频实体持久化到 entity_store。"""
    if self._entity_store is None:
        return
    cache = self._entity_cache.get(conv_id, {})
    if not cache:
        return
    threshold = self._env_int("ENTITY_PERSIST_THRESHOLD", 3)
    try:
        self._entity_store.persist_entities(user_id, cache, min_occurrences=threshold)
    except Exception as ex:
        logger.warning("entity_persist_session_failed reason=%s", ex)

def _load_persisted_entities(self, user_id: str, conv_id: str) -> None:
    """新会话开始时，加载持久实体到 entity_cache。"""
    if self._entity_store is None:
        return
    try:
        entities = self._entity_store.load_entities(user_id, limit=20)
    except Exception:
        return
    cache = self._entity_cache.setdefault(conv_id, {})
    from core.entity_extractor import EntityRecord
    now = time.time()
    for data in entities:
        name = data.get("name", "")
        if name and name not in cache:
            cache[name] = EntityRecord(
                name=name,
                type=data.get("type", "unknown"),
                aliases=data.get("aliases", []),
                last_referenced_at=now,
                metadata={"persisted": True, "occurrences": data.get("occurrences", 0)},
            )
    logger.debug("entity_load_persisted conv=%s loaded=%d", conv_id, len(entities))
```

**`get_context()` 修改：** 在获取工作记忆之前，先加载持久实体：

```python
async def get_context(self, user_id, conv_id, query="", doc_id=None, include_history=None):
    user_id = self._safe_text(user_id)
    conv_id = self._safe_text(conv_id)

    # ── 新增：加载持久实体 ──
    self._load_persisted_entities(user_id, conv_id)

    # 1. 工作记忆（当前会话最近消息）
    recent = await self._get_working_memory(user_id, conv_id)
    # ... 后续逻辑不变 ...
```

### 6.3 API 端点集成 — 会话结束触发持久化

**文件：** `api/main.py`

在 `/chat`、`/documents/chat` 等主要会话端点的响应返回后（或会话显式结束时），异步触发实体持久化：

```python
# 在端点返回 response 之前追加：
if hasattr(_memory, '_persist_frequent_entities'):
    try:
        asyncio.create_task(_memory._persist_frequent_entities(req.user_id, conv_id))
    except RuntimeError:
        pass
```

> 注：`_persist_frequent_entities` 是异步方法，通过 `asyncio.create_task` 后台执行，不阻塞响应返回。
> 如果 `EntityStore` 未配置（`_entity_store` 为 None），方法内部直接返回，无副作用。

---

## 7. 测试策略

### 7.1 单元测试

| 测试文件 | 覆盖内容 |
|---|---|
| `tests/test_entity_extractor.py` | L1 正则提取各类实体、L2 mock LLM 提取、LRU 淘汰边界 |
| `tests/test_reference_resolver.py` | 6 种指代词类型、空缓存降级、"那个XXX"模式、"前者/后者" |
| `tests/test_topic_switch.py` | 余弦相似度计算、阈值边界、首个 topic 免触发、embedding 失败降级 |
| `tests/test_multi_turn_memory.py` | MemoryManager 集成：entity_cache 生命周期、话题切换触发压缩、约束提取 |

### 7.2 集成测试

| 场景 | 预期行为 |
|---|---|
| 用户连续 3 轮提及"ZD-2024-003" | entity_cache 中该实体 `occurrences=3`，reference_stack 包含 3 条记录 |
| 用户说"那个制度里的条款" | 指代消解为"ZD-2024-003 制度里的条款"，rewrite_query 看到明确查询 |
| 用户从"制度分析"切换到"写周报" | topic_switch 触发 → 压缩归档 → entity_cache 清空 → 周报上下文干净 |
| `MULTI_TURN_MEMORY_ENABLED=0` | 所有新逻辑静默跳过，行为与改动前完全一致 |

### 7.3 性能回归

```powershell
# A1-A3 实施后运行完整测试套件，确保不引入性能回归
python -m pytest tests/ -v --tb=short -k "not test_docker"
# 新增测试必须全部通过
python -m pytest tests/test_entity_extractor.py tests/test_reference_resolver.py tests/test_topic_switch.py -v
```

---

## 8. 环境变量汇总

| 变量 | 默认值 | 对应需求 | 说明 |
|---|---|---|---|
| `MULTI_TURN_MEMORY_ENABLED` | `1` | 全部 | 总开关 |
| `TOPIC_SIMILARITY_THRESHOLD` | `0.5` | R-MT01 | 话题切换余弦相似度阈值 |
| `TOPIC_SWITCH_ENABLED` | `1` | R-MT01 | 单独控制话题切换检测 |
| `ENTITY_CACHE_MAX_SIZE` | `50` | R-MT02 | 会话级实体缓存上限 |
| `ENTITY_EXTRACT_L2_ENABLED` | `1` | R-MT02 | LLM 深度实体提取开关 |
| `REFERENCE_RESOLVE_ENABLED` | `1` | R-MT04 | 指代消解开关 |
| `REFERENCE_STACK_MAX_DEPTH` | `10` | R-MT04 | 引用栈深度 |
| `TOPIC_SUMMARIES_MAX_COUNT` | `3` | R-MT03 | 历史话题摘要最大条数 |
| `SESSION_CONSTRAINTS_MAX_COUNT` | `5` | R-MT03 | 会话约束最大条数 |
| `ENTITY_PERSIST_THRESHOLD` | `3` | R-MT05 | 持久化最低出现次数 |
| `ENTITY_PERSIST_TTL_DAYS` | `30` | R-MT05 | 持久实体 TTL |

---

## 9. 实施检查清单

### Phase A（P0）— ✅ 已完成（2026-06-22）

- [x] A1.1 新建 `core/entity_extractor.py`（L1 + L2 提取 + EntityRecord 含 occurrence_count）
- [x] A1.2 `memory/conversation_memory.py` 头部加上 `import asyncio`、`import re`
- [x] A1.3 `MemoryManager.__init__()` 新增 `_entity_cache`、`_reference_stack`、`_topic_embedding`、`_embedding_fn`
- [x] A1.4 `MemoryManager` 新增 `_update_entity_cache()`（含 occurrence_count 递增）、`_update_entity_cache_l2()`、`resolve_entity()`、`_mt_enabled()`、`_env_int()`
- [x] A1.5 `add_message()` 中集成 L1 同步提取 + L2 异步提取（先写 Redis 再提取）
- [x] A2.1 新建 `core/reference_resolver.py`（6 种指代词策略）
- [x] A2.2 `ToolManager.__init__()` 新增可选 `memory_manager` 参数（依赖注入）
- [x] A2.3 `mcp/tool_manager.py` 的 `search_with_rewrite()` 在 rewrite 前调用 `resolve_references()`
- [x] A2.4 `api/main.py` 中创建 `_tool_manager` 时注入 `_memory` 引用
- [x] A3.1 `MemoryManager.__init__()` 新增 `_topic_embedding`
- [x] A3.2 `MemoryManager` 新增 `_EXPLICIT_SWITCH_PATTERNS`（模块级）、`_detect_topic_switch()`（两级检测）、`_handle_topic_switch(current_text)`、`_compute_embedding()`、`_cosine_similarity()`、`_get_embedding_fn()`
- [x] A3.3 `add_message()` 中：先写 Redis → 用户消息检测话题切换 → L1 实体提取（顺序不可变）
- [x] A3.4 `_handle_topic_switch()` 中清空 entity_cache + reference_stack + 重建 topic_embedding
- [x] 运行 `pytest tests/` 确认不引入回归（新增 35 条 + 核心 46 条全部通过）

### Phase B（P1）

- [ ] B1.1 `MemoryContext` 新增 `topic_summaries`、`session_constraints` 字段
- [ ] B1.2 `to_prompt_text()` 注入新段（constraints → topic_summaries → 现有段）
- [ ] B1.3 `MemoryManager` 新增 `_summarize_topic()`、`_merge_topic_summaries()`
- [ ] B1.4 `_handle_topic_switch()` 中生成 topic_summary 并存储
- [ ] B1.5 `get_context()` 加载 topic_summaries 和 session_constraints
- [ ] B1.6 新增 `_extract_constraints_l1()` + `add_message()` 集成

### Phase C（P2）

- [ ] C1.1 新建 `core/entity_store.py`（EntityStore + persist/load/cleanup）
- [ ] C1.2 `MemoryManager.__init__()` 支持 `entity_store` 参数注入
- [ ] C1.3 新增 `_persist_frequent_entities()`、`_load_persisted_entities()`
- [ ] C1.4 `get_context()` 中加载持久实体
- [ ] C1.5 API 端点会话结束时调用 `_persist_frequent_entities()`
