# DocFlow 文件系统记忆层与记忆生命周期增强 - 需求规格

日期：2026-06-12

> 文档定位：基于 `learn-claude-code/s09_memory` 的文件记忆设计，定义 DocFlow 需要补齐的长期记忆文件层、索引注入、语义类型、即时提取、降级检索和全局整理能力。
> 实现方案见 `../plans/FILE_MEMORY_PLAN.md`。

---

## 0. 当前校准结论

本需求必须以当前代码事实为边界，避免把已经完成的上下文记忆工作重复列为缺口。

当前已具备：

- `memory/agent_memory.py` 已有 ChromaDB-backed `AgentMemoryStore`，支持 `add_agent_output()`、`add_record()`、`search()`、`search_handler()`、TTL 过期过滤、`cleanup_expired()` 和 canonical key 去重。
- `memory/conversation_memory.py` 已有 `MemoryContext.agent_memories`、`MemoryManager(agent_memory_store=...)`、`get_context()` 自动检索 Agent Memory、`to_prompt_text()` 去重拼接、`archive_session_to_agent_memory()`。
- `api/main.py` 的 lifespan 已创建 `_agent_memory` 并传入 `_memory`，也注册了 `agent_memory_search` 工具；主要聊天路径已调用 `_record_agent_memories()` 和会话归档。
- `agents/base.py` 已包含真实 ReAct 主循环，`agents/react_executor.py` 主要是旧版 planner/executor 工具执行入口，不是当前对话主循环。

仍需补齐：

- 没有纯文件系统的长期记忆存储；`AgentMemoryStore` 仍依赖 `chromadb` 包和 ChromaDB/PersistentClient。
- 没有 s09 风格的 `MEMORY.md` 记忆索引常驻注入；当前只注入检索命中的 Agent Memory 内容。
- 记忆类型仍偏向 `agent_output` / `session_archive` / `risk_archive`，缺少明确的 `user` / `feedback` / `project` / `reference` 语义类型和提取入口。
- 当前会话归档提取的是结论/风险，不等同于“每轮结束后提取用户偏好、反馈、项目事实、参考线索”。
- ChromaDB 查询失败时缺少面向长期记忆的文件级 fallback。
- `AgentMemoryStore` 还没有 `read_index()`、`delete()`、`consolidate()` 这些文件记忆需要的 public surface；这些方法应作为本需求新增能力接入，而不是假定已存在。
- 现有 canonical key 去重和 TTL 不等同于 s09 的全局合并整理，需要单独的安全 consolidation 机制。

索引命名统一为：`MEMORY.md`。旧文档中的 `INDEX.md` 均视为命名错误。

---

## 1. 目标与非目标

### 1.1 目标

在不推翻现有 Redis 工作记忆、ChromaDB 情景记忆、用户画像和 Agent Memory 的前提下，新增一层可读、可 diff、可在无 ChromaDB 时运行的文件系统长期记忆。

核心目标：

- 文件系统 backend 可作为 `AgentMemoryStore` 的 opt-in backend 或自动 fallback。
- `MEMORY.md` 索引每轮常驻注入，让 LLM 知道有哪些长期记忆可用。
- 支持 s09 语义类型：`user`、`feedback`、`project`、`reference`，并兼容 DocFlow 现有类型。
- 在每轮成功响应后异步提取新偏好、反馈、项目事实和参考线索。
- ChromaDB 长期记忆检索失败时回退到文件关键词检索。
- 文件数达到阈值时可安全合并、去重、归档旧记忆。
- 默认运行时目录使用 `./data/memory`，继承现有 `.gitignore` 的 `data/` 规则，避免把用户记忆、文档线索和潜在敏感信息误提交。

### 1.2 非目标

- 不替换 Redis 工作记忆；本需求只处理长期记忆/Agent Memory 相关能力。
- 不强制迁移已有 ChromaDB 数据到文件系统。
- 不引入新的外部依赖；文件 backend 只使用 Python 标准库。
- 不在文件 backend v1 中实现向量化嵌入。
- 不覆盖 Agent Memory 的完整监控评测；该事项仍属于独立 RAG/评测工作。

---

## 2. 背景差距

