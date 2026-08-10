# DocFlow 记忆架构术语与分层精修 — 需求规格

日期：2026-06-26

> 2026-07-28 存储更新：短期记忆权威层已从 SQLite 文件迁移到 MySQL 8.4，恢复语义现为 Redis → MySQL → ChromaDB episodic。正文旧路径/DDL保留为历史需求证据。

> 文档定位：DocFlow 记忆系统在三方面的完整需求定义——① 三层术语与实现对齐、② 陈述性/程序性记忆差异化、③ 短期记忆持久化（Redis → SQLite 兜底）。
> 何时阅读：需要了解当前记忆架构中术语混乱的具体位置、数据丢失风险点和整改方案时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md`。
> 与已有文档的关系：本文是 `CONTEXT_MEMORY_REQUIREMENT.md` 和 `MULTI_TURN_MEMORY_ENHANCEMENT_REQUIREMENT.md` 的**基础层修正与增强**——R-MA01~R-MA04 修正已有实现的术语和分层边界（不新增功能），R-MA06~R-MA09 补齐短期记忆持久化的关键缺口（新增 SQLite 兜底和恢复链路）。完成后 `doc/modules/memory.md` 需同步更新。

---

## 1. 需求背景

### 1.1 三层记忆理论定义

依据认知模型，Agent 记忆体系应严格区分三层：

| 层级 | 本质 | 生命周期 | 检索方式 | 误差特征 |
|------|------|---------|---------|---------|
| **工作记忆** | LLM 当前推理时 Context Window 中的全部内容（system prompt + 对话历史 + 工具结果 + 检索注入的记忆片段） | 推理结束后消失，不持久化 | LLM 直接可见 | 零误差（全量在窗口内） |
| **短期记忆** | 当前 session 的对话历史（messages 数组） | session 内跨轮持久，session 结束后消失 | 直接拼入 context | 零召回误差 |
| **长期记忆** | 持久化存储中的记忆（向量数据库 + KV 存储） | 跨 session 存活 | 每轮推理前主动检索注入 context | 召回率与精度的 trade-off |

此外，长期记忆按内容类型可再细分：

| 子类型 | 内容 | 最佳检索策略 |
|--------|------|------------|
| **陈述性记忆** | 可精确描述的事实：用户名、偏好设置、确认过的实体 | 确定性 KV 精确匹配（零召回误差） |
| **程序性记忆** | 行为模式：用户习惯（先列大纲再填内容）、对话风格 | 语义向量检索（有召回 trade-off） |

### 1.2 当前 DocFlow 的问题

> **历史注记（2026-06-26）**：本文撰写时的审计对象之一 `agents/memory_manager.py` 已在 `MEMORY_SIMPLIFICATION_PLAN.md` Phase S1 中删除，其功能已由 `memory/conversation_memory.py` 的 `archive_session_to_agent_memory()` 和 `DeclarativeMemoryStore` 覆盖。保留本审计记录供历史追溯。

经过对 `memory/conversation_memory.py`、`agents/context_builder.py`、`agents/memory_manager.py`、`memory/agent_memory.py` 的完整审计，发现两个核心问题：

#### 问题 ① — 术语与实现错位

当前代码中三个不同位置对同一概念使用了不同名称，且一个关键概念未被显式建模：

| 代码位置 | 使用的名称 | 实际行为 | 正确归属 |
|---------|-----------|---------|---------|
| `conversation_memory.py:MemoryManager` | "工作记忆" (`_wm_key`, `WORKING_MAX`) | Redis List，session 内跨轮持久，TTL 24h | **短期记忆** |
| `context_builder.py` 模块文档注释 | "工作记忆 = Context Window" | 仅注释，无对应数据结构 | **工作记忆**（正确但未实现） |
| `context_builder.py` 模块文档注释 | "短期记忆 = Session 消息" | 仅注释，无对应数据结构 | **短期记忆**（正确但未实现） |
| `conversation_memory.py` | "情景记忆" (`_episodic`) | ChromaDB 持久化，语义检索 | **长期记忆-情景** ✅ |
| `conversation_memory.py` | "用户画像" (`_profile`) | ChromaDB 持久化，语义检索 | **长期记忆-语义** ✅ |

**核心错位**：`conversation_memory.py` 把「短期记忆」（Redis session 消息）叫成了「工作记忆」，导致 `context_builder.py` 注释中的正确定义（工作记忆 = Context Window）与实现中的实际语义冲突。

#### 问题 ② — 缺少陈述性/程序性记忆的差异化策略

当前所有长期记忆（用户画像、情景记忆、Agent Memory）均通过 ChromaDB 语义检索，存在两个缺陷：

1. **陈述性记忆（用户偏好、已知事实）走语义检索**：用户设置了 `language=zh-CN`，Agent 每次需要从 ChromaDB 做 embedding 相似度匹配才能拿到——既有不必要的延迟（embedding 计算），又有召回失败的风险（相似度不够高被过滤）。
2. **程序性记忆（行为模式）无专门提取**：用户的"先列大纲再填内容"等工作习惯散落在 episodic 历史片段中，没有结构化的行为模式提取和存储。

---

## 2. 需求列表

### R-MA01：统一三层记忆术语

**优先级**：P0（必须 — 消除术语混乱是后续所有记忆工作的前提）

**描述**：将 `memory/conversation_memory.py` 中 `MemoryManager` 的命名与三层记忆理论严格对齐，同时新增显式的「工作记忆组装」环节。

**当前痛点**：
- 「工作记忆」一词在代码中同时指代 Redis session 消息（conversation_memory.py）和 Context Window（context_builder.py 注释），新开发者无法理解真实数据流
- Context Window 作为一个关键概念没有被显式建模——它的组装逻辑分散在 `get_context()` → `to_prompt_text()` → `_call_llm_with_tools()` 三个方法中，不可观测、不可控制

**具体改动项**：

| 改动 | 当前 | 整改后 |
|------|------|--------|
| Redis session 消息存储 | `_wm_key()` / `WORKING_MAX` / `COMPRESS_AT` | `_stm_key()` / `SHORT_TERM_MAX` / `STM_COMPRESS_AT` |
| 获取 session 消息 | `_get_working_memory()` | `get_short_term_messages()` |
| MemoryContext 字段 | `recent_messages` 注释为"工作记忆" | `short_term_messages` 注释为"短期记忆" |
| ContextBuilder 注释（三层定义） | 正确定义了工作/短期/长期记忆 | 保持不变，作为权威参考 |
| ContextBuilder 模块自述 | "上下文组装器（经典三层记忆模型）" | 收窄为"短期记忆窗口压缩器"（见 R-MA04） |
| 工作记忆组装 | 无显式建模 | 提取为独立概念：每次 LLM 调用前组装 = system_prompt + 短期记忆 + 长期记忆注入 + 工具结果 |

**验收标准**：
- [ ] `conversation_memory.py` 中所有 `_wm_*` / `working_memory` 标识符重命名为 `_stm_*` / `short_term`，文档注释同步更新
- [ ] `MemoryContext.recent_messages` → `short_term_messages`，注释更新
- [ ] `context_builder.py` 模块文档注释明确为"短期记忆窗口压缩器"
- [ ] 现有所有调用方（`api/main.py`, `agents/base.py`, 测试文件）编译通过，行为不变
- [ ] 全量回归测试通过（目标：不改行为，只改名称）

---

### R-MA02：新增陈述性记忆存储（DeclarativeMemoryStore）

**优先级**：P1（高 — 为精确事实提供零召回误差的检索路径）

**描述**：新增 `memory/declarative_memory.py`，提供基于 Redis Hash（或 SQLite）的确定性 KV 存储，用于用户偏好、已知实体、确认过的事实等陈述性记忆。

**与现有 ChromaDB 的区别**：

| 维度 | ChromaDB（现有） | DeclarativeMemoryStore（新增） |
|------|------------------|------------------------------|
| 检索方式 | 语义向量相似度 | 确定性 key 精确查找 |
| 召回误差 | 存在（相似度阈值可能过滤掉） | 零误差（key 存在则一定返回） |
| 延迟 | embedding 计算 + 向量检索 | O(1) Hash 查找 |
| 适用内容 | 程序性记忆（行为模式、历史片段） | 陈述性记忆（偏好、事实、实体） |
| 存储后端 | ChromaDB | Redis / SQLite |

**Key 命名规范**：
```
user:{user_id}:pref:{field}        # 用户偏好，如 language, output_style
user:{user_id}:fact:{field}        # 已确认事实，如 company_name, role
conv:{conv_id}:fact:{field}        # 会话级事实
doc:{doc_id}:fact:{field}          # 文档级事实
```

**核心 API**：

```python
class DeclarativeMemoryStore:
    async def set_pref(self, user_id, field, value) -> None       # 设置偏好
    async def get_pref(self, user_id, field) -> Optional[str]      # 获取偏好（O(1)）
    async def get_all_prefs(self, user_id) -> dict                 # 获取所有偏好
    async def set_fact(self, user_id, field, value, scope) -> None # 存储事实
    async def get_fact(self, user_id, field) -> Optional[str]      # 获取事实
    async def to_prompt_text(self, user_id) -> str                 # 格式化为 prompt 片段（需 await）
