# DocFlow 记忆系统简化与三策略对齐 — 执行计划

日期：2026-06-26

> 2026-07-28 存储更新：现行恢复层是 Redis → MySQL → ChromaDB；旧 SQLite 代码片段只保留为历史计划。

> 对照 `../requirements/MEMORY_SIMPLIFICATION_REQUIREMENT.md`。
> 本文档给出从当前代码到全部需求完成的**分步实施方案**。
> 前置条件：`MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md` 的 Phase A（术语重命名）和 Phase D（SQLite 短期记忆持久化，R-MA06~R-MA09）已实施完成。Phase B（DeclarativeMemoryStore）为可选依赖，不影响本计划执行。
> 每一节对应一个可独立提交的变更单元。

---

## 0. 必须先固定的代码事实

本计划操作的代码链路（截至 2026-06-26）：

1. **`memory/conversation_memory.py`** — `MemoryManager` 是多轮记忆的唯一运行时入口。`add_message()` → Redis + SQLite，`get_context()` → 组装 `MemoryContext`，`_compress()` → LLM 摘要 + ChromaDB episodic。持有 `self._agent_memory_store`（`AgentMemoryStore` 实例）和 `self._session_log`（`SessionLog` 实例）。

2. **`agents/memory_manager.py`** — **另一个** `MemoryManager` 类，负责会话结束时的短期→长期记忆转换。`on_session_end()` 生成 `session_summary` + `user_profile`。内部存储为 `self._store: List[MemoryEntry]`（纯内存列表，注释注明"生产环境应替换为 ChromaDB"）。**当前未被 `api/main.py` 引用**——说明它从未进入生产链路。

3. **`memory/agent_memory.py`** — `AgentMemoryStore`，ChromaDB `agent_memory` collection 的读写封装。`add_record()` 含 canonical_key 去重、`_merge_existing_metadata()` 合并、`cleanup_expired()` TTL 清理。`search()` / `search_by_policy()` 提供语义检索。

4. **`memory/declarative_memory.py`** — `DeclarativeMemoryStore`，Redis Hash（主）/ 内存 dict（兜底）的 KV 存储。已在 `MemoryManager.__init__` 中注入（`self._declarative_store`）。

5. **`memory/scope_policy.py`** — `MemoryScopePolicy`、`infer_visibility_scope()`、`MemoryScopeRequest`。被 `AgentMemoryStore.search_by_policy()` 和 `MemoryManager.get_context()` 使用。

6. **`memory/session_log.py`** — `SessionLog`，SQLite `session_message_log` 表的 CRUD。`MemoryManager.add_message()` 中同步写入。

7. **`agents/context_builder.py`** — `ContextBuilder.compact_message_window()` 做滑动窗口 + LLM 摘要压缩。被 `agents/base.py` 的 `_manage_message_window()` 调用。

8. **`core/compressed_origin_store.py`** — `store_compressed_origin()` / `read_compressed_origin()` + `_enforce_capacity()` LRU 淘汰（基于文件修改时间）。

9. **`api/main.py`** — `lifespan()` 中创建 `AgentMemoryStore` → `MemoryManager` → `SessionLog` → `DeclarativeMemoryStore` 并注入。`/chat`、`/documents/chat` 端点调用 `get_context()` → `to_prompt_text()`。归档通过 `asyncio.create_task` 触发。

10. **测试文件**：
    - `tests/test_context_memory_enhance.py` — 直接构造 `MemoryContext`，断言字段名和注入顺序
    - `tests/test_agent_memory.py` — `AgentMemoryStore` 的完整单元测试
    - `tests/test_declarative_memory.py` — `DeclarativeMemoryStore` 的单元测试
    - `tests/test_session_log.py` — `SessionLog` 的单元测试

---

## 1. 总览