| 维度 | s09_memory 设计 | DocFlow 当前状态 | 目标状态 |
|---|---|---|---|
| 存储层 | `.memory/*.md` + `MEMORY.md`，零外部依赖 | `AgentMemoryStore` 依赖 ChromaDB 包；服务不可用时回落到 PersistentClient，但仍非纯文件 | 新增 `data/memory/*.md` + `MEMORY.md` 文件 backend |
| 索引注入 | `MEMORY.md` 每轮常驻 SYSTEM prompt | 只注入 `search()` 命中的内容，不注入完整记忆目录 | 每轮注入 capped `MEMORY.md` 索引，同时保留内容检索 |
| 类型覆盖 | `user` / `feedback` / `project` / `reference` | 主要为 `agent_output` / `session_archive`，代码还会写 `risk_archive` | 兼容现有类型，并新增 s09 语义类型 |
| 写入时机 | 每轮结束后提取长期记忆 | 当前有 Agent 输出写入和会话归档，但不是每轮偏好/反馈提取 | 成功响应后异步 post-turn extraction |
| 降级检索 | LLM side-query 失败后关键词 fallback | ChromaDB 查询异常时当前自动注入会跳过 | `AgentMemoryStore.search()` 支持 `fallback_store` |
| 全局整理 | Dream/consolidate 合并重复和过期线索 | 已有 canonical key 与 TTL，但没有 LLM 全局整理 | 文件 backend 先落地安全 consolidation，ChromaDB 后续补齐 |

---

## 3. 需求列表

### R-FM01：文件系统长期记忆 backend

**优先级**：P1

**描述**：新增 `memory/file_memory.py`，实现 `FileMemoryStore`。它提供与 `AgentMemoryStore` 兼容的长期记忆接口，可在无 ChromaDB 服务、无 `chromadb` 包或本地测试时工作。

**存储格式**：

```text
data/memory/
  MEMORY.md
  feedback-dont-mock-db-<id>.md
  project-docflow-routing-<id>.md
```

单条记忆文件：

```markdown
---
memory_id: filemem_xxx
name: feedback-dont-mock-db
description: 不要 mock 数据库，优先使用真实依赖或 TestContainers
type: feedback
verified_level: unverified_model_output
timestamp: 2026-06-11T10:00:00
user_id: user-1
conv_id: conv-1
doc_id: ""
agent_type: general
source_type: post_turn_extract
confidence: 0.8
expires_at: ""
---

用户明确要求：测试中不要 mock 数据库，优先使用真实依赖或 TestContainers。
```

**接口要求**：

- `add_record(...) -> Optional[str]`：关键字参数与 `AgentMemoryStore.add_record()` 对齐，保留 `trace_id`、`user_id`、`conv_id`、`agent_type`、`memory_type`、`source_type`、`content`、`doc_id`、`confidence`、`verified`、`structured`、`evidence`、`tool_trace_ids`、`created_at`、`memory_id`。
- `search(*, query, top_k=5, user_id=None, conv_id=None, doc_id=None, agent_type=None, memory_type=None) -> List[Dict[str, Any]]`：保持关键字参数风格，不能改成位置参数。
- `read_index() -> str`：读取 `MEMORY.md`，最多 200 行且最多 25KB。
- `delete(*, memory_id=None, filename=None) -> int`：删除指定记忆并重建索引。
- `cleanup_expired() -> int`：删除过期文件记忆。
- `consolidate(...) -> int`：安全合并整理，详见 R-FM06。

`AgentMemoryStore` 也需要新增 `read_index()`、`delete()`、`consolidate()` 三个 public 方法，用于统一委托 ChromaDB backend 或 file backend。现有 `add_record()` 和 `search()` 必须保持 keyword-only 调用风格，不能为了 file backend 改成位置参数或破坏已有测试注入方式。

**文件格式约束**：

- 不引入 PyYAML；frontmatter 只允许一行标量字段，复杂字段用 JSON 字符串编码。
- frontmatter 写入必须使用 `json.dumps(..., ensure_ascii=False)` 或等价转义，读取时只解析本系统写入的标量字段。
- 文件 frontmatter 字段名使用 s09 风格的 `type`；对外返回 dict 和 `AgentMemoryStore.search()` 参数仍使用 DocFlow 现有 `memory_type`。两者必须有明确映射，避免调用方混用。
- `structured`、`evidence`、`tool_trace_ids` 可以写入 frontmatter 的 `*_json` 字段，也可以放入正文附录，但单字段序列化后默认不超过 4096 字符，正文默认不超过 2200 字符，避免把完整工具输出写入长期记忆。

**验收标准**：