```

**验收标准**：
- [ ] 新增 `memory/declarative_memory.py`，含 `DeclarativeMemoryStore` 类
- [ ] 支持 Redis 后端（优先）+ 进程内存兜底（Redis 不可用时）
- [ ] `MemoryManager.get_context()` 中集成陈述性记忆检索，注入 `MemoryContext`
- [ ] `MemoryContext.to_prompt_text()` 中「已知事实」段始终排在第一位（确定性注入）
- [ ] 新增单元测试：KV 读写、TTL、兜底、并发安全
- [ ] `api/main.py` lifespan 中初始化 `DeclarativeMemoryStore`

---

### R-MA03：MemoryContext 分层重构

**优先级**：P0（必须 — 与 R-MA01 联动，让记忆注入逻辑可观测、可控制）

**描述**：重构 `MemoryContext` 数据类和 `to_prompt_text()` 方法，使各层记忆的注入顺序和预算分配显式化。

**当前 `MemoryContext` 字段**（`memory/conversation_memory.py` 实际定义）：
```python
recent_messages:     List[Message]                # 标记为"工作记忆"（实际是短期记忆）
relevant_history:    List[str]                    # 情景记忆
user_profile:        Dict[str, Any]               # 用户画像
summary:             str                          # 会话摘要
agent_memories:      List[str] = field(...)       # Agent Memory
agent_memory_trace:  List[Dict[str, Any]] = field(...)  # 检索溯源
```

**整改后**：
```python
short_term_messages: List[Message]           # 短期记忆（session 消息）
declarative_facts:    Dict[str, str]          # 陈述性长期记忆（KV 精确事实）
episodic_history:     List[str]               # 程序性长期记忆-情景（语义检索）
user_profile:         Dict[str, Any]          # 程序性长期记忆-画像（语义检索）
agent_memories:       List[str]               # Agent 协作记忆
summary:              str                     # 会话摘要
agent_memory_trace:   List[Dict[str, Any]]    # Agent Memory 检索溯源（调试/审计用）
```

**`to_prompt_text()` 注入优先级**（从高到低）：
1. **陈述性事实**（确定性 KV，零误差）— 全量注入，不截断
2. **Agent Memory**（较高可信度）— 最多 3 条
3. **会话摘要** — 1 条
4. **情景记忆**（语义检索，有噪声）— 最多 3 条
5. **用户画像** — 1 条
6. **短期记忆/最近对话**（零误差，但受 token 约束）— 最近 5 轮

**验收标准**：
- [ ] `MemoryContext` 字段重命名（`recent_messages` → `short_term_messages`），新增 `declarative_facts`
- [ ] `to_prompt_text()` 按新优先级排序，每段标注来源类型和检索方式
- [ ] 所有引用 `MemoryContext.recent_messages` 的代码更新
- [ ] 全量测试通过

---

### R-MA04：ContextBuilder 职责收窄

**优先级**：P1（中 — 澄清职责边界，为后续 WorkingMemoryBuilder 铺路）

**描述**：将 `agents/context_builder.py` 的职责从模糊的"上下文组装器（经典三层记忆模型）"收窄为明确的"短期记忆窗口压缩器"。它只负责消息窗口的滑动窗口裁剪 + LLM 摘要压缩，不涉及长期记忆检索和工作记忆组装。

**改动**：
- 模块文档注释更新：删除"三层记忆模型"描述，改为"短期记忆窗口压缩器 — 负责 session 消息历史的滑动窗口裁剪和 LLM 摘要压缩"
- 类名和文件名暂时保持不变（避免大面积连锁改动），等 R-MA05 落地后再做 `WorkingMemoryBuilder` 命名

**验收标准**：
- [ ] `context_builder.py` 模块文档注释更新
- [ ] 不影响任何调用方

---

### R-MA05：新增 WorkingMemoryBuilder（远期）

**优先级**：P2（低 — 等 R-MA01~R-MA04 全部落地后再做）

**描述**：新增 `agents/working_memory.py`，显式建模每次 LLM 调用的工作记忆组装过程。将当前分散在 `get_context()` → `to_prompt_text()` → `_call_llm_with_tools()` 中的组装逻辑收敛到一个地方。

**不在本轮实施**：R-MA05（WorkingMemoryBuilder）和 R-MA10（归档任务队列化）留待后续。本轮优先交付 R-MA01~R-MA04（术语修正 + 陈述性记忆）和 R-MA06~R-MA09（短期记忆持久化）。

---

### R-MA06：SQLite session_message_log 持久化（短期记忆兜底）

**优先级**：P0（必须 — 当前 Redis 是消息的**唯一存盘点**，Redis 重启/过期/淘汰直接导致数据永久丢失）

**描述**：在现有的 `docflow.sqlite3`（由 `DOCFLOW_DB_PATH` 指定，已在 `gateway/router.py` 中使用）中新增 `session_message_log` 表，作为短期记忆的权威持久化存储。Redis 降级为纯缓存层。

**当前问题（代码级确认）**：

`memory/conversation_memory.py` 第 349-356 行，`add_message()` 只写 Redis：
```python
self._redis.lpush(key, json.dumps({...}))   # ← 唯一写入点
self._redis.expire(key, 86400)              # ← 24h 后自动删除
```

第 645-652 行，`_compress()` 压缩后同样只写 Redis：
```python
self._redis.delete(key)          # ← 清空
for m in reversed(keep):
    self._redis.lpush(key, ...)  # ← 重写（仅 5 条）