```
Phase S1（P0 — 删除冗余模块，零行为变更）
  S1.1  删除 agents/memory_manager.py
  S1.2  合并 on_session_end 缺失逻辑到 MemoryManager
        ── 1 个文件删除 + 1 个文件修改

Phase S2（P0 — 统一压缩管线）
  S2.1  新增 memory/compaction_pipeline.py
  S2.2  迁移 _compress() 到 CompactionPipeline
  S2.3  迁移 archive_session_to_agent_memory() 到 CompactionPipeline
  S2.4  重构 ContextBuilder 为纯数据结构/工具类
  S2.5  MemoryManager 集成 CompactionPipeline
  S2.6  更新 api/main.py 调用方
  S2.7  单元测试
        ── 1 个新增文件 + 4 个修改文件

Phase S3（P1 — 补全淘汰策略）
  S3.1  新增 memory/eviction_policy.py（EvictionPolicy 类）
  S3.2  ChromaDB episodic 增加 last_retrieved_at 追踪
  S3.3  AgentMemoryStore 增加 importance 保护逻辑
  S3.4  MemoryManager 集成 EvictionPolicy
  S3.5  单元测试
        ── 1 个新增文件 + 3 个修改文件

Phase S4（P1 — 语义去重与 is_deprecated）
  S4.1  AgentMemoryStore.add_record() 增加语义相似度检索
  S4.2  新增 _detect_conflict_or_supplement() LLM 判断方法
  S4.3  新增 is_deprecated / deprecated_reason 字段
  S4.4  search() 过滤 is_deprecated=True 的记录
  S4.5  单元测试
        ── 1 个文件修改 + 测试用例

Phase S5（P1 — 注入阈值与标签精简）
  S5.1  get_context() 增加 AGENT_MEMORY_INJECT_MIN_SCORE 阈值
  S5.2  _format_agent_memory_for_prompt() 精简标签格式
  S5.3  to_prompt_text() 增加注入数量统计日志
  S5.4  单元测试
        ── 1 个文件修改 + 测试用例

Phase S6（P2 — 砍开关 + Reflection 升级）
  S6.1  移除 MULTI_TURN_MEMORY_ENABLED / TOPIC_SWITCH_ENABLED / ENTITY_EXTRACT_L2_ENABLED
  S6.2  合并 L1 实体提取到 add_message() 主路径
  S6.3  AgentMemorySummarizer 升级为 LLM 驱动的 ReflectionExtractor
  S6.4  单元测试
        ── 2 个文件修改 + 1 个文件删除（entity_extractor L2 逻辑）
```

**依赖关系**：

```mermaid
flowchart TB
    subgraph Phase_S1["Phase S1 (P0) — 删冗余"]
        S1a["S1.1: 删除 agents/memory_manager.py"]
        S1b["S1.2: 合并缺失逻辑"]
    end

    subgraph Phase_S2["Phase S2 (P0) — 统一压缩"]
        S2a["S2.1: 新增 compaction_pipeline.py"]
        S2b["S2.2-S2.3: 迁移压缩逻辑"]
        S2c["S2.4: ContextBuilder 退化为工具类"]
        S2d["S2.5-S2.6: 集成与调用方更新"]
    end

    subgraph Phase_S3["Phase S3 (P1) — 淘汰策略"]
        S3a["S3.1: 新增 eviction_policy.py"]
        S3b["S3.2-S3.4: 集成淘汰"]
    end

    subgraph Phase_S4["Phase S4 (P1) — 语义去重"]
        S4a["S4.1-S4.4: 语义相似度 + is_deprecated"]
    end

    subgraph Phase_S5["Phase S5 (P1) — 注入阈值"]
        S5a["S5.1-S5.3: 阈值过滤 + 标签精简"]
    end

    subgraph Phase_S6["Phase S6 (P2) — 清理升级"]
        S6a["S6.1-S6.2: 砍开关"]
        S6b["S6.3: Reflection 升级"]
    end

    S1a --> S1b
    S1b --> S2a
    S2a --> S2b --> S2c --> S2d
    S2d --> S3a
    S3a --> S3b
    S3b --> S4a
    S4a --> S5a
    S5a --> S6a
    S6a --> S6b
```

---

## 2. Phase S1 — 删除 agents/memory_manager.py（P0）

