# DocFlow 记忆架构术语与分层精修 — 执行计划

日期：2026-06-26

> 2026-07-28 存储更新：`SessionLog` 现通过关系兼容层写 MySQL 8.4；旧 `DOCFLOW_DB_PATH` 和 SQLite 脚本不得用于当前部署。

> 对照 `../requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md`。
> 本文档给出从当前代码到全部需求完成的**分步实施方案**。
> 每一节对应一个可独立提交的变更单元。

---

## 0. 必须先固定的代码事实

当前 DocFlow 的真实链路决定了本计划的切入点：

1. **`memory/conversation_memory.py`** 是唯一的多轮记忆管理入口。`MemoryManager.add_message()` 写入 Redis（当前叫"工作记忆"），`get_context()` 构建完整上下文，`_compress()` 做 LLM 摘要压缩并归档到 ChromaDB。
2. **`agents/context_builder.py`** 的 `ContextBuilder` 只负责消息窗口的滑动窗口裁剪和 LLM 摘要压缩——它的注释写了三层模型，但实际代码不管长期记忆检索。
3. **`api/main.py`** 的 `lifespan()` 中创建 `MemoryManager` 实例（含 `AgentMemoryStore` 注入），并在 `/chat`、`/documents/chat` 等端点中调用 `get_context()` → `to_prompt_text()`，以及通过 `asyncio.create_task` 触发归档。
4. **`agents/base.py`** 的 `Request.context` 字段接收 `to_prompt_text()` 的输出字符串，拼入 system prompt 传给 LLM。
5. **`MemoryContext`** 的 `to_prompt_text()` 是各层记忆注入 prompt 的唯一汇聚点——当前优先级为 `agent_memory > summary > episodic > user_profile > working_memory`。
6. **`memory/agent_memory.py`** 的 `AgentMemoryStore` 通过 `search()` / `search_by_policy()` 提供语义检索，已在 `get_context()` 中自动注入。
7. **`gateway/router.py`** 已有 `gateway_message_log` 表使用 `DOCFLOW_DB_PATH` 指定的 `docflow.sqlite3`。Phase D 将复用此 SQLite 基础设施。
8. **测试文件** 中引用 `MemoryContext`、`MemoryManager` 的关键测试：
   - `tests/test_context_memory_enhance.py`（直接构造 `MemoryContext`，断言字段名）
   - `tests/test_agent_memory.py`（通过 `get_context()` 间接使用）
   - `tests/test_document_chat_sources.py`、`tests/test_ux_trace_1.py`、`tests/test_reasoning_streaming_api.py`（间接引用 `recent_messages`）
   - `tests/test_react_loop.py`（间接引用）
   - `tests/test_api_security.py`（间接引用）

---

## 1. 总览

```
Phase A（P0 — 术语修正，零行为变更）
  A1  重命名 conversation_memory.py 内部标识符
  A2  重构 MemoryContext 字段与 to_prompt_text() 注入顺序
  A3  更新所有调用方引用
  A4  更新 context_builder.py 模块文档注释
       ── 约 4 个文件修改，0 个新增文件

Phase B（P1 — 陈述性记忆）
  B1  新增 memory/declarative_memory.py
  B2  集成到 MemoryManager.get_context() 和 MemoryContext
  B3  集成到 api/main.py lifespan
  B4  单元测试
       ── 约 1 个新增文件 + 3 个修改文件

Phase C（P2 — WorkingMemoryBuilder，远期）
  C1  新增 agents/working_memory.py
       ── 本轮不实施，仅占位

Phase D（P0 — 短期记忆持久化，依赖 Phase A 重命名）
  D1  新增 session_message_log 表 + add_message() SQLite 同步写入
  D2  get_context() 恢复链路（Redis空→SQLite→ChromaDB→回填Redis）
  D3  _compress() 原文保全（存 range 引用，不截断文本）
  D4  archive_session_to_agent_memory() 从 SQLite 读取全量消息
       ── 约 1 个新增文件 + 2 个修改文件
```

