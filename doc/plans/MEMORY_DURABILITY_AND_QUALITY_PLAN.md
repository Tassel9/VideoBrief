# DocFlow 记忆持久化兜底与归档质量增强 — 执行计划

日期：2026-06-26

> 2026-07-28 存储更新：本计划的表与事务现由 MySQL 8.4 承载；旧 SQLite 连接、WAL 与文件路径步骤只保留为历史。

> 对照 `../requirements/MEMORY_DURABILITY_AND_QUALITY_REQUIREMENT.md`。
> 本文档给出从当前代码到全部需求完成的**分步实施方案**。
> 前置条件：`MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md` 的 Phase D（R-MA06~R-MA09，SQLite 基础设施）已实施完成。
> 每一节对应一个可独立提交的变更单元。

---

## 0. 必须先固定的代码事实

本计划依赖以下已由 `MEMORY_ARCHITECTURE_REFINEMENT_PLAN.md` 引入或即将引入的组件：

1. **`memory/session_log.py`**（新增，来自 R-MA06）— `SessionLog` 类，负责 `session_message_log` 表的 CRUD。`get_messages(user_id, conv_id, limit)` 按 message_index 升序返回。
2. **`memory/conversation_memory.py`** — `MemoryManager` 已持有 `self._session_log`，`add_message()` 中已有 SQLite 同步写入。
3. **`memory/conversation_memory.py`** — `get_short_term_messages()` 已重命名（来自 Phase A），`_get_short_term_with_fallback()` 已实现三级恢复（来自 R-MA07）。
4. **`memory/conversation_memory.py`** — `_store_episodic()` 签名已增加 `source_message_range` 参数（来自 R-MA08）。
5. **`memory/conversation_memory.py`** — `archive_session_to_agent_memory()` 已改为从 SQLite 读取全量（来自 R-MA09），但 `min_messages` 守卫仍在。
6. **`api/main.py`** — `lifespan()` 中已初始化 `SessionLog` 并注入 `MemoryManager`。
7. **`api/main.py`** — `/chat` 和 `/documents/chat` 端点中仍使用 `asyncio.create_task()` 触发归档（待 R-MDQ05 替换）。
8. **现有测试文件** — `tests/test_context_memory_enhance.py` 的 `TestSessionArchive` 类直接测试归档逻辑，需随 R-MDQ02 同步更新。

---

## 1. 总览

```
Phase E（P0 — 设计原则声明，零行为变更）
  E1  修正 memory/conversation_memory.py 注释（Redis = 热缓存声明）
       ── 1 个文件修改，0 个新增文件

Phase F（P1 — 归档价值判断）
  F1  新增 _is_trivial_session() 规则过滤方法
  F2  新增 _score_memory_value() LLM 评分方法
  F3  新增 _already_archived() / _mark_archived_* 幂等与状态标记方法
  F4  重构 archive_session_to_agent_memory() 主流程
  F5  单元测试
       ── 1 个文件修改 + 4 个新增方法 + 测试用例

Phase G（P1 — 两级压缩）
  G1  新增 _generate_turn_summary() 纯规则回合摘要
  G2  新增 _maybe_generate_turn_summary() 触发逻辑
  G3  新增 SQLite session_cards 表
  G4  add_message() 中集成 Level A 触发
  G5  get_context() 恢复链路增加 session_cards 读取
  G6  STM_COMPRESS_AT 默认值调整（15→12）
  G7  单元测试
       ── 1 个文件修改 + 1 个新增文件（session_log.py 扩展）+ 测试用例

Phase H（P1 — ChromaDB 卡片化）
  H1  新增 EpisodicCard 数据类
  H2  重构 _store_episodic() 为卡片写入
  H3  get_context() 恢复链路 Level 3 适配卡片格式
  H4  单元测试
       ── 1 个文件修改 + 测试用例

Phase I（P1 — 归档任务队列化）
  I1  新增 memory/archive_queue.py
  I2  新增 memory_archive_job 表 + session_log.py 扩展
  I3  api/main.py 替换 asyncio.create_task 为 enqueue
  I4  lifespan() 中启动/停止后台扫描器
  I5  单元测试
       ── 2 个新增文件 + 1 个修改文件 + 测试用例
```

**依赖关系**：

```mermaid
flowchart TB
    subgraph Prereq["前置（MEMORY_ARCHITECTURE_REFINEMENT）"]
        D1["D1: SQLite session_message_log"]
        D2["D2: get_context 恢复链路"]
        D3["D3: _compress 原文保全"]
        D4["D4: 归档从 SQLite 读全量"]
    end

    subgraph Phase_E["Phase E (P0)"]
        E1["E1: Redis 降级声明"]
    end

    subgraph Phase_F["Phase F (P1) — 归档价值判断"]
        F1["F1: _is_trivial_session"]
        F2["F2: _score_memory_value"]
        F3["F3: 幂等与状态标记"]
        F4["F4: 重构 archive_session"]
    end

    subgraph Phase_G["Phase G (P1) — 两级压缩"]
        G1["G1: 回合摘要生成"]
        G2["G2: 触发逻辑"]
        G3["G3: session_cards 表"]
        G4["G4: add_message 集成"]
        G5["G5: get_context 集成"]
        G6["G6: COMPRESS_AT 调整"]
    end

    subgraph Phase_H["Phase H (P1) — 卡片化"]
        H1["H1: EpisodicCard 类"]
        H2["H2: _store_episodic 重构"]
        H3["H3: get_context Level 3 适配"]
    end

    subgraph Phase_I["Phase I (P1) — 队列化"]
        I1["I1: archive_queue.py"]
        I2["I2: memory_archive_job 表"]
        I3["I3: api/main.py 替换"]
        I4["I4: lifespan 启动/停止"]
    end

    D1 --> E1
    D1 --> G3
    D1 --> I2
    D4 --> F4
    E1 --> F1
    E1 --> G1
    E1 --> H1
    F1 --> F4
    F2 --> F4
    F3 --> F4
    G1 --> G2
    G3 --> G2
    G2 --> G4
    D2 --> G5
    G5 --> G6
    D3 --> H2
    G1 --> H2
    H1 --> H2
    H2 --> H3
    I1 --> I3
    I2 --> I3
    I3 --> I4
```