### S1.1 删除文件

**操作**：删除 `agents/memory_manager.py`。

**前置检查**：
```bash
grep -r "from agents.memory_manager\|from agents import memory_manager" --include="*.py" DocFlow/
```
预期：仅在 `agents/memory_manager.py` 自身的 docstring 中有自引用，无外部调用方。

### S1.2 合并缺失逻辑到 MemoryManager

`agents/memory_manager.py` 中 `on_session_end` 有两个策略：
- 策略 1：对话摘要（`_generate_session_summary`）→ 已在 `MemoryManager._compress()` 和 `archive_session_to_agent_memory()` 中覆盖
- 策略 2：结构化提取（`_extract_user_profile`）→ 已在 `MemoryManager.update_profile()` 中覆盖

`store_fact` 方法 → 已在 `DeclarativeMemoryStore` 中覆盖。

**结论**：`agents/memory_manager.py` 的所有功能在现有模块中已有等价实现或更优实现。**直接删除，无需迁移代码。**

**验证方法**：
```bash
python -m pytest tests/ -q --tb=short -k "not test_agent_memory and not test_declarative_memory and not test_session_log"
```
确保删除后现有测试全部通过。

---

## 3. Phase S2 — 统一压缩管线（P0）

### S2.1 新增 `memory/compaction_pipeline.py`

```
memory/
├── compaction_pipeline.py    ← 新增
│   ├── CompactionLevel(Enum)      # A=窗口滑动, B=LLM摘要, C=会话归档
│   ├── CompactionEvent            # 压缩事件数据类
│   └── CompactionPipeline         # 统一压缩入口
```

**`CompactionPipeline` 核心签名**：

```python
class CompactionPipeline:
    """统一压缩管线。三种压缩 Level 互不重叠。"""

    SUMMARY_TARGET_MESSAGES = 12  # Level A 触发阈值
    STM_COMPRESS_AT = 15          # Level B 触发阈值（与 MemoryManager 保持一致）

    def __init__(self, client: AsyncLLMClient, model: str, memory_manager: "MemoryManager"):
        self._client = client
        self._model = model
        self._mm = memory_manager  # 回引用，用于读写 Redis/SQLite/ChromaDB

    async def run_level_a(
        self, user_id: str, conv_id: str, messages: List[Message]
    ) -> CompactionEvent:
        """Level A: 消息窗口滑动。保留最近 N 轮原文，其余丢弃。
        触发条件：消息数 > summary_target_messages（默认 12）。
        不调用 LLM，纯规则操作。"""
        ...

    async def run_level_b(
        self, user_id: str, conv_id: str, messages: List[Message]
    ) -> CompactionEvent:
        """Level B: LLM 摘要压缩。对中间层消息生成摘要，存入 episodic + Redis summary。
        触发条件：消息数 >= STM_COMPRESS_AT（默认 15）。
        等价于当前 _compress()。"""
        ...

    async def run_level_c(
        self, user_id: str, conv_id: str, doc_id: Optional[str] = None
    ) -> CompactionEvent:
        """Level C: 会话结束归档。LLM 提取关键结论，写入 AgentMemoryStore。
        触发条件：外部显式调用（会话结束时）。
        等价于当前 archive_session_to_agent_memory()。"""
        ...
```

### S2.2 迁移 `_compress()` 到 `CompactionPipeline.run_level_b()`

- 把 `MemoryManager._compress()` 的核心逻辑（LLM 摘要 + `_store_episodic()` + Redis summary 更新）移到 `CompactionPipeline.run_level_b()`
- `MemoryManager._compress()` 变为薄封装：`await self._pipeline.run_level_b(user_id, conv_id, messages)`
- 保留 `_store_episodic()` 在 `MemoryManager` 中（它是 ChromaDB 写操作，不属于压缩逻辑）

### S2.3 迁移 `archive_session_to_agent_memory()` 到 `CompactionPipeline.run_level_c()`