**依赖关系**：

```mermaid
flowchart TB
    subgraph Phase A["Phase A (P0) — 术语修正"]
        A1["A1: conversation_memory 重命名"]
        A2["A2: MemoryContext 重构"]
        A3["A3: 调用方引用更新"]
        A4["A4: context_builder 注释"]
    end
    subgraph Phase B["Phase B (P1) — 陈述性记忆"]
        B1["B1: DeclarativeMemoryStore"]
        B2["B2: MemoryManager 集成"]
        B3["B3: api/main.py 集成"]
        B4["B4: 单元测试"]
    end
    subgraph Phase C["Phase C (P2) — 远期"]
        C1["C1: WorkingMemoryBuilder"]
    end
    subgraph Phase D["Phase D (P0) — 短期记忆持久化"]
        D1["D1: SQLite session_message_log 写入"]
        D2["D2: get_context 恢复链路"]
        D3["D3: _compress 原文保全"]
        D4["D4: 归档从 SQLite 读全量"]
    end

    A1 --> A2
    A2 --> A3
    A3 --> A4
    A2 --> B2
    B1 --> B2
    B2 --> B3
    B3 --> B4
    A4 --> C1
    B4 --> C1
    A2 --> D1
    D1 --> D2
    D1 --> D3
    D2 --> D4
    D3 --> D4
```

> ⚠️ **A1 和 A2 必须原子提交**（同一 commit 内完成），否则中间态 `_wm_key` 被删除但 `MemoryContext.recent_messages` 还未改名会导致调用方编译失败。
> Phase A 全部完成后运行全量回归，确认零行为变更后，再进入 Phase B 或 Phase D。
> **Phase D 依赖 Phase A 的重命名**（`get_short_term_messages()` 等新方法名），建议 Phase A → Phase D → Phase B 顺序交付。

---

## Phase A-1：重命名 conversation_memory.py 内部标识符

> 目标：`MemoryManager` 中所有 `_wm_*` / `working_memory` 标识符改为 `_stm_*` / `short_term`。
> 需求：R-MA01
> 原则：只改名，不改行为。不新增/删除任何逻辑。

### A1.1 文件：`memory/conversation_memory.py`

**需改动的标识符（逐个精确替换）**：

| 旧名 | 新名 | 位置（约） |
|------|------|-----------|
| `WORKING_MAX = 20` | `SHORT_TERM_MAX = 20` | `MemoryManager` 类属性 |
| `COMPRESS_AT = 15` | `STM_COMPRESS_AT = 15` | `MemoryManager` 类属性 |
| `self._wm_key(user_id, conv_id)` | `self._stm_key(user_id, conv_id)` | `add_message()`, `_compress()`, `get_context()` 等 |
| `self.WORKING_MAX` | `self.SHORT_TERM_MAX` | 类内部引用 |
| `self.COMPRESS_AT` | `self.STM_COMPRESS_AT` | `add_message()`, `_compress()` |
| `_get_working_memory()` | `get_short_term_messages()` | 方法名 + 所有调用处 |
| `"working_memory"` (CONTEXT_PRIORITY) | `"short_term_memory"` | `CONTEXT_PRIORITY` 字典 |
| 模块文档注释 "工作记忆（Redis）" | "短期记忆（Redis）" | 文件头部 docstring |
| `_wm_key` 静态方法 | `_stm_key` 静态方法 | 方法定义 + 所有调用处 |

**不改的内容**：
- `_episodic` / `_profile` / `_agent_memory_store` — 这些是正确的
- `add_message()` / `get_context()` / `_compress()` 的方法签名 — 保持不变
- Redis key 的实际格式（如 `wm:{user_id}:{conv_id}`）— 考虑到已有数据兼容，key 格式暂时不改，只改变量名

### A1.2 风险点