> ⚠️ **Phase F 和 Phase I 可并行开发**（F 改 MemoryManager 内部逻辑，I 改 api/main.py 触发方式，互不冲突）。
> Phase G 依赖 D1（SQLite 基础设施）和 E1（术语基础），建议在 D1 完成后启动。
> Phase H 依赖 D3（range 引用）和 G1（回合摘要作为卡片来源），应在 G 之后实施。

---

## Phase E-1：Redis 降级为纯热缓存（设计原则声明）

> 目标：修正 `memory/conversation_memory.py` 的注释和文档，明确 Redis = 热缓存、SQLite = 权威存储。
> 需求：R-MDQ01
> 原则：只改注释，不改代码逻辑。零测试回归风险。

### E1.1 文件：`memory/conversation_memory.py`

**模块 docstring（第 1-12 行）**：

将：
```python
"""
亮点：多轮对话记忆管理

三级记忆架构，模拟人类记忆机制：
  1. 工作记忆（Redis）—— 当前会话的最近 N 条消息，毫秒级读写
  2. 情景记忆（ChromaDB）—— 跨会话的历史对话，按语义相似度检索
  3. 用户画像（ChromaDB）—— 从对话中提炼的长期偏好和实体
...
"""
```

改为：
```python
"""
亮点：多轮对话记忆管理

四层记忆架构：
  1. 短期记忆-热缓存（Redis）—— 当前会话的最近 N 条消息，毫秒级读写。
     设计原则：Redis 仅作为热缓存层，TTL 过期后数据可丢失。
     权威存储为 SQLite session_message_log（由 memory/session_log.py 管理）。
  2. 短期记忆-权威存储（SQLite）—— 每轮消息的可靠持久化，不依赖 Redis TTL。
  3. 长期记忆-情景（ChromaDB）—— 跨会话的结构化情景记忆卡片，按语义相似度检索。
  4. 长期记忆-画像（ChromaDB）—— 从对话中提炼的长期偏好和实体。

关键设计：
  - Redis = 热缓存（可丢失），SQLite = 权威存储（不可丢），ChromaDB = 语义检索（可重建）
  - 上下文构建时多层记忆融合，按确定性→语义→时效性排序
  - 短期记忆超过阈值时自动压缩（LLM 摘要），防止 context 爆炸
  ...
```

**`MemoryManager` 类 docstring（约第 260 行）**：

增加设计原则说明：
```python
class MemoryManager:
    """多轮对话记忆管理器。

    设计原则：
      - Redis 仅作为热缓存层，存储最近 N 条消息供快速读取。
        所有消息同时写入 SQLite session_message_log 作为权威存储。
        Redis 数据可丢失（TTL 过期/重启/内存淘汰），不影响数据完整性。
      - ChromaDB 存储结构化情景记忆卡片（EpisodicCard），
        用于跨会话语义检索。原文通过 source_message_range 从 SQLite 回查。
      - 归档任务通过 ArchiveQueue 可靠队列执行，不依赖 fire-and-forget。
    """
```

### E1.2 `add_message()` 方法注释

在第 340 行 `add_message()` 的 Redis 写入处增加注释：
```python
async def add_message(self, user_id, conv_id, role, content, metadata=None):
    # 1. Redis 热缓存（毫秒级读写，可丢失，不承担长期保存责任）
    self._redis.lpush(key, json.dumps({...}))
    self._redis.expire(key, 86400)

    # 2. SQLite 权威存储（同步写入，消息永不丢失）
    if self._session_log:
        ...
```

**验收检查**：
- [ ] 改动范围仅限注释/docstring，`git diff` 不含逻辑代码变更
- [ ] 全量回归测试通过

---

## Phase F-1~F-4：归档价值判断

> 目标：`archive_session_to_agent_memory()` 不再只看消息条数，改为规则过滤 + LLM 价值评分。
> 需求：R-MDQ02
> 依赖：R-MA09（已从 SQLite 读取全量消息）

### F1.1 新增 `_is_trivial_session()` — 规则过滤

**文件**：`memory/conversation_memory.py`，`MemoryManager` 类

