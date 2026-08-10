# DocFlow 记忆持久化兜底与归档质量增强 — 需求规格

日期：2026-06-26

> 2026-07-28 存储更新：`session_message_log/session_cards/memory_archive_job` 的权威关系库现为 MySQL 8.4；正文中的 SQLite 是此前已实施基线，不改变归档质量需求。

> 文档定位：在 `MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md` 完成「基础设施层」(SQLite session_message_log、get_context 恢复链路、_compress 原文保全) 之后，补齐「质量层」的五个关键缺口——设计原则声明、归档价值判断、两级压缩、ChromaDB 卡片化、归档任务可靠性。
> 何时阅读：需要了解"存下来了但归档质量差""压缩策略太粗""ChromaDB 该存什么""归档任务丢了怎么办"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/MEMORY_DURABILITY_AND_QUALITY_PLAN.md`。
> 前置依赖：本文假设 `MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md` 的 R-MA06~R-MA09（SQLite 持久化基础设施）已落地或正在实施中。

---

## 1. 需求背景

### 1.1 基础设施已覆盖的范围

`MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md` 解决了「数据会不会丢」的问题：

| 需求 | 解决的问题 | 状态 |
|------|-----------|------|
| R-MA06 | 新增 `session_message_log` 表，每轮消息同步落 SQLite | 待实施 |
| R-MA07 | `get_context()` 三级 fallback（Redis→SQLite→ChromaDB） | 待实施 |
| R-MA08 | `_compress()` 原文保全，ChromaDB 存 range 引用 | 待实施 |
| R-MA09 | `archive_session_to_agent_memory()` 从 SQLite 读全量 | 待实施 |

### 1.2 基础设施没解决的问题

有了 SQLite 兜底，数据**不会物理丢失**了。但以下问题仍然存在：

| 问题 | 根因 | 影响 |
|------|------|------|
| 短对话（< 5 条）直接被归档跳过 | `min_messages >= 5` 硬守卫，不看内容价值 | 包含项目决策的短对话被丢弃，Agent Memory 缺失关键信息 |
| 5-14 条消息的会话没有情景记忆 | `STM_COMPRESS_AT = 15` 太高，未触发压缩 | 跨天回来后 ChromaDB 检索不到这段对话的任何摘要 |
| ChromaDB episodic 存的是截断纯文本 | `_store_episodic()` 直接存对话原文（截断到 500 字符） | 语义检索时匹配到大量噪音，摘要质量差 |
| 归档依赖 `asyncio.create_task`，无重试 | fire-and-forget，服务重启/崩溃时任务丢失 | 已归档成功的会话不受影响，但「正在归档中」的任务永远丢失 |
| Redis 仍被当作短期记忆的权威存储 | `add_message()` 只写 Redis，Redis 是消息的唯一实时入口 | 即使 SQLite 有兜底，设计上仍然把热缓存当数据库用 |

### 1.3 核心判断

> **Redis 本质是热缓存，不能作为会话历史的唯一过渡层。短期记忆可以过期，但会话历史不能只存在短期记忆里。**

要改的不是某个阈值，而是整个记忆链路的职责边界：
```
Redis           → 只负责当前会话的最近上下文，服务模型即时回答。可以 TTL 过期，不承担长期保存责任。
SQLite          → 负责可靠保存每一轮原始消息。这是会话历史的兜底层，不依赖 Redis TTL。
ChromaDB        → 负责保存「可语义检索的情景记忆卡片」——不是所有原文都进向量库，而是存可回忆的结构化摘要。
Agent Memory    → 负责保存跨会话稳定结论。用户偏好、项目决策、关键事实、未完成任务。
```

---

## 2. 需求列表

### R-MDQ01：Redis 降级为纯热缓存（设计原则声明与代码注释修正）

**优先级**：P0（必须 — 后续所有改动的前提共识）

**描述**：在 `memory/conversation_memory.py` 模块文档和 `MemoryManager` 类文档中明确声明 Redis 的职责边界——热缓存，非权威存储。代码行为不变，仅修正注释和文档，确保后续开发者不会再把 Redis 当数据库用。

**当前痛点**：
- 模块 docstring 写 "工作记忆（Redis）—— 当前会话的最近 N 条消息，毫秒级读写"，暗示 Redis 是权威存储
- 没有明确声明 Redis 数据可丢失、不可用于恢复

**改动项**：
- `conversation_memory.py` 模块 docstring：增加 "Redis 仅作为热缓存层，权威存储为 SQLite session_message_log"
- `add_message()` 方法注释：标注 "Redis 写入后同步写 SQLite（权威存储），Redis 可丢失不影响数据完整性"
- `MemoryManager` 类 docstring：增加 "设计原则：Redis = 热缓存（可丢失），SQLite = 权威存储（不可丢），ChromaDB = 语义检索（可重建）"

**验收标准**：
- [ ] `memory/conversation_memory.py` 模块和类文档注释更新
- [ ] 零代码逻辑变更，纯注释修正
- [ ] 现有测试全部通过

---

### R-MDQ02：归档逻辑改为价值判断（替换 min_messages 硬守卫）

**优先级**：P1（高 — 短对话的质量取决于有没有项目决策内容，而不是消息条数）

**描述**：`archive_session_to_agent_memory()` 当前使用 `min_messages >= 5` 作为唯一归档条件。应改为基于内容价值的判断：先规则过滤（纯问候/确认直接跳过），再对候选消息做 LLM 评分，有价值的短对话也归档。

**当前代码**（`memory/conversation_memory.py` 第 557-562 行）：
```python
async def archive_session_to_agent_memory(self, agent_memory_store, user_id, conv_id, doc_id=None):
    messages = await self._get_working_memory(user_id, conv_id)
    min_messages = int(os.getenv("SESSION_ARCHIVE_MIN_MESSAGES", "5"))
    if len(messages) < min_messages:
        return  # ← 唯一归档条件：消息数