- **Redis key 格式**：当前 `_wm_key()` 返回 `f"wm:{user_id}:{conv_id}"`（硬编码 `wm:` 前缀）。本阶段暂不改 key 格式（避免数据迁移），只改变量名 `_wm_key` → `_stm_key`，方法内部仍返回相同格式的字符串。
- **测试中的字符串断言**：部分测试可能 `assert "工作记忆" in ...` 或检查 `_wm_key` 返回值。需逐个排查。

---

## Phase A-2：重构 MemoryContext 字段与 to_prompt_text()

> 目标：`MemoryContext` 字段重命名 + `to_prompt_text()` 注入优先级调整。
> 需求：R-MA03
> ⚠️ 必须与 A1 同一 commit。

### A2.1 `MemoryContext` 字段改动

**文件**：`memory/conversation_memory.py`，`MemoryContext` 数据类

```python
# 旧
@dataclass
class MemoryContext:
    recent_messages:  List[Message]   # 工作记忆：最近对话
    relevant_history: List[str]       # 情景记忆
    user_profile:     Dict[str, Any]  # 用户画像
    summary:          str
    agent_memories:   List[str] = field(default_factory=list)
    agent_memory_trace: List[Dict[str, Any]] = field(default_factory=list)

# 新
@dataclass
class MemoryContext:
    short_term_messages: List[Message]                     # 短期记忆：当前 session 最近消息
    declarative_facts:    Dict[str, str] = field(default_factory=dict)  # 陈述性长期记忆（KV 精确事实），Phase B 启用
    episodic_history:     List[str] = field(default_factory=list)       # 程序性长期记忆-情景
    user_profile:         Dict[str, Any] = field(default_factory=dict)  # 程序性长期记忆-画像
    agent_memories:       List[str] = field(default_factory=list)       # Agent 协作记忆
    summary:              str = ""                                       # 会话摘要
    agent_memory_trace:   List[Dict[str, Any]] = field(default_factory=list)
```

### A2.2 `to_prompt_text()` 注入优先级调整

**当前优先级**（旧）：
```
agent_memory > summary > episodic > user_profile > working_memory
```

**整改后优先级**（新）：
```
declarative_facts（确定性） > agent_memory > summary > episodic > user_profile > short_term
```

**改动要点**：
1. 新增 `[已知事实（确定）]` 段，置于最前（Phase A 中 `declarative_facts` 为空，不产生输出）
2. `recent_messages` → `short_term_messages`
3. `relevant_history` → `episodic_history`
4. 每段标注来源类型（确定性/语义检索）和可信度

### A2.3 CONTEXT_PRIORITY 字典

> ⚠️ `CONTEXT_PRIORITY` 当前仅在模块中定义，未被任何代码引用（死代码）。
> 更新它不会影响运行时行为，但需保持与 `to_prompt_text()` 注入顺序一致，作为设计文档。

```python
# 旧
CONTEXT_PRIORITY = {
    "agent_memory_verified": 1,
    "agent_memory": 2,
    "episodic": 3,
    "user_profile": 4,
    "working_memory": 5,
}

# 新
CONTEXT_PRIORITY = {
    "declarative_fact": 1,         # 陈述性事实 — 确定性，零误差，最高优先
    "agent_memory_verified": 2,
    "agent_memory": 3,
    "summary": 4,
    "episodic": 5,
    "user_profile": 6,
    "short_term_memory": 7,        # 短期记忆 — 零误差但受 token 约束
}
```

---

## Phase A-3：更新所有调用方引用

> 目标：全局搜索 `recent_messages`、`relevant_history`、`_get_working_memory`、`_wm_key` 等旧标识符，全部替换。
> 需求：R-MA01、R-MA03

### A3.1 需搜索的标识符