```python
# 纯问候/确认/告别词列表（零成本规则过滤）
_TRIVIAL_PATTERNS = [
    "你好", "您好", "hi", "hello", "hey",
    "谢谢", "感谢", "thanks", "thank you",
    "再见", "拜拜", "bye", "goodbye",
    "你是谁", "你是什么", "what are you",
    "好的", "ok", "okay", "明白了", "知道了",
    "在吗", "在不在", "are you there",
]

@staticmethod
def _is_trivial_session(messages: List) -> bool:
    """判定会话是否无归档价值（纯问候/确认/告别）。

    规则（全部满足才判定为 trivial）：
    1. 所有用户消息均匹配 _TRIVIAL_PATTERNS 之一
    2. 无任何用户消息长度 >= 20 字符
    3. 所有 assistant 回复长度 < 50 字符
    """
    user_msgs = [m for m in messages if str(m.get("role", "")) == "user"]
    assistant_msgs = [m for m in messages if str(m.get("role", "")) == "assistant"]

    # 无用户消息 → trivial
    if not user_msgs:
        return True

    # 检查用户消息
    for m in user_msgs:
        content = str(m.get("content", "")).strip()
        if len(content) >= 20:
            return False  # 有实质性内容
        if not any(p in content.lower() for p in _TRIVIAL_PATTERNS):
            return False  # 不匹配任何 trivial 模式

    # 检查 assistant 回复是否有实质性内容
    for m in assistant_msgs:
        if len(str(m.get("content", "")).strip()) >= 50:
            return False

    return True
```

### F2.1 新增 `_score_memory_value()` — LLM 评分

```python
async def _score_memory_value(self, messages: List) -> float:
    """用 LLM 评估会话的记忆价值，返回 0.0~1.0。

    评分维度：
    - 项目决策（权重 0.35）："决定用方案A""最终选了XXX"
    - 用户偏好（权重 0.25）："我不喜欢太长的回复""我习惯先大纲再内容"
    - 文档结论（权重 0.25）："这个文档的风险点是...""第3章缺少引用"
    - 待办事项（权重 0.15）："下次记得检查...""还需要补充..."

    LLM 不可用或超时 → 降级返回 0.5（中性值，触发归档）
    """
    text = "\n".join(
        f"{m.get('role', '?')}: {str(m.get('content', ''))[:200]}"
        for m in messages[-20:]
    )
    prompt = f"""评估以下对话的记忆价值（0.0~1.0），返回纯数字。
评分标准：
- 0.0~0.2：纯闲聊/问候/测试
- 0.3~0.5：一般问答，无长期价值
- 0.6~0.8：包含项目决策、用户偏好、文档结论
- 0.9~1.0：包含重要决策、关键发现、待办事项

对话：
{text}

只返回一个浮点数，如 0.75。"""

    try:
        resp = await self._client.messages.create(
            model=self._model, max_tokens=16, temperature=0.0,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = resp.content[0].text.strip()
        score = float(raw)
        return max(0.0, min(1.0, score))
    except Exception as ex:
        logger.warning("记忆价值评分失败，降级为中性值 0.5: %s", ex)
        return 0.5  # 降级：不确定时宁可归档
```

### F3.1 新增幂等与状态标记方法

```python
async def _already_archived(self, user_id: str, conv_id: str) -> bool:
    """检查是否已归档（通过 session_message_log 的 archived_status 字段）。"""
    if not self._session_log:
        return False
    try:
        count = await self._session_log.get_archived_count(user_id, conv_id)
        return count > 0
    except Exception:
        return False

async def _mark_archived_success(self, user_id: str, conv_id: str) -> None:
    """标记会话已归档成功。"""
    if self._session_log:
        try:
            await self._session_log.mark_archived_bulk(
                user_id, conv_id, status="SUCCESS"
            )
        except Exception as ex:
            logger.warning("标记归档成功失败: %s", ex)

async def _mark_archived_skipped(self, user_id: str, conv_id: str, reason: str) -> None:
    """标记会话跳过归档。"""
    if self._session_log:
        try:
            await self._session_log.mark_archived_bulk(
                user_id, conv_id, status="SKIPPED", reason=reason
            )
        except Exception as ex:
            logger.warning("标记归档跳过失败: %s", ex)
```

### F4.1 前置：新增 `_get_full_session_messages()` 辅助方法

**文件**：`memory/conversation_memory.py`，`MemoryManager` 类

```python
async def _get_full_session_messages(self, user_id: str, conv_id: str) -> List[Dict]:
    """从 SQLite 读取全量会话消息（优先），Redis fallback。
    
    R-MA09 已将归档的数据源从 Redis 改为 SQLite。
    本方法封装读取逻辑，供 archive_session_to_agent_memory() 和
    _score_memory_value() 使用。
    """
    if self._session_log:
        try:
            rows = await self._session_log.get_messages(user_id, conv_id, limit=200)
            if rows:
                return [dict(r) for r in rows]
        except Exception as ex:
            logger.warning("SQLite 读取全量消息失败，降级到 Redis: %s", ex)
    
    # Fallback: Redis
    msgs = await self.get_short_term_messages(user_id, conv_id)
    return [
        {"role": m.role.value, "content": m.content, "metadata": m.metadata}
        for m in msgs
    ]
```

### F4.2 重构 `archive_session_to_agent_memory()` 主流程