- 把 LLM 提取结论 + `AgentMemoryStore.add_record()` 逻辑移到 `CompactionPipeline.run_level_c()`
- `MemoryManager.archive_session_to_agent_memory()` 变为薄封装
- 保留 `_get_full_session_messages()` 在 `MemoryManager` 中（它是数据读取，不属于压缩逻辑）

### S2.4 重构 `ContextBuilder` 为纯数据结构/工具类

- `ContextBuilder.compact_message_window()` 的滑动窗口逻辑移到 `CompactionPipeline.run_level_a()`
- `ContextBuilder` 保留为：
  - `CompactEvent` 数据类
  - `ContextLengthExceededError` 异常
  - `build_context_summary()` 纯文本格式化方法（如果需要）

### S2.5 MemoryManager 集成 CompactionPipeline

```python
class MemoryManager:
    def __init__(self, ...):
        ...
        self._pipeline = CompactionPipeline(
            client=self._client,
            model=self._model,
            memory_manager=self,
        )

    async def add_message(self, user_id, conv_id, role, content, metadata=None):
        ...
        messages = await self.get_short_term_messages(user_id, conv_id)

        # Level A: 消息窗口滑动（消息数 > 12 时触发，纯规则操作）
        if len(messages) > self._pipeline.SUMMARY_TARGET_MESSAGES:
            await self._pipeline.run_level_a(user_id, conv_id, messages)

        # Level B: LLM 摘要压缩（消息数 >= 15 时触发）
        if len(messages) >= self.STM_COMPRESS_AT:
            await self._pipeline.run_level_b(user_id, conv_id, messages)
```

> 注：Level C（会话归档）不在 `add_message()` 中触发，而是在 `api/main.py` 的会话结束处理中显式调用 `self.memory._pipeline.run_level_c(...)`。

### S2.6 更新 `api/main.py` 调用方

- `asyncio.create_task(self.memory.archive_session_to_agent_memory(...))` → `asyncio.create_task(self.memory._pipeline.run_level_c(...))`
- `agents/base.py` 中 `_manage_message_window()` 的 `ContextBuilder.compact_message_window()` 调用 → 改为 `CompactionPipeline.run_level_a()`

### S2.7 单元测试

新增 `tests/test_compaction_pipeline.py`：
- `test_level_a_window_slide` — 消息 > 12 条时滑动窗口正确保留最近 N 条
- `test_level_b_llm_summary` — LLM 摘要生成 + episodic 写入（mock LLM）
- `test_level_c_archive` — 会话归档：结论提取 + AgentMemory 写入（mock LLM）
- `test_level_below_threshold_noop` — 低于阈值时不触发压缩

---

## 4. Phase S3 — 补全淘汰策略（P1）

### S3.1 新增 `memory/eviction_policy.py`

```
memory/
├── eviction_policy.py        ← 新增
│   ├── EvictionPolicy         # 分区淘汰策略
│   │   ├── evict_by_ttl()          # TTL 过期（时效性记忆）
│   │   ├── evict_by_lru()          # LRU 淘汰（通用历史）
│   │   └── evict_by_importance()   # 重要性保护（高分不淘汰）
│   └── EvictionConfig         # 可配置的淘汰参数
```

**核心签名**：

```python
@dataclass
class EvictionConfig:
    ttl_hours: int = 72                # Agent Memory 默认 TTL
    episodic_max_per_user: int = 100   # 每用户最多保留的情景记忆条数
    profile_max_per_user: int = 50     # 每用户最多保留的画像版本数
    importance_threshold: float = 0.8  # 高于此分数的记忆不参与 LRU 淘汰
    evicted_retention_days: int = 30   # 已淘汰记录保留天数（之后物理删除）


class EvictionPolicy:
    """按记忆类型分区的三种淘汰策略组合。"""

    def __init__(self, config: EvictionConfig, episodic_collection, profile_collection, agent_memory_store):
        ...

    async def evict_by_ttl(self) -> int:
        """清理所有 collection 中 TTL 过期的记录。
        调用 AgentMemoryStore.cleanup_expired()，并扩展 episodic/profile。"""
        ...

    async def evict_by_lru(self, user_id: str) -> Dict[str, int]:
        """按 last_retrieved_at 淘汰最久未检索的记录。
        返回各 collection 淘汰数量。"""
        ...

    async def protect_by_importance(self, user_id: str) -> List[str]:
        """标记 importance >= threshold 的记录为 protected。
        返回被保护的 memory_id 列表。"""
        ...
```