| 旧标识符 | 搜索范围 | 预计影响文件 |
|---------|---------|------------|
| `recent_messages` | 全项目 `*.py` | `conversation_memory.py`, `tests/test_context_memory_enhance.py`, `tests/test_document_chat_sources.py`, `tests/test_ux_trace_1.py`, `tests/test_reasoning_streaming_api.py` |
| `relevant_history` | 全项目 `*.py` | `conversation_memory.py`, `tests/test_context_memory_enhance.py` |
| `_get_working_memory` | 全项目 `*.py` | `conversation_memory.py` 内部 |
| `_wm_key` | 全项目 `*.py` | `conversation_memory.py` 内部 |
| `WORKING_MAX` | 全项目 `*.py` | `conversation_memory.py` 内部 |
| `COMPRESS_AT` | 全项目 `*.py` | `conversation_memory.py` 内部 |
| `"working_memory"` | 全项目 `*.py` | `conversation_memory.py` CONTEXT_PRIORITY |

### A3.2 关键调用方

**`api/main.py`**：
- `_get_memory_context()` 返回 `MemoryContext`，后续 `.to_prompt_text()` 赋值给 `Request.context`
- 不直接引用 `recent_messages`，受影响较小

**`agents/base.py`**：
- `Request.context: str` — 接收 `to_prompt_text()` 输出字符串，不受字段重命名影响
- `_manage_message_window()` — 调用 `ContextBuilder.compact_message_window()`，不受影响

**测试文件**：
- `tests/test_context_memory_enhance.py` — 直接构造 `MemoryContext(recent_messages=..., relevant_history=...)` 并断言字段；函数名含 `test_recent_messages_format`
- `tests/test_document_chat_sources.py` — 构造 `MemoryContext` 使用 `recent_messages` 关键字
- `tests/test_ux_trace_1.py` — 间接引用 `recent_messages`
- `tests/test_reasoning_streaming_api.py` — 间接引用 `recent_messages`
- 需逐个检查并更新

---

## Phase A-4：更新 context_builder.py 模块文档注释

> 目标：`context_builder.py` 模块文档注释收窄为"短期记忆窗口压缩器"。
> 需求：R-MA04

### A4.1 改动内容

**文件**：`agents/context_builder.py`，第 1-35 行模块 docstring

将：
```python
ContextBuilder — 简化的上下文组装器（经典三层记忆模型）
...
1. **三层记忆模型**（对应八股文模式）：
   - 工作记忆 = Context Window（LLM 直接可见，推理结束消失）
   - 短期记忆 = Session 消息（session 内持久，session 结束消失）
   - 长期记忆 = 向量库 + KV 存储（跨 session 持久，需检索注入）
```

改为：
```python
ContextBuilder — 短期记忆窗口压缩器

负责当前 session 消息历史的滑动窗口裁剪和 LLM 摘要压缩。
不涉及长期记忆检索（由 MemoryManager 负责）和工作记忆组装（由调用方负责）。

注：DocFlow 的三层记忆架构定义见 memory/conversation_memory.py 和
doc/requirements/MEMORY_ARCHITECTURE_REFINEMENT_REQUIREMENT.md。
```

---

## Phase B-1：新增 DeclarativeMemoryStore

> 目标：新增 `memory/declarative_memory.py`，提供陈述性记忆的确定性 KV 存储。
> 需求：R-MA02

### B1.1 新增文件：`memory/declarative_memory.py`

**核心结构**：