```python
async def archive_session_to_agent_memory(
    self, agent_memory_store, user_id, conv_id, doc_id=None
):
    """将会话关键结论归档到 Agent Memory（价值驱动 + 幂等）。"""
    # 0. 从 SQLite 读取全量消息（R-MA09 已改造）
    messages = await self._get_full_session_messages(user_id, conv_id)

    # 1. 规则过滤（零成本）
    if self._is_trivial_session(messages):
        logger.debug("会话判定为 trivial，跳过归档: user=%s conv=%s", user_id, conv_id)
        await self._mark_archived_skipped(user_id, conv_id, "trivial")
        return

    # 2. 幂等检查
    if await self._already_archived(user_id, conv_id):
        logger.debug("会话已归档，跳过: user=%s conv=%s", user_id, conv_id)
        return

    # 3. 价值评分（LLM，仅对候选消息执行）
    memory_score = await self._score_memory_value(messages)
    if memory_score < float(os.getenv("SESSION_ARCHIVE_MIN_SCORE", "0.3")):
        logger.debug(
            "会话记忆价值过低 (%.2f)，跳过归档: user=%s conv=%s",
            memory_score, user_id, conv_id
        )
        await self._mark_archived_skipped(user_id, conv_id, f"low_value({memory_score:.2f})")
        return

    # 4. 执行归档（LLM 提取关键结论）
    text = "\n".join(
        f"{m.get('role', '?')}: {str(m.get('content', ''))}"
        for m in messages[-30:]
    )
    prompt = f"""从以下对话中提取关键结论和发现（JSON 格式）。
对话:
{text}

返回格式: {{"findings": ["结论1", "结论2"], "risks": ["风险1"], "decisions": ["决策1"]}}"""

    try:
        resp = await self._client.messages.create(
            model=self._model, max_tokens=512, temperature=0.0,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = resp.content[0].text
        s, e = raw.find("{"), raw.rfind("}") + 1
        if s >= 0 and e > s:
            data = json.loads(raw[s:e])
            for finding in data.get("findings", []):
                agent_memory_store.add_record(
                    trace_id=f"archive_{conv_id}", user_id=user_id, conv_id=conv_id,
                    doc_id=doc_id, agent_type="archiver",
                    memory_type="session_archive", source_type="auto_archive",
                    content=finding,
                )
            for decision in data.get("decisions", []):
                agent_memory_store.add_record(
                    trace_id=f"archive_{conv_id}", user_id=user_id, conv_id=conv_id,
                    doc_id=doc_id, agent_type="archiver",
                    memory_type="decision_archive", source_type="auto_archive",
                    content=decision,
                )
            # 风险类保留原有逻辑
            for risk in data.get("risks", []):
                agent_memory_store.add_record(
                    trace_id=f"archive_{conv_id}", user_id=user_id, conv_id=conv_id,
                    doc_id=doc_id, agent_type="archiver",
                    memory_type="risk_archive", source_type="auto_archive",
                    content=risk,
                )
            await self._mark_archived_success(user_id, conv_id)
            logger.info("会话归档完成: user=%s conv=%s score=%.2f", user_id, conv_id, memory_score)
    except Exception as ex:
        logger.warning("会话归档失败: user=%s conv=%s error=%s", user_id, conv_id, ex)
        raise  # 让 ArchiveQueue 捕获并重试
```

### F5.1 单元测试

**文件**：`tests/test_context_memory_enhance.py`，扩展 `TestSessionArchive` 类

| 测试 | 覆盖 |
|------|------|
| `test_trivial_session_skipped` | 纯问候 2 条 → `_is_trivial_session` → True → 跳过归档 |
| `test_short_but_valuable_session_archived` | "决定用方案A" / "好的" → 2 条 → 非 trivial → LLM 评分 > 0.3 → 归档 |
| `test_low_value_session_skipped` | "今天天气怎么样" / "晴天" → 无决策/偏好/结论 → score < 0.3 → 跳过 |
| `test_already_archived_skipped` | 同一会话归档两次 → 第二次幂等跳过 |
| `test_score_memory_value_fallback` | LLM 不可用 → `_score_memory_value` 降级返回 0.5 |
| `test_mark_archived_status` | 归档后 → `session_message_log.archived_status` = SUCCESS |

---

## Phase G-1~G-6：两级压缩

> 目标：Level A（轻量回合摘要）覆盖短对话，Level B（滚动摘要）覆盖长对话。
> 需求：R-MDQ03
> 依赖：D1（SQLite 基础设施）、E1（术语基础）

### G1.1 新增 `_generate_turn_summary()` — 纯规则回合摘要

**文件**：`memory/conversation_memory.py`，`MemoryManager` 类

```python
@staticmethod
def _generate_turn_summary(messages: List[Message]) -> str:
    """纯规则提取回合摘要，不调 LLM。

    提取维度：
    - 用户问了几个问题（取前 3 个，每个截断到 80 字符）
    - 助手用了哪些 Agent 类型
    - 是否涉及文档操作
    """
    user_msgs = [m for m in messages if m.role == MsgRole.USER]
    assistant_msgs = [m for m in messages if m.role == MsgRole.ASSISTANT]

    user_questions = [m.content[:80] for m in user_msgs[-4:]]
    agent_types = list(set(
        str(m.metadata.get("agent_type", ""))
        for m in assistant_msgs
        if m.metadata.get("agent_type")
    ))

    parts = [f"用户询问了 {len(user_msgs)} 个问题"]
    if user_questions:
        parts.append(f"主要内容：{'；'.join(user_questions[:3])}")
    if agent_types:
        parts.append(f"助手角色：{', '.join(agent_types)}")

    return "。".join(parts) + "。"
```