```

**两处关键写入点都没有持久化兜底。**

**新增表结构**：

```sql
CREATE TABLE IF NOT EXISTS session_message_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    conv_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    message_index INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    archived_status TEXT NOT NULL DEFAULT 'PENDING',
    created_at REAL NOT NULL,
    UNIQUE(user_id, conv_id, message_index)
);
CREATE INDEX IF NOT EXISTS idx_session_msg_lookup
    ON session_message_log(user_id, conv_id, message_index);
```

**写入时机**：`add_message()` 中写完 Redis 后**同步写入 SQLite**（使用 `aiosqlite` 或线程池 executor 包装 `sqlite3`）：

```python
async def add_message(self, user_id, conv_id, role, content, metadata=None):
    # 1. Redis 热缓存（现有逻辑，保持）
    self._redis.lpush(key, json.dumps({...}))
    self._redis.expire(key, 86400)

    # 2. SQLite 权威存储（新增）—— 消息永不丢失
    await self._log_to_sqlite(user_id, conv_id, role, content, message_index)
```

**验收标准**：
- [ ] 新增 `session_message_log` 表，写入 `docflow.sqlite3`
- [ ] `add_message()` 中 Redis 写入后同步写 SQLite（写失败时记录告警但不阻塞请求）
- [ ] `_compress()` 中压缩前先确保全量消息已写入 SQLite
- [ ] 新增单元测试：写入→查询 SQLite 断言消息存在、Redis 清空后 SQLite 仍有数据
- [ ] 复用现有 `DOCFLOW_DB_PATH`，不新增数据库文件

---

### R-MA07：get_context() 恢复链路

**优先级**：P0（必须 — 数据存了但读不回来等于白存）

**描述**：`get_context()` 当前只从 Redis 读取短期记忆（第 453 行 `_get_working_memory()`）。Redis 为空时返回空列表，Agent 感知不到任何历史。需要增加三级 fallback 恢复链路。

**恢复链路设计**：

```
get_context() 构建短期记忆时：
  1. 读 Redis（热缓存，零延迟）
  2. Redis 为空 → 读 SQLite session_message_log（权威存储）
  3. SQLite 为空 → 读 ChromaDB episodic（同 conv_id 的历史片段）
  4. 任一级恢复成功后 → 回填 Redis（重建热缓存）