```python
"""
DeclarativeMemoryStore — 陈述性记忆（精确事实 KV 存储）

陈述性记忆 = 可精确描述的事实：用户名、偏好设置、确认过的实体。
存储：Redis Hash，按 user_id + key 精确查找。
检索：确定性 key 查找，零召回误差（不需要 embedding）。

与 ChromaDB 程序性记忆互补：
  - 陈述性 → 本模块（KV 精确匹配）
  - 程序性 → conversation_memory.py（ChromaDB 语义检索）
"""

@dataclass
class DeclarativeFact:
    key: str
    value: str
    user_id: str
    scope: str          # "user" | "conv" | "doc"
    updated_at: str

class DeclarativeMemoryStore:
    """陈述性记忆存储。"""
    
    def __init__(self, redis_url: str = "redis://localhost:6379/1"):
        # 优先 Redis，不可用时用 _InMemoryDict 兜底
        ...
    
    # 偏好类
    async def set_pref(self, user_id: str, field: str, value: str) -> None
    async def get_pref(self, user_id: str, field: str) -> Optional[str]
    async def get_all_prefs(self, user_id: str) -> Dict[str, str]
    
    # 事实类
    async def set_fact(self, user_id: str, field: str, value: str, scope: str = "user") -> None
    async def get_fact(self, user_id: str, field: str) -> Optional[str]
    
    # 注入 context
    async def to_prompt_text(self, user_id: str) -> str
```

**Redis key 格式**：
```
docflow:declarative:pref:{user_id}           → Hash, field → value
docflow:declarative:fact:{user_id}:{scope}   → Hash, field → value
```

### B1.2 内存兜底

当 Redis 不可用时，使用与 `conversation_memory.py` 中 `_InMemoryRedis` 同模式的内存字典兜底，保证本地开发/测试不依赖外部 Redis。

---

## Phase B-2：集成到 MemoryManager.get_context()

> 目标：`MemoryManager` 构造函数新增可选 `declarative_store` 参数，`get_context()` 中自动检索陈述性记忆。
> 需求：R-MA02、R-MA03

### B2.1 `MemoryManager.__init__()` 改动

```python
def __init__(
    self,
    ...,
    declarative_store: Any = None,  # 新增：DeclarativeMemoryStore 实例
):
    ...
    self._declarative = declarative_store
```

### B2.2 `get_context()` 改动

在现有逻辑中插入陈述性记忆检索：

```python
async def get_context(self, user_id, conv_id, query="", ...):
    # ... 现有短期记忆、情景记忆、用户画像检索 ...
    
    # 新增：陈述性记忆检索（确定性 KV，零误差）
    declarative_facts = {}
    if self._declarative:
        try:
            declarative_facts = await self._declarative.get_all_prefs(user_id)
        except Exception as ex:
            logger.debug("陈述性记忆检索跳过: %s", ex)
    
    return MemoryContext(
        short_term_messages=recent,
        declarative_facts=declarative_facts,  # 新增
        episodic_history=history,
        user_profile=profile,
        ...
    )
```

---

## Phase B-3：集成到 api/main.py lifespan

> 目标：在应用启动时初始化 `DeclarativeMemoryStore` 并注入 `MemoryManager`。
> 需求：R-MA02

### B3.1 `api/main.py` 改动

```python
from memory.declarative_memory import DeclarativeMemoryStore

async def lifespan(app: FastAPI):
    ...
    global _declarative_store
    
    _declarative_store = DeclarativeMemoryStore(
        redis_url=os.getenv("REDIS_URL", "redis://redis:6379/1"),
    )
    
    _memory = MemoryManager(
        ...,
        declarative_store=_declarative_store,  # 新增
    )
```

---

## Phase B-4：单元测试

> 目标：新增 `tests/test_declarative_memory.py`，覆盖陈述性记忆的全部 API。

### B4.1 测试用例

| 测试 | 覆盖 |
|------|------|
| `test_set_get_pref` | 写入偏好 → 读取偏好 → 断言一致 |
| `test_get_all_prefs` | 写入多条 → 全量读取 → 断言 dict |
| `test_pref_overwrite` | 覆盖写入 → 读取最新值 |
| `test_set_get_fact` | 写入事实 → 读取事实 |
| `test_fact_scope_isolation` | 同一 field 不同 scope 不冲突 |
| `test_to_prompt_text` | 格式化输出包含所有偏好 |
| `test_in_memory_fallback` | Redis 不可用时降级到内存字典 |
| `test_integration_with_memory_context` | 端到端：写入偏好 → get_context → MemoryContext.declarative_facts 非空 |

---