- [ ] `backend="file"` 时 `AgentMemoryStore` 不 import `chromadb`。
- [ ] 文件 backend 写入后生成 `.md` 记忆文件和 `MEMORY.md`。
- [ ] 写入、删除、整理均使用文件锁或等价互斥机制，避免并发损坏索引。
- [ ] 文件写入采用临时文件加原子替换；失败时不能留下半截记忆文件。
- [ ] metadata 中至少包含 `memory_id`、`name`、`description`、`type`、`verified_level`、`timestamp`。
- [ ] 默认 `MEMORY_FILE_DIR=./data/memory`，运行时记忆目录不会被 Git 默认跟踪。
- [ ] 单元测试不需要 ChromaDB 服务即可覆盖 add/search/delete/read_index/cleanup。

---

### R-FM02：`MEMORY.md` 索引常驻注入

**优先级**：P1

**描述**：在 `MemoryContext.to_prompt_text()` 输出中注入长期记忆索引，让 LLM 每轮都能看到“有哪些记忆可用”。索引只包含类型、名称、文件链接和简短描述，不直接塞入所有记忆正文。

**索引格式**：

```markdown
- [feedback] [feedback-dont-mock-db](feedback-dont-mock-db-abc123.md) - 不要 mock 数据库
- [reference] [reference-feishu-webhook-limit](reference-feishu-webhook-limit-def456.md) - 飞书 webhook 限流排查入口
```

**集成要求**：

- `AgentMemoryStore.read_index()` 在 ChromaDB backend 下从 collection metadata 构造 capped 索引；在 file backend 下委托 `FileMemoryStore.read_index()`。
- ChromaDB backend 构造索引必须有扫描上限，默认最多读取 200 条记录，不能无界 `collection.get()` 全量拉取。
- `MemoryContext` 新增 `memory_index: str = ""` 字段。
- `MemoryManager.get_context()` 使用通用 `self._agent_memory_store.read_index()`，不要绑定到私有 `_file_memory_store`。
- `to_prompt_text()` 在现有“相关分析结论”前追加 `[可用长期记忆索引]` 段；无索引时不输出空段。
- 索引注入不替代现有 `agent_memories` 检索命中内容，二者并存：索引常驻，正文按需。
- `collection=...` 注入测试或旧 ChromaDB collection 不支持 `get(limit=...)` 时，`read_index()` 必须安全返回空字符串并记录日志，不能影响 `get_context()`。

**验收标准**：

- [ ] `MemoryContext.to_prompt_text()` 包含 `[可用长期记忆索引]` 段，且位于检索命中内容之前。
- [ ] `MEMORY.md` 超过 200 行或 25KB 时被截断并显示总数提示。
- [ ] ChromaDB backend 和 file backend 均可返回索引文本。
- [ ] 无记忆时不注入空索引段。
- [ ] 索引生成不会因为单条坏 metadata 中断；坏记录跳过并记录 warning。

---

### R-FM03：扩展长期记忆语义类型

**优先级**：P1

**描述**：在兼容现有 `agent_output`、`session_archive`、`risk_archive` 的基础上，新增 s09 语义类型：`user`、`feedback`、`project`、`reference`。

**类型定义**：

| 类型 | 用途 | 示例 |
|---|---|---|
| `user` | 用户长期偏好或身份偏好 | “以后都用 tab 缩进” |
| `feedback` | 用户对 Agent 工作方式的纠正或约束 | “不要 mock 数据库” |
| `project` | 项目事实、架构事实、当前约定 | “真实编排入口在 `agents/orchestrator.py`” |
| `reference` | 排查入口、文档指针、外部线索 | “飞书 webhook 限流见 `doc/rate-limit.md`” |
| `agent_output` | Agent 输出的结构化结论 | “审校发现三个风险点” |
| `session_archive` | 会话级归档结论 | “本轮讨论确定了上线顺序” |
| `risk_archive` | 会话归档中提取出的风险 | “合同第 3 条责任主体不清” |

**约束**：

- 不引入会破坏历史数据的强校验；未知类型允许写入，但记录 warning。
- `AgentMemorySummarizer` 可增加类型推断 helper，但不能改变现有 `add_agent_output()` 的行为语义。
- post-turn extraction 输出类型必须限制在 `user`、`feedback`、`project`、`reference`。
- 新增语义类型写入 ChromaDB backend 时，去重 key 需要纳入 `memory_type`，避免相同正文在 `user` / `feedback` / `project` 等不同类型之间互相覆盖；旧数据无需迁移。

**验收标准**：