### S3.2 ChromaDB episodic 增加 `last_retrieved_at` 追踪

- `_search_episodic()` 每次检索命中的记录，更新其 metadata 中的 `last_retrieved_at` 时间戳
- `_store_episodic()` 写入时初始化 `last_retrieved_at`

### S3.3 AgentMemoryStore 增加 importance 保护逻辑

- `cleanup_expired()` 中：`importance >= EVICTION_IMPORTANCE_THRESHOLD` 的记录跳过 TTL 删除
- 新增 `evict_lru(max_per_user)` 方法：按 `last_retrieved_at` 升序排列，删除最早的记录，但跳过 `importance >= threshold` 的

### S3.4 MemoryManager 集成 EvictionPolicy

```python
class MemoryManager:
    def __init__(self, ...):
        ...
        self._eviction = EvictionPolicy(
            config=EvictionConfig(),
            episodic_collection=self._episodic,
            profile_collection=self._profile,
            agent_memory_store=self._agent_memory_store,
        )

    def _get_active_user_ids(self) -> List[str]:
        """从 Redis key 模式中提取活跃用户列表（stm:{user_id}:* 有数据的用户）。
        实现：扫描 Redis keys 或从 SQLite session_log 中查询最近 30 天有活动的 user_id。
        这是 evict_by_lru 的前置依赖。"""
        ...

    async def run_eviction_cycle(self):
        """后台定时任务调用。不阻塞请求路径。"""
        ttl_deleted = await self._eviction.evict_by_ttl()
        for user_id in await self._get_active_user_ids():
            lru_deleted = await self._eviction.evict_by_lru(user_id)
        logger.info("eviction_cycle ttl=%d lru_total=%d", ttl_deleted, sum(lru_deleted.values()))
```

### S3.5 单元测试

新增 `tests/test_eviction_policy.py`：
- `test_ttl_expired_cleaned` — TTL 过期记录被清理
- `test_high_importance_skip_ttl` — importance >= 0.8 的记录跳过 TTL 删除
- `test_lru_oldest_evicted` — 最久未检索的记录被 LRU 淘汰
- `test_high_importance_skip_lru` — 高分记忆跳过 LRU 淘汰
- `test_profile_never_evicted_by_lru` — user_profile 不参与 LRU 淘汰（仅 TTL）

---

## 5. Phase S4 — 语义去重与 is_deprecated（P1）

### S4.1 `AgentMemoryStore.add_record()` 增加语义相似度检索

**当前流程**：
```
canonical_key = hash(user_id + scope + doc_id + agent_type + content[:100])
if exists(canonical_key):
    merge_metadata()  # 更新 metadata，覆盖 content
else:
    add_new()
```

**目标流程**：
```
# Step 1: 语义检索 top-3 相似记忆
similar = collection.query(query_texts=[content], n_results=3)

# Step 2: 对相似度 > 0.85 的结果，LLM 判断冲突/补充
for doc, dist in zip(similar['documents'], similar['distances']):
    if 1.0 - dist > 0.85:
        relation = await _detect_conflict_or_supplement(content, doc)
        if relation == "conflict":
            update_with_version_history(existing_id, content, sources)
            return
        elif relation == "supplement":
            continue  # 补充性信息，走正常新增流程

# Step 3: 无冲突 → 新增
add_new()
```

**关键参数**：
- `SIMILARITY_CONFLICT_THRESHOLD`：默认 0.85（环境变量可配）
- `SIMILARITY_TOP_K`：检索 top-3（环境变量可配）

### S4.2 新增 `_detect_conflict_or_supplement()` LLM 判断