### G2.1 新增 `_maybe_generate_turn_summary()` — 触发逻辑（消息数触发）

> ⚠️ **闲置超时检查（10 分钟无新消息触发 Level A）暂缓实施。**
> 原因：闲置超时检查需要 asyncio 延迟任务 + 取消机制，实现复杂度较高。
> 首期仅实现消息数触发（TURN_SUMMARY_AT=8），闲置超时作为 G2.2 后续迭代。
> 影响：如果用户在 7 条消息后停止，该会话没有回合摘要。但 Level B 压缩（12 条）
> 和归档价值判断（R-MDQ02）仍能覆盖此类会话的部分信息。

```python
async def _maybe_generate_turn_summary(self, user_id: str, conv_id: str) -> None:
    """条件触发回合摘要（Level A 压缩）。

    触发条件：消息数达到 TURN_SUMMARY_AT（默认 8）。
    闲置超时触发（TURN_SUMMARY_IDLE_SEC）暂缓实施，留待后续迭代。
    """
    if not self._session_log:
        return

    messages = await self.get_short_term_messages(user_id, conv_id)
    threshold = int(os.getenv("TURN_SUMMARY_AT", "8"))

    if len(messages) < threshold:
        return

    # 检查是否已有同 range 的摘要（幂等）
    msg_count = len(messages)
    if await self._session_log.has_turn_summary(user_id, conv_id, msg_count):
        return

    summary = self._generate_turn_summary(messages)
    try:
        await self._session_log.insert_turn_summary(
            user_id, conv_id,
            summary=summary,
            message_count=msg_count,
            source_message_range=f"0-{msg_count - 1}",
        )
        logger.debug("回合摘要生成: user=%s conv=%s messages=%d", user_id, conv_id, msg_count)
    except Exception as ex:
        logger.warning("回合摘要写入失败: %s", ex)
```

### G3.1 新增 SQLite `session_cards` 表

**文件**：`memory/session_log.py`（扩展）

```sql
CREATE TABLE IF NOT EXISTS session_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    conv_id TEXT NOT NULL,
    card_type TEXT NOT NULL DEFAULT 'turn_summary',
    summary TEXT NOT NULL,
    message_count INTEGER NOT NULL,
    source_message_range TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_session_cards_lookup
    ON session_cards(user_id, conv_id, created_at DESC);
```

**`SessionLog` 新增方法**：
- `insert_turn_summary(user_id, conv_id, summary, message_count, source_message_range)` — 写入回合摘要
- `has_turn_summary(user_id, conv_id, message_count)` — 幂等检查
- `get_latest_turn_summaries(user_id, conv_id, limit=3)` — 读取最近摘要（用于 `get_context` 恢复）

### G4.1 `add_message()` 集成

在 `add_message()` 的 Redis 写入和 SQLite 写入之后，压缩检查之前插入：

```python
async def add_message(self, user_id, conv_id, role, content, metadata=None):
    # 1. Redis 热缓存
    # 2. SQLite 权威存储
    ...

    # 2.5 Level A 回合摘要（新增，在 Level B 压缩之前）
    await self._maybe_generate_turn_summary(user_id, conv_id)

    # 3. Level B 滚动压缩（原有逻辑，STM_COMPRESS_AT 从 15 降为 12）
    if self._redis.llen(key) >= self.STM_COMPRESS_AT:
        await self._compress(user_id, conv_id)
```

### G5.1 `get_context()` 恢复链路集成

在 `_get_short_term_with_fallback()` 的 Level 2（SQLite 恢复）中顺带加载回合摘要：

```python
async def _get_short_term_with_fallback(self, user_id, conv_id) -> List[Message]:
    # Level 1: Redis
    ...

    # Level 2: SQLite
    if self._session_log:
        rows = await self._session_log.get_messages(user_id, conv_id, limit=20)
        if rows:
            # 顺带加载回合摘要
            turn_summaries = await self._session_log.get_latest_turn_summaries(
                user_id, conv_id, limit=3
            )
            # 摘要注入到 MemoryContext.summary 字段（与现有滚动摘要合并）
            ...
```

### G6.1 `STM_COMPRESS_AT` 默认值调整

```python
# 旧
COMPRESS_AT = 15

# 新
STM_COMPRESS_AT = int(os.getenv("STM_COMPRESS_AT", "12"))
```

### G7.1 单元测试

| 测试 | 覆盖 |
|------|------|
| `test_turn_summary_generated_at_8` | 8 条消息 → Level A 触发 → SQLite 有回合摘要 |
| `test_turn_summary_idempotent` | 同一 range 重复触发 → 不重复写 |
| `test_turn_summary_content` | 摘要包含用户问题和 Agent 类型 |
| `test_level_b_compress_at_12` | 12 条消息 → Level B 触发（不等到 15） |
| `test_level_a_not_block_level_b` | 14 条消息 → Level A 已触发 + Level B 正常触发 |
| `test_session_cards_recovery` | Redis 空 → SQLite 恢复 → session_cards 摘要加载 |

---

## Phase H-1~H-3：ChromaDB 情景记忆卡片化

> 目标：ChromaDB episodic 存结构化 EpisodicCard，不再存原文截断文本。
> 需求：R-MDQ04
> 依赖：D3（range 引用）、G1（回合摘要）