```

**验收标准**：
- [ ] `get_context()` 中短期记忆构建增加 fallback 逻辑
- [ ] Redis 为空时自动从 SQLite 恢复最近 N 条消息
- [ ] 恢复成功后回填 Redis（含 TTL）
- [ ] 新增单元测试：清除 Redis→调用 get_context→断言短期记忆非空（来自 SQLite 恢复）
- [ ] 恢复失败时不阻塞请求（降级为空上下文）

---

### R-MA08：_compress() 原文保全

**优先级**：P0（必须 — 当前压缩导致原文永久丢失）

**描述**：`_compress()` 第 638 行将旧消息存入 ChromaDB episodic 时，`documents` 字段只存 LLM 摘要，`metadata["full_text"]` 截断到 500 字符。压缩完成后第 645 行 `self._redis.delete(key)` 删除原始消息。**压缩前的完整原文永久丢失，不可恢复。**

改动：压缩前确保全文已写入 SQLite（由 R-MA06 保证），ChromaDB episodic 中存储 `source_message_range`（如 `"0-14"`）引用而非截断文本。归档和恢复时可从 SQLite 按 range 查回原文。

**验收标准**：
- [ ] `_compress()` 中 ChromaDB episodic 的 `documents` 存摘要，`metadata` 存 `source_message_range`（不存截断文本）
- [ ] 压缩前 SQLite 中已有全量原文（依赖 R-MA06）
- [ ] 新增单元测试：触发压缩→查 ChromaDB 有 range 引用→从 SQLite 按 range 能恢复原文
- [ ] `_store_episodic()` 签名增加 `source_message_range` 参数

---

### R-MA09：归档从 SQLite 读取全量消息

**优先级**：P1（高 — 当前归档只能看到压缩残留的 5 条消息）

**描述**：`archive_session_to_agent_memory()` 第 562 行从 Redis 读取消息（`_get_working_memory()`），但压缩后 Redis 只剩 5 条。注释已自认此问题：

```python
# ⚠️ 工作记忆可能已被压缩（只保留最近 5 条），归档质量可能下降
text = "\n".join(
    f"{m.role.value}: {m.content}" for m in messages[-10:]
)
```

改动：归档时从 SQLite `session_message_log` 读取全量消息，不再依赖 Redis。

**验收标准**：
- [ ] `archive_session_to_agent_memory()` 优先从 SQLite 读全量消息，Redis 只作为 fallback
- [ ] 归档 LLM prompt 能看到完整对话历史（不再受限于 5 条）
- [ ] 新增单元测试：压缩后触发归档→断言归档使用的消息数 > 5

---

### R-MA10：归档任务队列化（远期）

**优先级**：P2（低 — 当前 fire-and-forget 在正常关闭场景下风险可控）

**描述**：`api/main.py` 第 2300-2306 行使用 `asyncio.create_task()` 触发归档和画像更新，无重试机制、无任务状态追踪、服务暴力停止时任务丢失。

```python
asyncio.create_task(_memory.update_profile(req.user_id, conv_id))
asyncio.create_task(
    _memory.archive_session_to_agent_memory(_agent_memory, req.user_id, conv_id)
)
```

改动：新增 `memory_archive_job` 表 + 定时扫描器（后台 asyncio 循环），将归档任务从 fire-and-forget 改为持久化 job 队列。失败任务自动重试。

**不在本轮实施**：本轮 R-MA06~R-MA08 已解决最紧迫的数据丢失问题，R-MA10 留待后续。

**验收标准**（远期）：
- [ ] 新增 `memory_archive_job` 表（status/retry_count/created_at）
- [ ] 后台定时扫描器每 30s 拉取 pending job 并执行
- [ ] 失败 job 最多重试 3 次，超限后标记 failed 并告警
- [ ] 服务正常关闭时等待进行中的 job 完成

---

## 3. 不改的内容（边界声明）

| 模块 | 不改 | 原因 |
|------|------|------|
| `memory/agent_memory.py` | `AgentMemoryStore` 类名/API | 功能独立，不在本次范围 |
| `memory/scope_policy.py` | MemoryScopePolicy | 功能独立，已稳定 |
| `agents/memory_manager.py` | `MemoryManager` 类（短期→长期转换） | 功能独立，但 `on_session_end` 后续可增加陈述性记忆自动提取 |
| `core/context_optimizer.py` | ContextOptimizer | 功能独立 |
| `core/compaction_learner.py` | CompactionLearner | 功能独立 |
| 前端代码 | 所有 | 本次纯后端修正 |
| `gateway/router.py` | 现有 `gateway_message_log` 表 | 只复用 `DOCFLOW_DB_PATH` 和 SQLite 连接模式，不修改 gateway 代码 |
| ChromaDB 部署/配置 | 所有 | 不动 ChromaDB 基础设施 |

---

## 4. 与已有需求的关系

| 已有需求 | 关系 |
|---------|------|
| `CONTEXT_MEMORY_REQUIREMENT.md` | 本文是其基础层修正——R-CM01~05 的实现依赖正确的术语和分层；R-MA06~08 补齐了 R-CM 中"会话→记忆自动归档"缺失的持久化基础 |
| `MULTI_TURN_MEMORY_ENHANCEMENT_REQUIREMENT.md` | R-MA02（陈述性记忆）与 R-MT02（实体缓存）互补；R-MA06~08（SQLite 持久化）为 R-MT01~05 的多轮记忆增强提供了可靠的存储基础 |
| `MEMORY_SCOPE_POLICY_REQUIREMENT.md` | 不冲突；Scope Policy 控制的是 Agent Memory 的可见范围 |
| `AGENT_MEMORY_RAG_PLAN.md` | 不冲突；Agent Memory 的写入/检索逻辑不变；R-MA09 提升归档质量后 Agent Memory 中的内容将更完整 |