## Phase D-1：新增 session_message_log 表 + SQLite 同步写入

> 目标：`add_message()` 中写完 Redis 后同步写 SQLite，确保消息永不丢失。
> 需求：R-MA06
> 依赖：D1.1（新文件 `session_log.py`）可独立开发；D1.2/D1.3 依赖 Phase A 重命名。

### D1.1 新增文件：`memory/session_log.py`

负责 SQLite 连接管理和 `session_message_log` 表的 CRUD 操作。复用现有 `DOCFLOW_DB_PATH`（在 `gateway/router.py` 中已验证可用）。

**核心职责**：
- 建表（`CREATE TABLE IF NOT EXISTS session_message_log`）
- `insert_message(user_id, conv_id, role, content, message_index)` — 幂等写入
- `get_messages(user_id, conv_id, limit, offset)` — 按 message_index 升序读取
- `get_message_range(user_id, conv_id, start_index, end_index)` — 按区间读取
- `mark_archived(user_id, conv_id, message_index)` — 标记已归档
- `get_message_count(user_id, conv_id)` — 获取消息数

**设计要点**：
- 使用 `aiosqlite`（异步 SQLite），避免阻塞事件循环
- `aiosqlite` 不可用时降级为线程池 executor 包装同步 `sqlite3`
- `content_hash` 使用 SHA256 前 16 位，用于去重和完整性校验
- `UNIQUE(user_id, conv_id, message_index)` 保证幂等写入

### D1.2 修改文件：`memory/conversation_memory.py`

`MemoryManager.__init__()` 新增 `session_log` 参数和 `_message_index` 计数器：

```python
def __init__(self, ..., session_log: Any = None):
    ...
    self._session_log = session_log
    self._message_index: Dict[str, int] = {}  # key: f"{user_id}:{conv_id}"
```

`add_message()` 中增加 SQLite 同步写入：

```python
async def add_message(self, user_id, conv_id, role, content, metadata=None):
    # 1. Redis 热缓存（现有逻辑）
    self._redis.lpush(key, json.dumps({...}))
    self._redis.expire(key, 86400)

    # 2. SQLite 权威存储（新增）
    if self._session_log:
        idx_key = f"{user_id}:{conv_id}"
        msg_idx = self._message_index.get(idx_key, 0)
        try:
            await self._session_log.insert_message(
                user_id, conv_id, role.value, content, msg_idx
            )
            self._message_index[idx_key] = msg_idx + 1
        except Exception as ex:
            logger.warning("session_log 写入失败（不影响请求）: %s", ex)
    
    # 3. 后续逻辑不变（话题检测、压缩触发等）
    ...
```

### D1.3 修改文件：`api/main.py`

`lifespan()` 中初始化 `SessionLog` 并注入 `MemoryManager`：

```python
from memory.session_log import SessionLog

_session_log = SessionLog(db_path=os.getenv("DOCFLOW_DB_PATH", "./data/docflow/docflow.sqlite3"))
_memory = MemoryManager(..., session_log=_session_log)
```

---

## Phase D-2：get_context() 恢复链路

> 目标：Redis 为空时自动从 SQLite（→ ChromaDB episodic）恢复短期记忆。
> 需求：R-MA07
> 依赖：D1（需要 SQLite 中有数据才能恢复）

### D2.1 修改文件：`memory/conversation_memory.py`

在 `get_context()` 的短期记忆获取逻辑中增加 fallback：

```python
async def get_context(self, user_id, conv_id, query="", ...):
    # 1. 短期记忆：Redis → SQLite → ChromaDB 三级 fallback
    recent = await self._get_short_term_with_fallback(user_id, conv_id)
    ...
```

新增 `_get_short_term_with_fallback()` 方法：