### H1.1 新增 `EpisodicCard` 数据类

**文件**：`memory/conversation_memory.py`

```python
@dataclass
class EpisodicCard:
    """情景记忆卡片 —— ChromaDB episodic memory 的存储单元。

    设计原则：
    - documents 字段只存语义内容（summary + key_points），不含原文噪音
    - 原文通过 source_message_range 从 SQLite 按需回查
    - metadata 保留完整结构化信息供过滤和排序
    """
    user_id: str
    conv_id: str
    summary: str
    key_points: List[str] = field(default_factory=list)
    entities: List[str] = field(default_factory=list)
    source_message_range: str = ""
    message_count: int = 0
    importance: float = 0.5
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    doc_id: str = ""

    def to_document_text(self) -> str:
        """生成 ChromaDB documents 字段文本（纯语义内容）。"""
        parts = [self.summary]
        if self.key_points:
            parts.append("关键点：" + "；".join(self.key_points))
        return " ".join(parts)

    def to_metadata(self) -> Dict[str, Any]:
        """生成 ChromaDB metadata 字典。"""
        return {
            "user_id": self.user_id,
            "conv_id": self.conv_id,
            "doc_id": self.doc_id,
            "card_type": "session_card",
            "key_points": json.dumps(self.key_points, ensure_ascii=False),
            "entities": json.dumps(self.entities, ensure_ascii=False),
            "source_message_range": self.source_message_range,
            "message_count": self.message_count,
            "importance": self.importance,
            "ts": self.created_at,
        }
```

### H2.1 重构 `_store_episodic()`

```python
async def _store_episodic(
    self,
    user_id: str,
    conv_id: str,
    summary: str,
    message_count: int = 0,
    source_message_range: str = "",
    doc_id: Optional[str] = None,
    key_points: Optional[List[str]] = None,
    entities: Optional[List[str]] = None,
    importance: float = 0.5,
) -> None:
    """将压缩后的会话摘要以 EpisodicCard 格式存入 ChromaDB。"""
    card = EpisodicCard(
        user_id=user_id,
        conv_id=conv_id,
        summary=summary,
        key_points=key_points or [],
        entities=entities or [],
        source_message_range=source_message_range,
        message_count=message_count,
        importance=importance,
        doc_id=doc_id or "",
    )

    memory_id = f"episodic_{user_id}_{conv_id}_{int(time.time())}"

    self._episodic.add(
        ids=[memory_id],
        documents=[card.to_document_text()],      # 纯语义内容
        metadatas=[card.to_metadata()],           # 结构化元数据
    )
    logger.debug(
        "EpisodicCard 写入: user=%s conv=%s range=%s points=%d entities=%d",
        user_id, conv_id, source_message_range,
        len(card.key_points), len(card.entities),
    )
```

### H2.2 新增 `_extract_key_points_from_summary()`

**文件**：`memory/conversation_memory.py`，`MemoryManager` 类

```python
@staticmethod
def _extract_key_points_from_summary(summary: str, max_points: int = 5) -> List[str]:
    """从 LLM 生成的摘要文本中提取关键点（纯规则，不调 LLM）。
    
    策略：按句号/分号/换行分割，取包含关键动词的句子。
    关键动词包括：决定、发现、需要、缺少、存在、确认、修改、优化。
    """
    KEY_VERBS = ["决定", "发现", "需要", "缺少", "存在", "确认", "修改", "优化",
                  "建议", "应该", "必须", "不能", "问题", "风险", "结论"]
    
    sentences = re.split(r'[。；;\n]', summary)
    points = []
    for s in sentences:
        s = s.strip()
        if len(s) < 10:
            continue
        if any(v in s for v in KEY_VERBS):
            points.append(s[:120])
        if len(points) >= max_points:
            break
    return points
```

### H2.3 `_compress()` 中调用更新

```python
async def _compress(self, user_id, conv_id):
    ...
    # 生成 key_points（从回合摘要或简单规则提取）
    key_points = self._extract_key_points_from_summary(summary)

    await self._store_episodic(
        user_id, conv_id,
        summary=summary,
        message_count=len(to_compress),
        source_message_range=f"0-{len(to_compress)-1}",
        doc_id=related_doc_id or None,
        key_points=key_points,
        importance=0.7,  # 压缩级摘要默认较高重要性
    )
```

### H3.1 `get_context()` 恢复链路 Level 3 适配

在 `_get_short_term_with_fallback()` 的 Level 3（ChromaDB fallback）中：

```python
# Level 3: ChromaDB episodic（按 conv_id 精确过滤）
try:
    results = self._episodic.get(
        where={"user_id": user_id, "conv_id": conv_id},
        limit=3,
    )
    if results and results.get("metadatas"):
        cards = []
        for meta in results["metadatas"]:
            # 解析 EpisodicCard 元数据
            source_range = meta.get("source_message_range", "")
            if source_range and self._session_log:
                # 从 SQLite 按 range 回查原文
                start, end = source_range.split("-")
                original_msgs = await self._session_log.get_message_range(
                    user_id, conv_id, int(start), int(end)
                )
                # 注入上下文
                ...
except Exception:
    pass
```

### H4.1 单元测试