- [ ] `AgentMemoryStore.add_record()` 和 `FileMemoryStore.add_record()` 均能写入新增四种语义类型。
- [ ] `MEMORY.md` 索引行显示类型标记。
- [ ] `search(memory_type="feedback")` 能过滤类型。
- [ ] 现有 `agent_output` / `session_archive` / `risk_archive` 行为不变。

---

### R-FM04：每轮成功响应后的长期记忆提取

**优先级**：P2

**描述**：在一次用户请求成功完成后，异步从最近对话中提取新的用户偏好、反馈、项目事实和参考线索，写入长期记忆。该提取不替代现有 `_record_agent_memories()` 和 `archive_session_to_agent_memory()`。

**DocFlow 特殊说明**：

s09 teaching code 用 `response.stop_reason != "tool_use"` 表示一次 turn 结束。DocFlow 当前真实 ReAct 主循环在 `agents/base.py`，终止条件是“返回 final answer 且无 tool_calls”或达到最大步数，并不稳定暴露 Anthropic 风格 `stop_reason`。因此本需求不要求直接使用 `stop_reason`，而应在 API 层成功生成 `OrchestratorResult`、写入用户/助手消息后触发异步提取。

**集成要求**：

- 新增 `memory/memory_extractor.py`，提供 `extract_memories_from_turn(...)`。
- 新增 API 层 helper，例如 `_schedule_post_turn_memory_extraction(...)`，由 `/chat`、SSE `_stream_chat`、`_document_chat_impl` 等成功落库路径调用。当前 `/documents/chat/stream` 复用 `_stream_chat`，只把 `doc_id` 拼入文本；除非先改造该流式入口传递结构化 `doc_id`，否则 post-turn extraction 不应伪造 `doc_id` metadata。
- 新增 `MemoryManager` 公共读取 helper（例如 `get_recent_messages()`），供提取器读取最近工作记忆；不要从 API 层调用 `_get_working_memory()` 私有方法。
- 默认关闭：`POST_TURN_EXTRACT_ENABLED=0`。开启后异步执行，不阻塞响应。
- 提取 prompt 使用最近 6-10 条消息和已有 `MEMORY.md` 索引，返回 JSON array：`[{name, type, description, body}]`。
- 调度 helper 如果需要读取最近消息，应通过内部 async task 完成；不能在普通 `def` helper 中直接 `await`。读取失败时至少使用当前 user/assistant 两条消息作为 fallback。
- 解析失败、LLM 失败、无新增信息时静默跳过并记录 debug/warning。
- 提取器必须先做敏感信息过滤：不要写入 API key、token、cookie、Authorization header、私钥、数据库密码、身份证/手机号等高敏字段；疑似密钥统一写成 `[REDACTED]`。

**验收标准**：

- [ ] `POST_TURN_EXTRACT_ENABLED=1` 时，用户明确说“记住/以后/不要/必须/参考”等内容后会写入语义记忆。
- [ ] 下一轮 `MemoryContext.to_prompt_text()` 能看到新记忆索引。
- [ ] `POST_TURN_EXTRACT_ENABLED=0` 时保持旧行为。
- [ ] 提取失败不影响聊天响应、不抛到 API 层。
- [ ] 明确包含密钥/令牌/密码的输入不会被原样写入 `.md` 记忆文件。

---

### R-FM05：长期记忆检索降级

**优先级**：P2

**描述**：当 ChromaDB-backed `AgentMemoryStore.search()` 查询失败时，回退到文件 backend 的关键词检索。该需求聚焦长期记忆/Agent Memory，不要求替换 `_search_episodic()` 的 ChromaDB 情景记忆逻辑。

**接口边界**：当前 `AgentMemoryStore.search()` 是同步接口，并被 MCP tool handler 间接调用。文件 backend 的 `search()` 必须保持同步、确定性和无 LLM 依赖；如需 s09 风格 LLM side-query，应在独立异步选择/提取 helper 中实现，不能把现有 `search()` 改成 async。

**接口要求**：

```python
def search(
    self,
    *,
    query: str,
    top_k: int = 5,
    user_id: Optional[str] = None,
    conv_id: Optional[str] = None,
    doc_id: Optional[str] = None,
    agent_type: Optional[str] = None,
    memory_type: Optional[str] = None,
    fallback_store: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    ...
```

**关键词匹配要求**：