```python
async def _detect_conflict_or_supplement(self, new_content: str, existing_content: str) -> str:
    """用 LLM 判断新旧内容是"冲突"还是"补充"。
    
    Returns:
        "conflict"  — 同一事实的新版本（如用户换了城市）
        "supplement" — 同一主题的新信息（如用户补充了更多偏好）
    """
    prompt = f"""判断以下两条信息的关系：
旧信息：{existing_content[:500]}
新信息：{new_content[:500]}

返回 JSON：
- 如果是同一事实的不同版本（如"城市=北京"→"城市=上海"），返回 {{"relation": "conflict"}}
- 如果是同一主题的补充信息（如偏好 A + 偏好 B），返回 {{"relation": "supplement"}}
"""
```

### S4.3 新增 `is_deprecated` / `deprecated_reason` 字段

在 `AgentMemoryStore.add_record()` 的 metadata 中增加：
```python
metadata = {
    ...
    "is_deprecated": "false",       # 默认未废弃
    "deprecated_reason": "",         # 废弃原因
}
```

新增 `mark_deprecated(memory_id, reason)` 方法：
```python
def mark_deprecated(self, memory_id: str, reason: str) -> bool:
    """标记记忆为废弃（不物理删除）。
    用户反馈错误信息或手动纠正时调用。"""
    self._collection.update(
        ids=[memory_id],
        metadatas=[{"is_deprecated": "true", "deprecated_reason": reason}],
    )
```

### S4.4 `search()` 过滤 `is_deprecated=True` 的记录

在 `AgentMemoryStore.search()` 结果组装循环中增加过滤：
```python
if meta.get("is_deprecated") == "true":
    continue  # 跳过已废弃记录，但不物理删除
```

### S4.5 单元测试

在 `tests/test_agent_memory.py` 中新增：
- `test_semantic_dedup_conflict_overwrites` — 语义相似且冲突时覆盖旧记录，sources 版本历史追加
- `test_semantic_dedup_supplement_adds_new` — 语义相似但补充时新增记录
- `test_semantic_dedup_below_threshold_adds_new` — 相似度低于阈值时直接新增
- `test_is_deprecated_filtered_in_search` — 标记废弃的记录在 search() 中被过滤
- `test_is_deprecated_not_physically_deleted` — 标记废弃的记录仍可通过 get() 获取

---

## 6. Phase S5 — 注入阈值与标签精简（P1）

### S5.1 `get_context()` 增加相似度下限阈值

**修改位置**：`memory/conversation_memory.py` → `MemoryManager.get_context()`

当前代码（约 525 行）：
```python
agent_mems = [self._format_agent_memory_for_prompt(r) for r in results if r.get("content")]
```

改为：
```python
min_score = float(os.getenv("AGENT_MEMORY_INJECT_MIN_SCORE", "0.75"))
qualified = [r for r in results if (r.get("score") or 0) >= min_score]
if qualified:
    agent_mems = [self._format_agent_memory_for_prompt(r) for r in qualified if r.get("content")]
    if len(qualified) < len(results):
        logger.debug(
            "agent_memory_inject_filtered total=%d qualified=%d min_score=%.2f",
            len(results), len(qualified), min_score,
        )
else:
    agent_mems = []
```

### S5.2 `_format_agent_memory_for_prompt()` 精简标签格式

当前格式（冗长，约 200 字符标签）：
```
[相关分析结论 scope=conversation source_conv=xxx source_doc=yyy verified=unverified_model_output reason=default agent=general] 内容...
```

精简为（约 60 字符标签）：
```
[记忆 type=user_preference] 内容摘要（仅辅助，以当前文档证据为准）
```

**字段映射**：
| 旧字段 | 新格式 | 说明 |
|--------|--------|------|
| `visibility_scope` | `type=` | user→user_preference, conversation→analysis, document→doc_conclusion |
| `source_conv_id` | 移除 | 对 prompt 无用，trace 中保留 |
| `source_doc_id` | 移除 | 同上 |
| `verified_level` | 仅 `human_verified`/`tool_verified` 时加 `✓` 前缀 | 有验证的打标记，没验证的不展示 |
| `inject_reason` | 移除 | 对 prompt 无用 |
| `agent_type` | 移除 | 同上 |