```

**整改后逻辑**：
```python
async def archive_session_to_agent_memory(self, agent_memory_store, user_id, conv_id, doc_id=None):
    # 0. 从 SQLite 读取全量消息（通过 _get_full_session_messages()，依赖 R-MA09）
    messages = await self._get_full_session_messages(user_id, conv_id)

    # 第1层：规则过滤（零成本，不调 LLM）
    if self._is_trivial_session(messages):
        await self._mark_archived_skipped(user_id, conv_id, reason="trivial")
        return

    # 第2层：已归档检查（幂等，避免重复归档）
    if await self._already_archived(user_id, conv_id):
        return

    # 第3层：LLM 价值评分（仅对候选消息执行）
    memory_score = await self._score_memory_value(messages)
    if memory_score < float(os.getenv("SESSION_ARCHIVE_MIN_SCORE", "0.3")):
        await self._mark_archived_skipped(user_id, conv_id, reason=f"low_value({memory_score:.2f})")
        return

    # 第4层：执行归档（LLM 提取关键结论，写入 Agent Memory）
    await self._do_archive_to_agent_memory(agent_memory_store, user_id, conv_id, doc_id, messages)
    await self._mark_archived_success(user_id, conv_id)
```

**规则过滤（第1层，零成本）**判定为 trivial 的条件（全部满足才跳过）：
- 所有用户消息均匹配 trivial 词列表（"你好""谢谢""再见""你是谁"等）
- 无任何用户消息长度 ≥ 20 字符
- 所有 assistant 回复长度 < 50 字符

**LLM 价值评分（第二层）**判断维度：
- 是否包含项目决策（如"决定用方案A"）
- 是否包含用户偏好（如"我不喜欢太长的回复"）
- 是否包含文档结论（如"这个文档的风险点是..."）
- 是否包含待办事项（如"下次记得检查第3章"）
- 是否包含跨会话有用的知识

**验收标准**：
- [ ] 新增 `_is_trivial_session()` 方法，纯规则过滤，不调 LLM
- [ ] 新增 `_score_memory_value()` 方法，LLM 评分返回 0.0~1.0
- [ ] 新增 `_already_archived()` / `_mark_archived_success()` / `_mark_archived_skipped()` 方法
- [ ] `archive_session_to_agent_memory()` 改为从 SQLite 读取全量消息（依赖 R-MA09）
- [ ] 环境变量 `SESSION_ARCHIVE_MIN_MESSAGES` 保留但降级为 fallback（仅 SQLite 不可用时生效）
- [ ] 新增单元测试：短对话（2 条但有决策内容）→ 归档成功；纯问候短对话 → 跳过
- [ ] LLM 评分失败时降级返回中性值 0.5（保守策略：不确定时宁可归档，避免漏掉重要信息）

---

### R-MDQ03：两级压缩策略（轻量回合摘要 + 滚动会话摘要）

**优先级**：P1（高 — 解决 5-14 条消息无情景记忆的问题）

**描述**：将当前单一的 `STM_COMPRESS_AT = 15` 阈值压缩改为两级压缩机制。轻量回合摘要覆盖短对话，滚动会话摘要覆盖长对话。

**当前问题**：
- 15 条才触发压缩，5-14 条的会话没有任何 ChromaDB 情景记忆
- 用户跨天回来时，短对话的历史只能从 SQLite 原文恢复（无摘要加速）

**两级压缩设计**：

```
Level A — 轻量回合摘要（Turn Summary）
  触发条件：每 4 个完整 turn（约 8 条消息）触发一次。
  闲置超时（10 分钟无新消息）暂缓实施，留待后续迭代。
  输出格式：简短结构化摘要（~100 字），存 SQLite session_cards 表
  成本：零（纯规则提取，不调 LLM）
  作用：为短对话兜底，保证 8-14 条的会话也有可检索摘要