```python
async def _get_short_term_with_fallback(self, user_id, conv_id) -> List[Message]:
    # Level 1: Redis 热缓存
    msgs = await self.get_short_term_messages(user_id, conv_id)
    if msgs:
        return msgs
    
    # Level 2: SQLite 权威存储
    if self._session_log:
        try:
            rows = await self._session_log.get_messages(user_id, conv_id, limit=20)
            if rows:
                msgs = [Message(role=MsgRole(r["role"]), content=r["content"], ...) for r in rows]
                # 回填 Redis
                await self._backfill_redis(user_id, conv_id, msgs)
                return msgs
        except Exception as ex:
            logger.warning("SQLite 恢复短期记忆失败: %s", ex)
    
    # Level 3: ChromaDB episodic（同 conv_id 的历史摘要）
    # 注意：_search_episodic 在 query="" 时直接返回 []。
    # 需要新增 _get_episodic_by_conv_id() 方法绕过语义检索，直接按 conv_id filter 查询。
    try:
        episodic = await self._get_episodic_by_conv_id(user_id, conv_id)
        if episodic:
            logger.info("短期记忆从 ChromaDB episodic 恢复（摘要级别）: user=%s conv=%s", user_id, conv_id)
            # 注：原文需从 SQLite 按 source_message_range 回查（见 D3）
    except Exception:
        pass
    
    return []
```

---

## Phase D-3：_compress() 原文保全

> 目标：压缩前原文已存入 SQLite；ChromaDB episodic 存 range 引用而非截断文本。
> 需求：R-MA08
> 依赖：D1（SQLite 中有全量消息）

### D3.1 修改文件：`memory/conversation_memory.py`

`_compress()` 中修改 `_store_episodic()` 调用：

```python
async def _compress(self, user_id, conv_id):
    ...
    # 压缩前，原文已由 add_message() 写入 SQLite（R-MA06 保证）
    # ChromaDB 只存摘要 + message_range 引用
    await self._store_episodic(
        user_id, conv_id,
        summary=summary,
        message_count=len(to_compress),          # 新：消息数量
        source_message_range=f"0-{len(to_compress)-1}",  # 新：range 引用
        doc_id=related_doc_id or None,
    )
    # 不再传 text[:500] 截断文本
```

`_store_episodic()` 签名更新：

```python
async def _store_episodic(
    self, user_id, conv_id,
    summary: str,
    message_count: int = 0,
    source_message_range: str = "",
    doc_id: Optional[str] = None,
):
    ...
    self._episodic.add(
        ids=[memory_id],
        documents=[summary],
        metadatas=[{
            "user_id": user_id, "conv_id": conv_id,
            "doc_id": doc_id,
            "message_count": message_count,
            "source_message_range": source_message_range,  # 替代 full_text
            "ts": datetime.now().isoformat(),
        }],
    )
```

---

## Phase D-4：归档从 SQLite 读取全量消息

> 目标：`archive_session_to_agent_memory()` 不再受限于 Redis 压缩残留的 5 条。
> 需求：R-MA09
> 依赖：D1（SQLite 中有全量消息）

### D4.1 修改文件：`memory/conversation_memory.py`

```python
async def archive_session_to_agent_memory(self, agent_memory_store, user_id, conv_id, doc_id=None):
    min_messages = int(os.getenv("SESSION_ARCHIVE_MIN_MESSAGES", "5"))  # 保持原有阈值
    
    # 优先从 SQLite 读取全量消息
    messages_text = ""
    if self._session_log:
        try:
            rows = await self._session_log.get_messages(user_id, conv_id, limit=200)
            if rows and len(rows) >= min_messages:
                messages_text = "\n".join(
                    f"{r['role']}: {r['content']}" for r in rows
                )
        except Exception as ex:
            logger.warning("SQLite 读取归档消息失败，降级到 Redis: %s", ex)
    
    # Fallback: Redis（压缩后可能只有 5 条）— 也受 min_messages 约束
    if not messages_text:
        msgs = await self.get_short_term_messages(user_id, conv_id)
        if len(msgs) < min_messages:
            return
        messages_text = "\n".join(f"{m.role.value}: {m.content}" for m in msgs)
    
    # 后续 LLM 提取逻辑不变
    ...
```