| 测试 | 覆盖 |
|------|------|
| `test_episodic_card_to_document_text` | `to_document_text()` 不含原文噪音 |
| `test_episodic_card_metadata` | metadata 含 key_points、entities、source_message_range |
| `test_store_episodic_creates_card` | `_store_episodic()` → ChromaDB 查询 → 是 EpisodicCard 格式 |
| `test_recover_from_card_range` | ChromaDB 卡片 → source_message_range → SQLite 回查原文 |

---

### SessionLog 扩展方法汇总（跨 Phase F/G/I 所需的新增方法）

以下方法均需在 `memory/session_log.py` 的 `SessionLog` 类中新增：

| 方法 | 所属 Phase | 用途 |
|------|----------|------|
| `get_archived_count(user_id, conv_id) -> int` | Phase F | `_already_archived()` 幂等检查 |
| `mark_archived_bulk(user_id, conv_id, status, reason="")` | Phase F | 批量标记消息归档状态 |
| `has_turn_summary(user_id, conv_id, message_count) -> bool` | Phase G | 回合摘要幂等检查 |
| `insert_turn_summary(user_id, conv_id, summary, message_count, source_message_range)` | Phase G | 写入回合摘要到 session_cards 表 |
| `get_latest_turn_summaries(user_id, conv_id, limit=3) -> List[Dict]` | Phase G | 读取最近回合摘要 |
| `get_message_range(user_id, conv_id, start_index, end_index) -> List[Dict]` | Phase D/H | 按 source_message_range 回查原文 |
| `enqueue_archive_job(user_id, conv_id, doc_id) -> int` | Phase I | 写入 memory_archive_job (PENDING) |
| `fetch_pending_jobs(limit=10) -> List[Dict]` | Phase I | 拉取待处理/失败 job |
| `mark_job_success(job_id)` | Phase I | 标记 job 成功 |
| `mark_job_failed(job_id, error)` | Phase I | 标记 job 失败（含重试逻辑） |
| `cleanup_old_jobs(days=7)` | Phase I | 清理过期 job |

> 注：`get_message_range()` 已在 R-MA08 的 `session_log.py` 基础设计中定义，此处仅确认接口。

---

## Phase I-0：初始化顺序约束

> ⚠️ ArchiveQueue 依赖 MemoryManager（需要调用 `archive_session_to_agent_memory()`），
> 因此在 `api/main.py` 的 `lifespan()` 中，MemoryManager 必须在 ArchiveQueue 之前初始化。
> 
> 初始化顺序：
> ```
> 1. SessionLog
> 2. MemoryManager (注入 SessionLog)
> 3. AgentMemoryStore
> 4. ArchiveQueue (注入 MemoryManager + AgentMemoryStore)
> 5. await archive_queue.start()
> ```

---

## Phase I-1~I-4：归档任务队列化

> 目标：归档从 `asyncio.create_task`（fire-and-forget）改为持久化 job 队列 + 定时扫描器。
> 需求：R-MDQ05
> 依赖：D1（SQLite 基础设施），可与 Phase F 并行开发

### I1.1 新增文件：`memory/archive_queue.py`

```python
"""
ArchiveQueue — 可靠的归档任务队列

替代 asyncio.create_task() 的 fire-and-forget 模式。
基于 SQLite 持久化 job 表 + 后台定时扫描器。

使用方式：
    queue = ArchiveQueue(db_path=..., memory_manager=...)
    await queue.start()   # 启动后台扫描器
    await queue.enqueue(user_id, conv_id, doc_id)  # 提交归档任务
    await queue.stop()    # 优雅停止
"""

import asyncio
import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)


class ArchiveQueue:
    """归档任务队列。

    特性：
    - 任务持久化到 SQLite，服务重启不丢失
    - 后台定时扫描（默认 30s 间隔）
    - 失败自动重试（最多 3 次）
    - 超限标记 DEAD + 告警
    - 环境变量 ARCHIVE_QUEUE_ENABLED=0 可降级为旧行为
    """

    SCAN_INTERVAL = 30  # 秒
    MAX_RETRIES = 3

    def __init__(self, db_path: str, memory_manager: Any, agent_memory_store: Any = None):
        self._db_path = db_path
        self._memory = memory_manager
        self._agent_memory = agent_memory_store
        self._running = False
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        """启动后台扫描器。"""
        self._running = True
        self._task = asyncio.create_task(self._scan_loop())
        logger.info("ArchiveQueue 后台扫描器已启动 (interval=%ds)", self.SCAN_INTERVAL)

    async def stop(self) -> None:
        """优雅停止：等待进行中的 job 完成。"""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("ArchiveQueue 后台扫描器已停止")

    async def enqueue(self, user_id: str, conv_id: str, doc_id: str = "") -> None:
        """提交归档任务。"""
        # 实现：写入 memory_archive_job 表，status=PENDING
        ...

    async def _scan_loop(self) -> None:
        """后台扫描循环。"""
        while self._running:
            try:
                await self._process_pending_jobs()
            except Exception as ex:
                logger.error("ArchiveQueue 扫描异常: %s", ex)
            await asyncio.sleep(self.SCAN_INTERVAL)

    async def _process_pending_jobs(self) -> None:
        """拉取并处理 PENDING/FAILED 状态的任务。"""
        ...
```

### I2.1 扩展 `memory/session_log.py` — 新增 `memory_archive_job` 表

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