Level B — 滚动会话摘要（Rolling Session Summary）
  触发条件：消息达到 STM_COMPRESS_AT（默认 12，可配置）条
  输出格式：完整滚动摘要，替换旧摘要，保留最近 5 条原文
  成本：中（与现有 _compress 逻辑一致）
  作用：长对话的上下文窗口管理
```

**触发条件对比**：

| 条件 | 轻量回合摘要 | 滚动会话摘要 |
|------|------------|------------|
| 消息数阈值 | 8 条（可配置） | 12 条（`STM_COMPRESS_AT`） |
| 闲置超时 | ⚠️ 暂缓实施 | 不触发 |
| 会话结束 | 触发一次 | 不额外触发 |
| 输出存储 | SQLite `session_cards` 表 | Redis summary key + ChromaDB episodic |

**轻量回合摘要不需要 LLM**——使用规则提取：
```python
def _generate_turn_summary(messages: List[Message]) -> str:
    """纯规则提取回合摘要，不调 LLM。"""
    user_msgs = [m.content[:80] for m in messages if m.role == MsgRole.USER]
    assistant_actions = [
        m.metadata.get("agent_type", "")
        for m in messages if m.role == MsgRole.ASSISTANT
    ]
    return (
        f"用户询问了 {len(user_msgs)} 个问题：{'；'.join(user_msgs[:3])}。"
        f"助手使用了 {', '.join(set(a for a in assistant_actions if a)) or '通用对话'}。"
    )