---

## 3. 测试策略

### 3.1 Phase A 测试策略

Phase A 是纯重命名，预期零行为变更：

1. **改动前**：记录全量测试基线 `python -m pytest -q --tb=short 2>&1 | tail -5`
2. **改动后**：全量回归，断言 `passed` 数量不减少
3. **专项测试**：`tests/test_context_memory_enhance.py` + `tests/test_agent_memory.py` 全部通过

### 3.2 Phase B 测试策略

1. 新增 `tests/test_declarative_memory.py`，至少 8 条用例
2. 运行全量回归确认无回归
3. 手动验证：写入偏好后发起对话，检查 `route_trace` 中是否包含陈述性记忆注入

### 3.3 Phase D 测试策略

新增 `tests/test_session_log.py`，至少 10 条用例：

| 测试 | 覆盖 |
|------|------|
| `test_insert_and_retrieve` | 写入消息→按 user/conv 查询→断言一致 |
| `test_message_index_ordering` | 多条消息按 message_index 升序返回 |
| `test_unique_constraint` | 相同 (user_id, conv_id, message_index) 幂等写入 |
| `test_get_message_range` | 按区间查询，边界测试 |
| `test_recovery_redis_empty` | 清空 Redis→get_context→断言从 SQLite 恢复 |
| `test_recovery_backfill_redis` | 恢复后 Redis 中有回填数据 |
| `test_compress_preserves_originals` | 触发压缩→SQLite 中原文完整→ChromaDB 有 range 引用 |
| `test_archive_reads_from_sqlite` | 压缩后归档→使用的消息数 > 5 |
| `test_sqlite_unavailable_graceful` | SQLite 不可用时 fallback 到 Redis（不崩溃） |
| `test_content_hash_integrity` | content_hash 匹配 |

全量回归：`python -m pytest -q` → passed 数量不减少。

---

## 4. 风险点

| 风险 | 等级 | 缓解措施 |
|------|------|---------|
| Redis key 格式变更导致已有数据丢失 | 低 | A1 阶段暂不改 key 格式，只改变量名 |
| `MemoryContext` 字段重命名导致调用方编译失败 | 中 | A2+A3 同一 commit 原子提交 |
| 测试中字符串断言依赖旧字段名 | 中 | 改名前先全局搜索，建立替换清单 |
| `DeclarativeMemoryStore` 引入新的 Redis 连接 | 低 | 复用现有 `REDIS_URL`，仅换 db number |
| `DeclarativeMemoryStore` 与现有 `_InMemoryRedis` 重复代码 | 低 | 可复用 `conversation_memory.py` 中的 `_InMemoryDict` 模式，或提取公共兜底类 |
| SQLite 写入增加 `/chat` 响应延迟 | 中 | 使用 `aiosqlite` 异步写入；写入失败不阻塞请求（告警 + 降级） |
| `session_message_log` 表无限增长 | 低 | 后续增加 TTL 清理（如 30 天前的消息），Phase D 暂不实现 |
| `aiosqlite` 依赖未安装 | 低 | 降级为 `loop.run_in_executor` 包装同步 `sqlite3`；两者均不可用时跳过 SQLite 写入 |

---

## 5. 文档同步

代码改动完成后需同步更新：

| 文档 | 改动 |
|------|------|
| `doc/modules/memory.md` | 更新分层架构图、字段名、存储分层；增加 SQLite session_message_log 说明 |
| `doc/ARCHITECTURE.md` | MEM 模块描述更新，增加 SQLite 持久化层 |
| `doc/PROJECT_CHANGELOG.md` | 新增 2026-06-26 条目（术语修正 + 短期记忆持久化） |
| `doc/IMPLEMENTATION_TRACKER.md` | 新增本需求条目（R-MA01~R-MA10） |
| `doc/README.md` | 新增文档索引 |