### S5.3 `to_prompt_text()` 增加注入统计

在 `MemoryContext.to_prompt_text()` 末尾增加 debug 日志：
```python
logger.debug(
    "memory_context_inject declarative=%d agent=%d episodic=%d profile=%d stm=%d",
    len(self.declarative_facts), len(self.agent_memories),
    len(self.episodic_history), 1 if self.user_profile else 0,
    len(self.short_term_messages),
)
```

### S5.4 单元测试

在 `tests/test_context_memory_enhance.py` 中新增：
- `test_agent_memory_filtered_by_min_score` — 低于阈值的记忆不注入
- `test_agent_memory_all_below_threshold_empty` — 全部低于阈值时 agent_mems 为空列表
- `test_format_agent_memory_compact_label` — 精简标签格式正确
- `test_format_agent_memory_verified_prefix` — 已验证记忆有 ✓ 前缀

---

## 7. Phase S6 — 砍开关 + Reflection 升级（P2）

### S6.1 移除 3 个功能开关

**移除的环境变量**：
- `MULTI_TURN_MEMORY_ENABLED`
- `TOPIC_SWITCH_ENABLED`
- `ENTITY_EXTRACT_L2_ENABLED`

**具体改动**：

| 文件 | 改动 |
|------|------|
| `memory/conversation_memory.py` | 删除 `_mt_enabled()` 方法，`_detect_topic_switch()` 和 `_update_entity_cache()` 中移除开关检查 |
| `memory/conversation_memory.py` | 删除 `_update_entity_cache_l2()` 方法及 `add_message()` 中的 `asyncio.create_task` 调用 |
| `core/entity_extractor.py` | 删除 `extract_entities_l2()` 函数 |

**保留的逻辑**：
- `_detect_topic_switch()` — 话题切换检测合并到主路径，不再有独立开关
- `_update_entity_cache()` (L1) — 实体缓存合并到主路径
- `_handle_topic_switch()` — 话题切换处理逻辑不变

### S6.2 合并 L1 实体提取到 add_message() 主路径

当前 `_update_entity_cache()` 有 3 层嵌套守卫：
```python
if not self._mt_enabled():      # ← 移除
    return
if role == MsgRole.USER:
    from core.entity_extractor import extract_entities_l1
    entities = extract_entities_l1(text)
    ...
```

改为无条件执行（L1 规则提取开销极低，不需要开关）：
```python
if role == MsgRole.USER:
    from core.entity_extractor import extract_entities_l1
    entities = extract_entities_l1(text)
    ...
```

### S6.3 AgentMemorySummarizer 升级为 LLM 驱动的 ReflectionExtractor

**当前**：`AgentMemorySummarizer.summarize()` 基于关键词匹配（`RISK_KEYWORDS`、`TODO_KEYWORDS`、`DECISION_KEYWORDS`）。

**目标**：新增 `ReflectionExtractor`，在会话结束归档时由 LLM 提取通用洞察。

```python
class ReflectionExtractor:
    """LLM 驱动的反思提取器。对应八股文「反思机制（Reflection）」。"""

    def __init__(self, client: AsyncLLMClient, model: str):
        self._client = client
        self._model = model

    async def extract(
        self,
        messages: List[Message],
        agent_outputs: List[str],
    ) -> ReflectionResult:
        """从完整 Agent 交互中提取通用洞察。

        Returns:
            ReflectionResult(insights, mistakes, patterns)
        """
        prompt = f"""从以下 Agent 对话历史中提取通用洞察和教训。

对话历史：
{self._format_messages(messages)}

Agent 输出摘要：
{self._format_outputs(agent_outputs)}

返回 JSON：
{{
  "insights": ["通用洞察1", "通用洞察2"],    // 可复用的经验，如"该用户偏好简洁要点"
  "mistakes": ["错误1"],                    // 本次犯的错误及教训
  "patterns": ["行为模式1"]                 // 可复用的行为模式，如"先列大纲再填内容"
}}

规则：
- insights 必须是抽象的、可复用的，不能是"本案中…"的具体描述
- mistakes 必须是本次发生的，不是假设的
- patterns 必须是跨场景适用的行为规律
"""
```