```

**验收标准**：
- [ ] `STM_COMPRESS_AT` 默认值从 15 改为 12（环境变量 `STM_COMPRESS_AT` 可覆盖）
- [ ] 新增 `_maybe_generate_turn_summary()` 方法（Level A）
- [ ] 新增 SQLite `session_cards` 表（存储回合摘要）
- [ ] `add_message()` 中在消息数达到 8 条时触发 Level A，在 >= 12 条时触发现有 Level B
- [ ] 会话闲置 10 分钟检查（暂缓实施，首期仅做消息数触发）
- [ ] `get_context()` 恢复链路中增加 `session_cards` 的读取（Level 2.5，SQLite 恢复时顺带加载最近回合摘要）
- [ ] 新增单元测试：8 条消息 → Level A 触发；13 条消息 → Level B 触发（不等到 15）
- [ ] 现有 `_compress` 测试继续通过（阈值可配）

---

### R-MDQ04：ChromaDB 情景记忆卡片化（不存原文全文）

**优先级**：P1（高 — 提升语义检索质量，避免向量库污染）

**描述**：ChromaDB episodic memory 当前直接存对话原文（截断到 500 字符），导致语义检索时匹配到大量噪音。应改为存储结构化「情景记忆卡片」(session card)，包含摘要、关键点、元数据，原文仅通过 `source_message_range` 引用 SQLite。

**当前问题**（`_store_episodic()` 的写入内容）：
```python
self._episodic.add(
    ids=[memory_id],
    documents=[text],               # ← 对话原文或摘要，截断 500 字符
    metadatas=[{
        "user_id": user_id,
        "conv_id": conv_id,
        ...
    }],
)
```
- `documents` 字段混入了原文 + 摘要，语义向量被无关词汇稀释
- 检索时可能匹配到"好的""明白了"等高频无意义词
- 无结构化关键点，Agent 拿到后要二次理解

**整改后：ChromaDB 只存结构化卡片**：

```json
{
  "card_type": "session_card",
  "user_id": "user_001",
  "conv_id": "conv_xyz",
  "summary": "本轮会话讨论了短期记忆归档缺陷，结论是 Redis 只能作为热缓存，需要 SQLite 保存原始会话，并用 ChromaDB 保存情景摘要。",
  "key_points": [
    "Redis TTL 过期会导致未归档短对话丢失",
    "min_messages 阈值不应作为唯一归档条件",
    "需要定时扫描未归档会话"
  ],
  "entities": ["Redis", "SQLite", "ChromaDB", "Agent Memory"],
  "source_message_range": "0-14",
  "message_count": 15,
  "importance": 0.82,
  "created_at": "2026-06-26T14:30:00"
}
```

ChromDB `documents` 字段存入 `f"{summary}\n{' '.join(key_points)}"` —— 纯语义内容，无噪音。
原文通过 `source_message_range` 从 SQLite 按需回查。

**验收标准**：
- [ ] 新增 `EpisodicCard` 数据类（`memory/conversation_memory.py`）
- [ ] `_store_episodic()` 改为构造 EpisodicCard 而非存原文
- [ ] `documents` 字段只含 summary + key_points 拼接文本
- [ ] `metadata` 增加 `card_type`、`key_points`、`entities`、`source_message_range`、`importance` 字段
- [ ] 删除旧的 `full_text` 截断逻辑
- [ ] `get_context()` 恢复链路 Level 3（ChromaDB fallback）能从卡片 + SQLite 恢复上下文
- [ ] 新增单元测试：写入 EpisodicCard → 检索 → 断言无噪音文本；source_message_range 回查 SQLite → 原文完整
- [ ] 已有 ChromaDB episodic 数据不迁移（旧卡片共存，不阻塞新逻辑）

---

### R-MDQ05：归档任务队列化（从 fire-and-forget 改为可靠队列）

**优先级**：P1（高 — 解决归档任务丢失问题）

**描述**：`api/main.py` 中使用 `asyncio.create_task()` 触发归档，无重试机制、无状态追踪。应改为基于 SQLite 的持久化 job 队列 + 定时扫描器。

**当前代码**（`api/main.py`）：
```python
asyncio.create_task(
    _memory.archive_session_to_agent_memory(
        _agent_memory, req.user_id, conv_id
    )
)
# 问题：服务重启/崩溃 → 任务丢失；归档失败 → 无重试
```

**整改方案**：

新增 `memory_archive_job` 表（复用 `DOCFLOW_DB_PATH`）：
```sql
CREATE TABLE IF NOT EXISTS memory_archive_job (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    conv_id TEXT NOT NULL,
    doc_id TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'PENDING',
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    last_error TEXT DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_archive_job_status
    ON memory_archive_job(status, created_at);
```

新链路：
```
/chat 响应结束
    ↓
写 memory_archive_job (status=PENDING)
    ↓
后台定时扫描器（每 30s）
    ↓
拉取 PENDING/FAILED 且 retry_count < max_retries 的 job
    ↓
执行 archive_session_to_agent_memory()
    ↓
成功 → status=SUCCESS
失败 → retry_count++，status=FAILED，记录 last_error
超限 → status=DEAD，触发告警
```

**验收标准**：
- [ ] 新增 `memory_archive_job` 表，建表逻辑融入现有 SQLite 初始化流程
- [ ] `api/main.py` 中将 `asyncio.create_task(archive...)` 替换为 `await _archive_queue.enqueue(user_id, conv_id, doc_id)`
- [ ] 新增 `memory/archive_queue.py`，包含 `ArchiveQueue` 类（enqueue + 后台扫描循环）
- [ ] 后台扫描器在 `lifespan()` 中启动，在 shutdown 中等待进行中任务完成
- [ ] 失败自动重试，最多 3 次，超限标记 DEAD
- [ ] DEAD 状态触发 WARNING 级别日志
- [ ] 新增单元测试：enqueue → 扫描器消费 → status=SUCCESS；模拟失败 → retry_count 递增
- [ ] 向后兼容：`ARCHIVE_QUEUE_ENABLED=0` 时降级为当前 `asyncio.create_task` 行为
- [ ] 定时清理：`created_at > 7 天` 且 `status IN (SUCCESS, DEAD)` 的 job 可被清理

---

## 3. 不改的内容（边界声明）

| 模块 | 不改 | 原因 |
|------|------|------|
| `memory/conversation_memory.py` 核心流程 | `add_message`/`get_context`/`_compress` 主逻辑 | 基础设施已在 R-MA06~R-MA09 中改造，本文只改归档和压缩的策略层 |
| `api/main.py` `/chat` 端点逻辑 | 请求-响应核心流程 | 只改归档触发方式（create_task → enqueue） |
| ChromaDB 部署/配置 | 所有 | 不动基础设施 |
| Redis 配置 | 所有 | 不改变 Redis 用途（仍是热缓存） |
| 前端代码 | 所有 | 纯后端改动 |
| 已有 ChromaDB episodic 数据 | 不迁移 | 旧卡片与新卡片共存，渐进升级 |

---

## 4. 与已有需求的关系

| 已有需求 | 关系 |
|---------|------|
| `MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md` | **前置依赖**。R-MA06~R-MA09 提供 SQLite 基础设施，本文在其上构建质量层 |
| `CONTEXT_MEMORY_REQUIREMENT.md` | R-CM07（会话自动归档）的部分实现，本文补全其质量维度 |
| `MULTI_TURN_MEMORY_ENHANCEMENT_REQUIREMENT.md` | R-MDQ04（ChromaDB 卡片化）与 R-MT02（实体缓存）互补——卡片中的 entities 字段可被实体缓存复用 |
| `MEMORY_SCOPE_POLICY_REQUIREMENT.md` | 不冲突。Scope Policy 控制 Agent Memory 的可见范围，不影响本文的归档/压缩质量 |

---

## 5. 优先级排序

| 优先级 | 需求 | 理由 |
|--------|------|------|
| P0 | R-MDQ01（Redis 降级声明） | 后续所有改动的设计共识前提，零代码变更 |
| P1 | R-MDQ05（归档队列化） | 不依赖其他 R-MDQ，独立实施；当前 `create_task` 丢任务是真实风险 |
| P1 | R-MDQ02（归档价值判断） | 依赖 R-MA09（SQLite 全量读取），可与 R-MDQ05 并行开发 |
| P1 | R-MDQ03（两级压缩） | 依赖 R-MA06（SQLite session_message_log）和 R-MDQ01（术语基础） |
| P1 | R-MDQ04（ChromaDB 卡片化） | 依赖 R-MA08（range 引用）和 R-MDQ03（Level A 回合摘要作为卡片来源） |

---

## 6. 成功标准（整体）

改造完成后，以下场景应全部通过：

1. **短对话不丢**：用户发送 "这个项目决定用 Redis + ChromaDB 做分层记忆" → 助手确认 → 2 条消息 → 24h 后 Redis 过期 → 再次对话 → Agent 能从 Agent Memory 中检索到这条决策
2. **跨天恢复**：昨天聊了 10 条消息（未达旧阈值 15）→ 今天打开 → `get_context()` 从 SQLite 恢复最近消息 + session_cards 加载回合摘要
3. **归档可靠**：`/chat` 响应后服务崩溃 → 重启后定时扫描器自动补归档 → 不丢任务
4. **语义检索质量**：在 ChromaDB 中搜索 "分层记忆" → 返回结构化卡片（含关键点），而非截断的对话原文片段
5. **压缩不丢原文**：25 条消息触发滚动压缩 → ChromaDB 有卡片 + range 引用 → SQLite 可恢复原文