**`SessionLog` 新增方法**：
- `enqueue_archive_job(user_id, conv_id, doc_id)` → 写入 PENDING
- `fetch_pending_jobs(limit=10)` → 拉取 status IN (PENDING, FAILED) 且 retry_count < max_retries
- `mark_job_success(job_id)` → status=SUCCESS
- `mark_job_failed(job_id, error)` → retry_count++, status=FAILED/DEAD
- `cleanup_old_jobs(days=7)` → 清理 SUCCESS/DEAD 超 7 天的 job

### I3.1 修改 `api/main.py`

```python
# 旧（删除）
asyncio.create_task(
    _memory.archive_session_to_agent_memory(
        _agent_memory, req.user_id, conv_id
    )
)

# 新（替换）
if _archive_queue:
    await _archive_queue.enqueue(req.user_id, conv_id, req.doc_id or "")
```

### I4.1 `lifespan()` 集成

```python
from memory.archive_queue import ArchiveQueue

async def lifespan(app: FastAPI):
    global _archive_queue

    # ... 现有初始化 ...

    # 初始化归档队列
    if os.getenv("ARCHIVE_QUEUE_ENABLED", "1") not in ("0", "false", "no"):
        _archive_queue = ArchiveQueue(
            db_path=os.getenv("DOCFLOW_DB_PATH", "./data/docflow/docflow.sqlite3"),
            memory_manager=_memory,
            agent_memory_store=_agent_memory,
        )
        await _archive_queue.start()
    else:
        _archive_queue = None
        logger.info("ArchiveQueue 已禁用，降级为 asyncio.create_task 模式")

    yield

    # shutdown
    if _archive_queue:
        await _archive_queue.stop()
```

### I5.1 单元测试

| 测试 | 覆盖 |
|------|------|
| `test_enqueue_creates_pending_job` | enqueue → SQLite 有 PENDING job |
| `test_scan_processes_job` | 扫描器运行 → job status → SUCCESS |
| `test_retry_on_failure` | 模拟归档失败 → retry_count++ → 重试 |
| `test_max_retries_dead` | retry_count >= 3 → status=DEAD |
| `test_queue_disabled_fallback` | ARCHIVE_QUEUE_ENABLED=0 → 降级为 create_task |
| `test_graceful_shutdown` | stop() → 进行中 job 完成 → 扫描器停止 |

---

## 3. 测试策略

### 3.1 总体策略

| Phase | 策略 |
|-------|------|
| Phase E | 纯注释，只跑全量回归确认无行为变更 |
| Phase F | 新增 6 条测试 + 更新现有 `TestSessionArchive` 测试 |
| Phase G | 新增 6 条测试 + 新增 `test_session_cards.py` |
| Phase H | 新增 4 条测试 + 更新现有 episodic 相关测试 |
| Phase I | 新增 6 条测试 + 新增 `test_archive_queue.py` |

全量回归命令：`python -m pytest -q --tb=short`

### 3.2 测试文件清单

| 文件 | 操作 |
|------|------|
| `tests/test_context_memory_enhance.py` | 更新（F5, G7） |
| `tests/test_session_log.py` | 扩展（G3 新表，I2 新表） |
| `tests/test_session_cards.py` | **新增**（G7） |
| `tests/test_archive_queue.py` | **新增**（I5） |
| `tests/test_agent_memory.py` | 确认通过（无回归） |

---

## 4. 风险点

| 风险 | 等级 | 缓解措施 |
|------|------|---------|
| `_score_memory_value()` LLM 调用增加延迟 | 中 | 异步执行（已在 ArchiveQueue 中），不阻塞 /chat 响应；失败降级为中性值 0.5 |
| `_is_trivial_session()` 规则误判 | 低 | 规则偏保守（只过滤明确无价值内容）；有 LLM 评分作为第二道防线 |
| 回合摘要闲置超时检查实现复杂 | 中 | Phase G 首批只做消息数触发；闲置超时通过 `asyncio` 延迟任务实现，失败不影响主流程 |
| 已有 ChromaDB episodic 数据与新卡片格式不兼容 | 低 | 不迁移旧数据；新卡片增加 `card_type` 字段区分；检索时过滤 `card_type IS NULL`（旧数据） |
| `ArchiveQueue` 后台扫描器增加 SQLite 写压力 | 低 | 仅在 `/chat` 响应后 enqueue（低频）；扫描间隔 30s；每批 limit 10 |
| Phase I 替换 `asyncio.create_task` 后 `/chat` 响应格式变化 | 低 | `/chat` 返回不变（enqueue 不阻塞响应）；`ARCHIVE_QUEUE_ENABLED=0` 可快速回滚 |

---

## 5. 文档同步

代码改动完成后需同步更新：

| 文档 | 改动 |
|------|------|
| `doc/modules/memory.md` | 增加四层架构图、设计原则声明、session_cards 表说明、EpisodicCard 格式说明、ArchiveQueue 说明 |
| `doc/requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md` | R-MA10（远期归档队列化）增加引用：已于 R-MDQ05 提前实施 |
| `doc/requirements/CONTEXT_MEMORY_REQUIREMENT.md` | R-CM07 状态更新：归档质量增强已落地 |
| `doc/IMPLEMENTATION_TRACKER.md` | 新增 R-MDQ01~R-MDQ05 条目 |