**集成位置**：`CompactionPipeline.run_level_c()` 中，在归档结论之后调用：
```python
async def run_level_c(self, ...):
    # 原有归档逻辑
    await self._archive_conclusions(...)

    # 新增：Reflection 提取
    reflection = await self._reflection_extractor.extract(messages, agent_outputs)
    for insight in reflection.insights:
        self._mm._agent_memory_store.add_record(
            memory_type="reflection",
            content=insight,
            importance=0.9,
            ...
        )
```

**保留 `AgentMemorySummarizer`** 作为实时写入的快速摘要器（`add_agent_output()` 中仍使用规则提取，因为不能每次 Agent 输出都调 LLM 做反思）。

### S6.4 单元测试

新增 `tests/test_reflection_extractor.py`：
- `test_extract_insights_from_conversation` — 从对话中提取通用洞察（mock LLM）
- `test_extract_mistakes` — 提取错误和教训
- `test_extract_patterns` — 提取行为模式
- `test_empty_conversation_returns_empty` — 空对话返回空结果

在 `tests/test_context_memory_enhance.py` 中新增：
- `test_topic_switch_no_flag_still_works` — 移除 MULTI_TURN_MEMORY_ENABLED 后话题切换仍正常
- `test_entity_cache_no_flag_still_works` — 移除开关后实体缓存仍正常

---

## 8. 实施顺序与提交策略

```
第 1 轮提交（Phase S1）：
  git rm agents/memory_manager.py
  git commit -m "refactor(memory): 删除 agents/memory_manager.py，消除同名 MemoryManager 混淆"

第 2 轮提交（Phase S2）：
  git add memory/compaction_pipeline.py
  git commit -m "feat(memory): 新增 CompactionPipeline，统一压缩管线（R-S02）"
  # 依赖 S1 已完成

第 3 轮提交（Phase S3）：
  git add memory/eviction_policy.py
  git commit -m "feat(memory): 新增 EvictionPolicy，分区淘汰策略（R-S03）"

第 4 轮提交（Phase S4）：
  git commit -m "feat(memory): AgentMemoryStore 语义去重与 is_deprecated 支持（R-S04）"

第 5 轮提交（Phase S5）：
  git commit -m "feat(memory): 注入相似度阈值过滤与标签精简（R-S05）"

第 6 轮提交（Phase S6）：
  git commit -m "refactor(memory): 砍除无效开关，AgentMemorySummarizer 升级为 ReflectionExtractor（R-S06, R-S07）"
```

每轮提交后运行：
```bash
python -m pytest tests/test_context_memory_enhance.py tests/test_agent_memory.py tests/test_session_log.py tests/test_declarative_memory.py -q --tb=short
```

---

## 9. 风险与回退

| 风险 | 缓解措施 |
|------|---------|
| S1 删除 `agents/memory_manager.py` 后有隐藏调用方 | 先 `grep` 全仓搜索，确认无引用后再删 |
| S2 压缩管线重构导致压缩行为变化 | Level A/B/C 的触发阈值和输入输出与重构前完全一致，仅改变代码组织 |
| S4 语义去重增加 LLM 调用 | 仅在相似度 > 0.85 时才调 LLM（绝大多数情况下不触发）。通过 `SIMILARITY_CONFLICT_THRESHOLD` 环境变量可调阈值，设为 1.0 可完全关闭语义去重回退到精确去重 |
| S6 砍开关后有依赖方读取环境变量 | 被移除的开关如果仍有代码读取，改为忽略（不报错），确保平滑过渡 |

**总回退策略**：每个 Phase 独立提交，如果某个 Phase 出现问题，只回退该 Phase 的 commit，不影响前面的 Phase。