- 英文按 token，中文按短语包含和 2-3 字滑窗组合评分。
- 只匹配 `name + description + type`，正文可作为低权重补充，避免大文件误命中。
- 必须先应用 `user_id`、`conv_id`、`doc_id`、`agent_type`、`memory_type` 过滤。
- 无关键词或无命中时返回空列表，不随机返回。
- fallback 只在 ChromaDB 查询抛异常时触发；ChromaDB 正常返回空结果时不能再随机扫文件补结果。`MEMORY_BACKEND=chromadb` 默认不隐式创建 file fallback，除非调用方显式传入 `fallback_store`；`MEMORY_BACKEND=auto` 可使用内部 file store。

**验收标准**：

- [ ] ChromaDB 查询异常时 `search()` 不抛异常，返回 file fallback 结果或空列表。
- [ ] fallback 触发日志为 warning，普通无命中不记 warning。
- [ ] `search_handler()` 仍兼容 MCP 工具参数。

---

### R-FM06：全局记忆安全整理去重

**优先级**：P2

**描述**：当文件记忆数量达到阈值时，触发 LLM 驱动的整理：合并重复记忆、删除过时或被新事实推翻的记忆、保留用户偏好和反馈优先。

**安全要求**：

- 必须先获取 consolidation lock；拿不到锁则跳过。锁实现必须兼容 Windows 和 Linux（例如 `msvcrt` / `fcntl` 分支，或基于原子创建 lockfile 的跨平台实现）。
- 不能先删除旧文件再调用 LLM。
- LLM 输出必须完整解析并校验后，才允许改写文件。
- 改写采用临时目录 staging；staging 必须和目标目录在同一文件系统。成功后将旧文件移动到 `data/memory/.archive/<timestamp>/`，再原子替换新文件。
- 整理失败必须保持原记忆文件和 `MEMORY.md` 可用。
- `consolidate()` 对文件层保持同步、可测试；若使用 DocFlow 的 async LLM client，应由 API/后台 runner 提供外层 async 包装或同步生成回调，文件存储类内部不直接管理事件循环。
- `add_record()` 是同步接口，不能在写锁内调用 LLM，也不能假定当前线程一定有 running event loop。自动整理只能在写入完成后安全调度；没有可用事件循环或生成回调时记录 debug 并跳过，等待手动触发。

**配置**：

| 环境变量 | 默认值 | 说明 |
|---|---:|---|
| `MEMORY_CONSOLIDATE_THRESHOLD` | `30` | 文件数达到该值才尝试整理 |
| `MEMORY_CONSOLIDATE_TARGET` | `30` | 整理后目标最大条数 |
| `MEMORY_CONSOLIDATE_ENABLED` | `0` | 默认关闭自动整理 |

**验收标准**：

- [ ] 文件数达到阈值且开启自动整理时才触发。
- [ ] 整理后 `MEMORY.md` 可读且链接指向真实文件。
- [ ] 重复记忆被合并，`feedback` / `user` 类型优先保留。
- [ ] LLM 失败、JSON 失败、写入失败时旧文件无损。
- [ ] Windows 和 Linux 上均有锁/原子替换相关单元测试或集成验证。

---

## 4. 优先级与依赖

| 需求 ID | 名称 | 优先级 | 依赖 |
|---|---|---:|---|
| R-FM01 | 文件系统长期记忆 backend | P1 | 无 |
| R-FM02 | `MEMORY.md` 索引常驻注入 | P1 | R-FM01 |
| R-FM03 | 扩展长期记忆语义类型 | P1 | R-FM01 |
| R-FM04 | 每轮成功响应后的长期记忆提取 | P2 | R-FM01, R-FM03 |
| R-FM05 | 长期记忆检索降级 | P2 | R-FM01 |
| R-FM06 | 全局记忆安全整理去重 | P2 | R-FM01, R-FM03 |

---

## 5. 测试要求

### 离线单元测试

- `tests/test_file_memory.py`
  - 写入/读取/删除文件记忆
  - `MEMORY.md` 重建、截断和链接有效性
  - 类型过滤、用户过滤、关键词检索
  - 过期清理
  - consolidation 失败不破坏旧文件
- `tests/test_agent_memory.py`
  - `backend="file"` 不触发 `chromadb` import
  - `backend="auto"` 在 ChromaDB 不可用时降级到 file
  - `search(fallback_store=...)` 保持关键字参数接口
- `tests/test_context_memory_enhance.py`
  - `memory_index` 注入顺序
  - 空索引不输出
  - 与现有 `agent_memories` 去重逻辑兼容
- `tests/test_memory_extractor.py`
  - post-turn extraction 只写允许类型
  - 密钥、token、cookie、密码样式文本会被 redaction
  - LLM JSON 解析失败返回 0 且不写文件

### 集成验证

- 设置 `MEMORY_BACKEND=file`、`POST_TURN_EXTRACT_ENABLED=1`，完成一次聊天后检查 `data/memory/*.md` 和 `data/memory/MEMORY.md`。
- 设置错误 ChromaDB 地址与 `MEMORY_BACKEND=auto`，确认服务仍能启动并使用 file backend。
- 设置 `MEMORY_CONSOLIDATE_ENABLED=1` 并构造重复记忆，确认整理失败时旧文件仍在。

---

## 6. 配置项

| 环境变量 | 默认值 | 对应需求 | 说明 |
|---|---|---|---|
| `MEMORY_BACKEND` | `chromadb` | R-FM01 | `chromadb` / `file` / `auto` |
| `MEMORY_FILE_DIR` | `./data/memory` | R-FM01 | 文件 backend 根目录；默认位于已忽略的 `data/` 下 |
| `MEMORY_INDEX_MAX_LINES` | `200` | R-FM02 | 索引最大行数 |
| `MEMORY_INDEX_MAX_BYTES` | `25600` | R-FM02 | 索引最大字节数 |
| `MEMORY_INDEX_SCAN_LIMIT` | `200` | R-FM02 | ChromaDB backend 生成索引时最多扫描记录数 |
| `POST_TURN_EXTRACT_ENABLED` | `0` | R-FM04 | 是否启用每轮语义记忆提取 |
| `POST_TURN_EXTRACT_MAX_MESSAGES` | `10` | R-FM04 | 提取时读取的最近消息数 |
| `MEMORY_CONSOLIDATE_ENABLED` | `0` | R-FM06 | 是否启用自动整理 |
| `MEMORY_CONSOLIDATE_THRESHOLD` | `30` | R-FM06 | 自动整理触发阈值 |
| `MEMORY_CONSOLIDATE_TARGET` | `30` | R-FM06 | 整理后目标最大数量 |

---

## 7. 上线门禁

上线前必须满足以下门禁，不能只以“单元测试通过”作为完成标准。

### 7.1 默认行为门禁

- [ ] 所有新能力默认不改变生产行为：`MEMORY_BACKEND=chromadb`、`POST_TURN_EXTRACT_ENABLED=0`、`MEMORY_CONSOLIDATE_ENABLED=0`。
- [ ] 不配置任何新增环境变量时，现有 `/chat`、`/chat/stream`、`/documents/chat`、`agent_memory_search` 行为保持不变。
- [ ] `MEMORY_BACKEND=file` 和 `MEMORY_BACKEND=auto` 只能在显式配置后生效。

### 7.2 数据安全门禁

- [ ] 默认目录 `./data/memory` 不被 Git 跟踪。
- [ ] redaction 测试覆盖密钥、token、cookie、Authorization header、私钥、数据库密码和常见个人敏感信息。
- [ ] `MEMORY.md` 只包含索引摘要，不包含完整正文和敏感值。
- [ ] extraction prompt 不发送超出最近消息窗口的完整历史，不发送完整工具大输出。

### 7.3 可观测性门禁

至少需要结构化日志字段，便于生产排查：

| 事件 | 必要字段 |
|---|---|
| backend 初始化 | `memory_backend`, `file_dir`, `fallback_reason` |
| 文件记忆写入 | `memory_id`, `memory_type`, `user_id`, `conv_id`, `redacted` |
| 索引注入 | `index_lines`, `index_bytes`, `truncated` |
| 检索 fallback | `query_preview`, `fallback_reason`, `result_count` |
| post-turn extraction | `enabled`, `extracted_count`, `skipped_reason` |
| consolidation | `before_count`, `after_count`, `archive_dir`, `failed_reason` |

### 7.4 发布与回滚门禁

- [ ] staging 环境先用 `MEMORY_BACKEND=file` 跑通一轮聊天、索引注入、fallback 搜索和 redaction 验证。
- [ ] production 首次发布保持 `MEMORY_BACKEND=chromadb`，只上线代码，不启用 file backend。
- [ ] canary 用户或内部环境再开启 `MEMORY_BACKEND=auto`。
- [ ] 如果出现异常，可通过环境变量回滚：`MEMORY_BACKEND=chromadb`、`POST_TURN_EXTRACT_ENABLED=0`、`MEMORY_CONSOLIDATE_ENABLED=0`，无需数据迁移。
- [ ] consolidation 自动整理上线前必须至少保留 7 天 `.archive/`，不得自动删除归档。
