# DocFlow 文件系统记忆层与记忆生命周期增强 - 执行计划

日期：2026-06-12

> 对应需求：`../requirements/FILE_MEMORY_REQUIREMENT.md`。
> 本计划只处理文件系统长期记忆、索引注入、语义类型、post-turn extraction、fallback 检索和安全 consolidation。
> 已在 `CONTEXT_MEMORY_PLAN.md` 落地的 Agent Memory 自动注入、TTL、canonical key 去重、会话归档不重复实施，只在需要接入文件 backend 时做兼容改造。

---

## 0. 修订后的关键决策

- 索引文件统一命名为 `MEMORY.md`，不再使用 `INDEX.md`。
- `AgentMemoryStore.search()` 必须保持当前关键字参数接口；新增参数也只能作为 keyword-only 参数加入。
- 文件 backend 由 `AgentMemoryStore(backend="file" | "auto")` 统一暴露，调用方不直接依赖私有 `_file_memory_store`。
- `read_index()`、`delete()`、`consolidate()` 是 `AgentMemoryStore` 需要新增的 public 方法；不要在计划或实现里假定当前类已经具备这些方法。
- 文件 frontmatter 使用 `type` 字段，对外 API 和检索参数继续使用 `memory_type`；实现时必须做显式映射。
- 当前真实 ReAct 主循环在 `agents/base.py`；`agents/react_executor.py` 是旧版 planner/executor 工具路径，不作为 post-turn extraction 的主集成点。
- post-turn extraction 放在 API 成功响应后的共享 helper 中触发，而不是依赖 Anthropic 风格 `stop_reason`。
- consolidation 不能先删旧文件；必须 lock、staging、校验、归档旧文件、再替换。
- 默认文件记忆目录为 `./data/memory`。当前 `.gitignore` 已忽略 `data/`，这能避免将用户长期记忆、文档线索或敏感内容误提交。
- 文件 backend 的同步 `search()` 不调用 LLM；LLM side-query 只能放在异步选择/提取 helper 中，避免破坏 MCP tool 调用链。

---

## 1. 总览

```text
Phase A (P1 - 基础可用)
  A0  增加离线测试骨架和当前行为保护
  A1  FileMemoryStore 文件 backend
  A2  AgentMemoryStore backend 切换与 read_index()
  A3  MEMORY.md 索引注入 MemoryContext
  A4  语义记忆类型兼容与分类 helper
  A5  生产安全：敏感信息 redaction 与 runtime 目录保护

Phase B (P2 - 增强能力)
  B1  post-turn semantic memory extraction
  B2  ChromaDB search -> file fallback
  B3  安全 consolidation
```

依赖：

```mermaid
flowchart TB
    A0["A0: tests"] --> A1["A1: FileMemoryStore"]
    A1 --> A2["A2: backend switch"]
    A2 --> A3["A3: MEMORY.md injection"]
    A1 --> A4["A4: semantic types"]
    A4 --> A5["A5: production safety"]
    A4 --> B1["B1: post-turn extraction"]
    A5 --> B1
    A2 --> B2["B2: search fallback"]
    A1 --> B3["B3: consolidation"]
    A5 --> B3
```

---

## 2. 需求映射

| 需求 | 计划落点 | 验收证据 |
|---|---|---|
| R-FM01 文件系统长期记忆 backend | A0, A1, A2, A5 | `tests/test_file_memory.py`、`tests/test_agent_memory.py`、`MEMORY_BACKEND=file` 手动验证 |
| R-FM02 `MEMORY.md` 索引常驻注入 | A0, A2, A3 | `tests/test_context_memory_enhance.py`、`MemoryContext.to_prompt_text()` 输出检查 |
| R-FM03 扩展长期记忆语义类型 | A4, A5 | `tests/test_file_memory.py` 类型过滤、`tests/test_memory_extractor.py` 类型限制 |
| R-FM04 每轮成功响应后的长期记忆提取 | A5, B1 | `tests/test_memory_extractor.py`、`POST_TURN_EXTRACT_ENABLED=1` 手动验证 |
| R-FM05 长期记忆检索降级 | A2, B2 | `tests/test_agent_memory.py` fallback 场景、Chroma 异常注入验证 |
| R-FM06 全局记忆安全整理去重 | A1, A5, B3 | consolidation 失败不损坏旧文件测试、staging/归档验证 |

---

## Phase A0：测试骨架和行为保护

目标：先把接口边界固定下来，防止实现时破坏现有 Agent Memory 行为。

### A0.1 新增 `tests/test_file_memory.py`

覆盖：

- `FileMemoryStore.add_record()` 写入 `.md` 文件和 `MEMORY.md`
- `read_index()` 行数/字节截断
- `search()` 的 query、`user_id`、`conv_id`、`doc_id`、`agent_type`、`memory_type` 过滤
- `delete()` 删除后重建索引
- `cleanup_expired()` 删除过期文件
- consolidation 失败时旧文件不丢失

### A0.2 扩展 `tests/test_agent_memory.py`

覆盖：

- `AgentMemoryStore(collection=...)` 旧测试继续通过
- `AgentMemoryStore(backend="file")` 不 import `chromadb`
- `AgentMemoryStore(backend="auto")` 在 Chroma 初始化失败时降级为 file
- `search(fallback_store=...)` 不破坏现有关键字参数调用
- `read_index()` 在 ChromaDB backend 下遵守 `MEMORY_INDEX_SCAN_LIMIT`
- `read_index()` 在 fake collection 或旧 ChromaDB 不支持 `get(limit=...)` 时安全返回空字符串
- `delete()`、`consolidate()` 在 ChromaDB backend 暂无完整实现时也不能破坏旧 `add/search/search_handler` 路径

### A0.3 扩展 `tests/test_context_memory_enhance.py`

覆盖：

- `MemoryContext(memory_index=...)` 输出 `[可用长期记忆索引]`
- 空 `memory_index` 不产生空段
- `memory_index` 在 `agent_memories` 之前

### A0.4 新增 `tests/test_memory_extractor.py`

覆盖：

- post-turn extraction 只写 `user` / `feedback` / `project` / `reference`
- API key、token、cookie、Authorization header、私钥、数据库密码等样式文本被 redaction
- LLM 返回非 JSON 或非法类型时返回 0，且不写文件
- `_schedule_post_turn_memory_extraction()` 不在同步函数体里直接 `await`；读取最近消息失败时使用当前 user/assistant 消息 fallback

---

## Phase A1：新增 `FileMemoryStore`

目标：实现纯文件系统长期记忆 backend。

新增文件：`memory/file_memory.py`

### A1.1 常量和目录

```python
DEFAULT_MEMORY_DIR = "./data/memory"
MEMORY_INDEX_FILENAME = "MEMORY.md"
MAX_INDEX_LINES = int(os.getenv("MEMORY_INDEX_MAX_LINES", "200"))
MAX_INDEX_BYTES = int(os.getenv("MEMORY_INDEX_MAX_BYTES", "25600"))
```

目录结构：

```text
data/memory/
  MEMORY.md
  .archive/
  .locks/
  feedback-dont-mock-db-7f3a1c.md
```

### A1.2 类接口

`FileMemoryStore` 必须提供以下 public 方法：

```python
class FileMemoryStore:
    COLLECTION_NAME = "agent_memory"

    def __init__(self, storage_dir: str = DEFAULT_MEMORY_DIR):
        ...

    def add_record(self, *, trace_id="", user_id="", conv_id="", agent_type="",
                   memory_type="agent_output", source_type="", content="",
                   doc_id=None, confidence=1.0, created_at=None, memory_id=None,
                   structured=None, evidence=None, tool_trace_ids=None,
                   verified=False) -> Optional[str]:
        ...

    def search(self, *, query: str, top_k: int = 5, user_id=None, conv_id=None,
               doc_id=None, agent_type=None, memory_type=None) -> list[dict]:
        ...

    def read_index(self) -> str:
        ...

    def delete(self, *, memory_id: str | None = None,
               filename: str | None = None) -> int:
        ...

    def cleanup_expired(self) -> int:
        ...

    def consolidate(self, *, threshold: int = 30, target: int = 30,
                    llm_generate=None) -> int:
        ...
```

`llm_generate` 是同步 callable，输入 prompt、返回 JSON 字符串。若使用 DocFlow 现有 async LLM client，应由 API/后台 runner 在外层包装；`FileMemoryStore` 不在同步方法内部创建或管理事件循环。

### A1.3 写入规则

- `content.strip()` 少于 8 字符时返回 `None`，与当前 `AgentMemoryStore` 一致。
- 文件名使用 `type + slug + short uuid/hash`，不能只用秒级时间戳。
- metadata 值写入时用 `json.dumps(..., ensure_ascii=False)` 或等价转义，避免冒号、换行破坏 frontmatter。
- 不引入 PyYAML；frontmatter 只解析本系统写入的一行标量字段，复杂字段写为 `*_json` 字符串。
- frontmatter 字段写 `type`，内部 dict 和 search 结果写 `memory_type`；读取时统一转换。
- `structured_json`、`evidence_json`、`tool_trace_ids_json` 单字段默认截断到 4096 字符；正文沿用 `AgentMemoryStore.MAX_CONTENT_CHARS=2200` 的默认上限。
- `memory_id` 存入 frontmatter，并作为 search/delete 的主标识。
- 写入流程：
  1. 获取写锁。
  2. 写临时文件。
  3. 原子替换为目标 `.md`。
  4. 调用 `_rebuild_index_locked()`。
  5. 释放锁。

### A1.4 索引规则

`MEMORY.md` 一行一条：

```markdown
- [feedback] [feedback-dont-mock-db](feedback-dont-mock-db-7f3a1c.md) - 不要 mock 数据库
```

要求：

- 排除 `MEMORY.md`、`.archive/`、`.locks/`。
- 排序优先级：`feedback/user` 优先，其次 `project/reference`，再其次 `agent_output/session_archive/risk_archive`；同类按更新时间倒序。
- `read_index()` 同时执行行数和字节上限；截断时追加提示行。

### A1.5 检索规则

`search()` 必须：

- 先过滤 metadata：`user_id`、`conv_id`、`doc_id`、`agent_type`、`memory_type`。
- 再做关键词评分。
- 英文按长度大于 3 的 token；中文使用原 query 短语包含和 2-3 字滑窗。
- `name`、`description`、`type` 权重高，`body` 权重低。
- 无 query 或无命中返回 `[]`，不随机返回。
- 该同步方法不调用 LLM；需要 LLM side-query 时另建 async helper。

---

## Phase A2：`AgentMemoryStore` backend 切换

目标：让现有调用点继续使用 `AgentMemoryStore`，但可通过配置切换到 file backend 或自动 fallback。

修改文件：`memory/agent_memory.py`

### A2.1 构造函数

新增参数：

```python
def __init__(
    self,
    chroma_host: str = "localhost",
    chroma_port: int = 8000,
    chroma_path: str = "./data/chroma",
    collection: Any = None,
    backend: str | None = None,
    file_dir: str | None = None,
):
    ...
```

规则：

- `collection is not None` 时保留现有测试/注入行为，backend 固定为 `chromadb_collection`。
- `backend` 默认读取 `MEMORY_BACKEND`，缺省为 `chromadb`。
- `backend="file"` 时只初始化 `FileMemoryStore`，不能 import `chromadb`。
- `backend="auto"` 时先尝试 ChromaDB；任何 import/heartbeat/client 初始化失败都 warning 后降级为 file。
- `backend="chromadb"` 保持当前行为；失败时仍可回落 PersistentClient，但不自动 file fallback，除非显式 auto。
- 初始化成功后记录 `self._backend`，file backend 内部持有 `self._file_store`，但外部调用方不能直接读取该私有字段。
- `AgentMemoryStore.add_record()` 和 `search()` 的现有 keyword-only 签名继续作为对外合同；file backend 可有默认参数，但不能迫使调用方改调用方式。

### A2.2 委托方法

以下方法需要识别 file backend 并委托；其中 `read_index()`、`delete()`、`consolidate()` 是本需求新增到 `AgentMemoryStore` 的 public surface：

- `add_record()`
- `search()`
- `search_handler()`
- `read_index()`
- `delete()`
- `cleanup_expired()`
- `consolidate()`

`add_agent_output()` 不需要复制逻辑；它继续调用 `self.add_record()`。

### A2.3 `read_index()` 的 ChromaDB 实现

在 ChromaDB backend 下：

- 使用 `collection.get(limit=int(os.getenv("MEMORY_INDEX_SCAN_LIMIT", "200")))` 读取 metadata/document preview；如果当前 ChromaDB 版本不支持 `limit`，捕获 `TypeError` 后返回空索引并 warning，不能无界全量拉取。
- 过滤过期记录。
- 构造与 file backend 一致的索引行，但链接可使用伪链接或 memory id；如果结果缺少 `ids`，使用 metadata 中的 `memory_id`，仍缺失则跳过该条：

```markdown
- [agent_output] [canon_xxx](chroma:canon_xxx) - User question: ...
```

若 collection 不支持 `get()` 或失败，返回空字符串并 debug 记录。
单条坏 metadata 不得中断索引生成，应跳过该条并 warning。

### A2.4 配置接入

修改 `api/main.py` 中 `_agent_memory = AgentMemoryStore(...)`：

```python
_agent_memory = AgentMemoryStore(
    chroma_host=os.getenv("CHROMA_HOST", "chromadb"),
    chroma_port=int(os.getenv("CHROMA_PORT", "8000")),
    chroma_path=os.getenv("CHROMA_PERSIST_DIRECTORY", "/app/data/chroma"),
    backend=os.getenv("MEMORY_BACKEND", "chromadb"),
    file_dir=os.getenv("MEMORY_FILE_DIR", "./data/memory"),
)
```

---

## Phase A3：`MEMORY.md` 注入 `MemoryContext`

目标：让每轮 prompt 看到长期记忆目录。

修改文件：`memory/conversation_memory.py`

### A3.1 `MemoryContext` 新增字段

```python
@dataclass
class MemoryContext:
    recent_messages: List[Message]
    relevant_history: List[str]
    user_profile: Dict[str, Any]
    summary: str
    agent_memories: List[str] = field(default_factory=list)
    memory_index: str = ""
```

### A3.2 `to_prompt_text()` 注入顺序

现有方法已经有 `_add_section()` 去重框架。`memory_index` 是多行块，不要直接作为单条 item 传给 `_add_section()`；新增块级 helper，并在“相关分析结论”之前加入：

```python
def _add_block_section(label: str, text: str) -> None:
    clean = self._clean(text).strip()
    if not clean:
        return
    parts.append(f"[{label}]")
    parts.append(clean)

if self.memory_index:
    _add_block_section("可用长期记忆索引", self.memory_index)
```

注意：

- 新顺序为：memory_index、agent memory、summary、history、profile、recent messages；除新增索引段外，不改变现有各段相对顺序。

### A3.3 `MemoryManager.get_context()` 填充索引

在已有 Agent Memory 自动检索附近新增：

```python
memory_index = ""
if self._agent_memory_store and hasattr(self._agent_memory_store, "read_index"):
    try:
        memory_index = self._agent_memory_store.read_index()
    except Exception as ex:
        logger.debug("长期记忆索引读取跳过: %s", ex)
```

返回 `MemoryContext(..., memory_index=memory_index)`。

---

## Phase A4：语义记忆类型

目标：支持 s09 语义类型，同时不破坏现有类型。

修改文件：`memory/agent_memory.py`、`memory/file_memory.py`

### A4.1 类型常量

```python
KNOWN_MEMORY_TYPES = {
    "agent_output",
    "session_archive",
    "risk_archive",
    "user",
    "feedback",
    "project",
    "reference",
}
```

不要对未知类型抛异常；只记录 warning，并继续写入。
新增语义类型写入 ChromaDB backend 时，canonical key 应纳入 `memory_type`，避免同一正文在 `user` / `feedback` / `project` 等类型之间互相覆盖；旧数据不迁移。

### A4.2 类型推断 helper

给 `AgentMemorySummarizer` 增加非侵入 helper：

```python
def infer_memory_type(self, text: str) -> str:
    ...
```

关键词方向：

- `user`：偏好、习惯、以后都、我喜欢、prefer
- `feedback`：不要、必须、禁止、别再、always、never、must
- `project`：当前项目、架构、入口、约定、事实
- `reference`：参考、见、查看、路径、链接、排查、doc/

现有 `summarize()` 不需要改返回类型，避免影响 `add_agent_output()`。

---

## Phase A5：生产安全与运行时目录保护

目标：文件记忆可上线运行，不把敏感信息或运行时数据误提交。

修改文件：`memory/memory_extractor.py`、`memory/file_memory.py`、`.env.example`，必要时修改 `.gitignore`。

### A5.1 敏感信息 redaction

新增 helper：

```python
def redact_sensitive_text(text: str) -> str:
    ...
```

至少覆盖：

- `Authorization: Bearer ...`
- `api_key=...` / `API_KEY=...` / `token=...` / `password=...`
- 常见 `sk-`、`sk-proj-`、JWT、私钥块、cookie
- 中国手机号、身份证号等高敏个人信息样式

要求：

- post-turn extraction prompt 前先 redaction。
- 写入 `FileMemoryStore.add_record()` 前再次 redaction，防止非提取路径绕过。
- redaction 后保留可用语义，例如“用户提供了一个 API key，已隐藏”，但不保留原值。

### A5.2 运行时目录保护

- `MEMORY_FILE_DIR` 默认 `./data/memory`。
- `.env.example` 新增所有 memory env。
- 当前 `.gitignore` 已忽略 `data/`；如果未来默认目录改出 `data/`，必须同步 `.gitignore` 或在文档中要求人工确认。
- 启动时如果 `MEMORY_FILE_DIR` 不在被忽略目录下，记录 warning：该目录可能包含用户长期记忆，不应默认提交。

---

## Phase B1：post-turn semantic memory extraction

目标：成功响应后异步提取用户偏好、反馈、项目事实、参考线索。

新增文件：`memory/memory_extractor.py`

### B1.1 提取函数

```python
async def extract_memories_from_turn(
    *,
    messages: list[dict],
    store: Any,
    llm_client: Any,
    model: str,
    user_id: str = "",
    conv_id: str = "",
    doc_id: str | None = None,
) -> int:
    ...
```

要求：

- 使用传入 `messages` 的最近 `POST_TURN_EXTRACT_MAX_MESSAGES` 条；最近消息由 API 调度 helper 从 `MemoryManager.get_recent_messages()` 获取。
- 已有记忆使用 `store.read_index()`，避免重复。
- 输入对话和 LLM 输出写入前都经过 `redact_sensitive_text()`。
- LLM 只允许输出 `user`、`feedback`、`project`、`reference` 四类。
- 只在 `description` 和 `body` 均非空时写入。
- 写入调用 `store.add_record(memory_type=..., source_type="post_turn_extract", ...)`。
- 任何异常都返回 0。

### B1.2 API 触发 helper

修改文件：`api/main.py`、`memory/conversation_memory.py`

先给 `MemoryManager` 新增公共 helper，避免 API 层调用私有 `_get_working_memory()`：

```python
async def get_recent_messages(self, user_id: str, conv_id: str, limit: int = 10) -> list[dict]:
    messages = await self._get_working_memory(user_id, conv_id)
    return [
        {"role": m.role.value, "content": m.content, "metadata": m.metadata}
        for m in messages[-limit:]
    ]
```

新增 helper。外层 helper 保持同步，只负责开后台任务；实际读取最近消息和调用提取器放入内部 async runner：

```python
def _schedule_post_turn_memory_extraction(*, user_id, conv_id, doc_id, message, response):
    if os.getenv("POST_TURN_EXTRACT_ENABLED", "0").lower() in ("0", "false", "no"):
        return
    if _agent_memory is None or _memory is None:
        return

    async def _run():
        try:
            messages = await _memory.get_recent_messages(
                user_id, conv_id,
                limit=int(os.getenv("POST_TURN_EXTRACT_MAX_MESSAGES", "10")),
            )
        except Exception:
            messages = [
                {"role": "user", "content": message, "metadata": {"doc_id": doc_id or ""}},
                {"role": "assistant", "content": response, "metadata": {"doc_id": doc_id or ""}},
            ]
        await extract_memories_from_turn(
            messages=messages,
            store=_agent_memory,
            llm_client=_memory._client,
            model=_memory._model,
            user_id=user_id,
            conv_id=conv_id,
            doc_id=doc_id,
        )

    try:
        asyncio.create_task(_run())
    except RuntimeError:
        logger.debug("post-turn memory extraction skipped: no running event loop")
```

触发位置：

- `/chat`：在 `await _memory.add_message(... ASSISTANT ...)` 后。
- `_stream_chat`：在完整响应落库后、`done` 前。
- `_document_chat_impl`：在完整响应落库后。

注意：

- 不要把该 hook 放到 `agents/react_executor.py`；它没有完整对话写入上下文，也不是当前主要主循环。
- 当前 `/documents/chat/stream` 复用 `_stream_chat`，只把 `doc_id` 拼到文本里；如果后续需要 document stream 也写入结构化 `doc_id` 记忆，先改 `_stream_chat` 签名和落库 metadata，再给调度 helper 传 `doc_id`。

---

## Phase B2：ChromaDB 检索失败回退 file backend

目标：`AgentMemoryStore.search()` 失败时可降级。

修改文件：`memory/agent_memory.py`

### B2.1 方法签名

保持 keyword-only，并追加 `fallback_store`：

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

### B2.2 调用点

确认 `MemoryManager.get_context()` 继续走通用 store 接口：

```python
results = self._agent_memory_store.search(
    query=query,
    top_k=int(os.getenv("AGENT_MEMORY_INJECT_TOP_K", "3")),
    user_id=user_id,
    conv_id=conv_id,
)
```

`AgentMemoryStore.search()` 自己负责根据 `self._backend` 或内部 fallback store 降级。`MemoryManager` 不读取 `_file_store` 等私有字段。fallback 只在 ChromaDB 查询异常时触发；ChromaDB 正常返回空结果时直接返回 `[]`，避免文件关键词检索把无关记忆补进上下文。

### B2.3 日志

- ChromaDB 异常并实际回退：warning。
- fallback 无命中：debug 或不记录。
- fallback 也失败：warning 后返回 `[]`。

---

## Phase B3：安全 consolidation

目标：文件记忆积累到阈值后安全整理，避免重复和过期线索污染索引。

修改文件：`memory/file_memory.py`，可选修改 `memory/agent_memory.py` 委托。

### B3.1 触发策略

- 手动：后续可加 API `POST /api/memory/consolidate`。
- 自动：仅当 `MEMORY_CONSOLIDATE_ENABLED=1` 且文件数达到 `MEMORY_CONSOLIDATE_THRESHOLD`。
- `add_record()` 中只在写入完成、释放写锁后调度后台任务，不在写锁内做 LLM 调用。
- `FileMemoryStore.consolidate()` 保持同步、可测试，只接受同步 `llm_generate(prompt) -> str` 回调；async LLM client 由 API/后台 runner 在外层包装。
- `add_record()` 是同步接口，不能假定存在 running event loop；自动调度应捕获 `RuntimeError`，无事件循环或无生成回调时跳过并 debug 记录。
- 自动任务要有单进程内节流标记，避免连续写入触发多个 consolidation task。

### B3.2 安全流程

```text
1. 获取 consolidate lock
2. 扫描当前记忆文件，生成 snapshot
3. 调用 `llm_generate`，要求输出 JSON array
4. 校验 JSON：name/type/description/body 必填，数量 <= target
5. 在同一文件系统下写入 staging 目录并生成 staging/MEMORY.md
6. 校验 staging 中 MEMORY.md 链接都存在
7. 将旧文件移动到 .archive/<timestamp>/
8. 将 staging 文件移动到 data/memory/
9. 释放 lock
```

失败处理：

- 1-6 任一步失败：不触碰旧文件。
- 7-8 失败：尽量回滚；至少保留 `.archive/<timestamp>/` 以便恢复。
- 所有异常都 warning，不影响普通读写。
- Windows 用 `os.replace()` 做同卷原子替换；锁实现用 `msvcrt` / `fcntl` 分支或原子创建 lockfile。

### B3.3 LLM prompt 规则

必须包含：

- 合并重复内容。
- 删除明显过时或被新事实推翻的记忆。
- 保留用户偏好和 feedback 优先。
- 保留项目事实和排查入口。
- 输出 JSON array，不输出说明文字。

---

## 3. 文件变更清单

| 文件 | 操作 | Phase | 说明 |
|---|---|---|---|
| `memory/file_memory.py` | 新增 | A1, B3 | 文件 backend、索引、搜索、删除、清理、整理 |
| `memory/memory_extractor.py` | 新增 | B1 | post-turn 语义记忆提取 |
| `memory/agent_memory.py` | 修改 | A2, A4, B2 | backend 切换、read_index、fallback search、类型 helper |
| `memory/conversation_memory.py` | 修改 | A3, B1 | `memory_index` 字段、索引注入、`get_recent_messages()` |
| `api/main.py` | 修改 | A2, B1 | 配置 backend，调度 post-turn extraction |
| `tests/test_file_memory.py` | 新增 | A0 | 离线文件 backend 测试 |
| `tests/test_agent_memory.py` | 修改 | A0, A2, B2 | backend/fallback 测试 |
| `tests/test_context_memory_enhance.py` | 修改 | A0, A3 | 索引注入测试 |
| `tests/test_memory_extractor.py` | 新增 | A0, A5, B1 | 类型限制、redaction、解析失败测试 |
| `.env.example` | 修改 | A2, A5, B1, B3 | 新增环境变量说明 |

说明：当前仓库没有 `memory/__init__.py`，不把它列为必改文件。

---

## 4. 实施顺序

1. A0：先加失败测试和接口保护。
2. A1：实现 `FileMemoryStore`，跑通 `tests/test_file_memory.py`。
3. A2：接入 `AgentMemoryStore(backend=...)`，保持旧测试通过。
4. A3：注入 `MEMORY.md` 索引到 `MemoryContext`。
5. A4：补类型 helper 和兼容常量。
6. A5：补 redaction、目录保护和 `.env.example`。
7. B2：加入 search fallback，验证 Chroma 异常时不影响上下文构建。
8. B1：加入 post-turn extraction，默认关闭，手动 env 验证。
9. B3：加入 consolidation，默认关闭，先只手动测试。

---

## 5. 验收命令

离线优先：

```powershell
python -m pytest tests/test_file_memory.py tests/test_agent_memory.py tests/test_context_memory_enhance.py tests/test_memory_extractor.py
```

可选完整相关测试：

```powershell
python -m pytest tests/test_agent_memory.py tests/test_context_memory_enhance.py tests/test_react_executor.py tests/test_react_planner.py
```

手动验证：

```powershell
$env:MEMORY_BACKEND = "file"
$env:MEMORY_FILE_DIR = "./data/memory"
$env:POST_TURN_EXTRACT_ENABLED = "1"
python -m uvicorn api.main:app --reload
```

检查：

- `data/memory/MEMORY.md` 存在。
- 用户明确表达偏好后，`data/memory/*.md` 新增对应 `user` 或 `feedback` 记忆。
- 输入中包含 `Authorization: Bearer ...` 或 `api_key=...` 时，记忆文件只出现 `[REDACTED]`。
- 下一轮上下文中出现 `[可用长期记忆索引]`。

---

## 6. 风险与处理

| 风险 | 处理 |
|---|---|
| 文件并发写入破坏索引 | 所有写/delete/consolidate 使用锁；索引用锁内重建 |
| ChromaDB backend 行为被破坏 | `collection=...` 注入测试必须保持；`backend` 缺省仍为 `chromadb` |
| post-turn extraction 增加延迟 | 默认关闭；开启后 `asyncio.create_task` 后台执行 |
| 记忆文件泄露密钥或个人信息 | 提取前和写入前双重 redaction；默认写入已忽略的 `data/` |
| LLM 输出 JSON 不稳定 | 只接受完整 JSON array；解析失败跳过 |
| consolidation 误删重要记忆 | 默认关闭；staging 校验后再替换；旧文件归档不直接删除 |
| `MEMORY.md` 太长 | 行数和字节双上限，正文仍按需检索 |

---

## 7. 完成定义

- `MEMORY_BACKEND=file` 时应用可在无 ChromaDB 服务的情况下完成 Agent Memory 写入、检索和索引注入。
- `MEMORY_BACKEND=chromadb` 旧路径行为不变。
- `MEMORY_BACKEND=auto` 在 ChromaDB 初始化失败时自动降级 file backend。
- `MemoryContext.to_prompt_text()` 同时包含 capped 记忆索引和检索命中的记忆内容。
- 新增语义类型可写入、可搜索、可显示在索引中。
- 运行时记忆默认写入 `data/memory`，不会被 Git 默认跟踪；敏感信息不会原样落盘。
- post-turn extraction 与 consolidation 均默认关闭，开启后失败不影响主流程。

---

## 8. 发布与回滚

### 8.1 上线前检查

1. 跑离线测试：

```powershell
python -m pytest tests/test_file_memory.py tests/test_agent_memory.py tests/test_context_memory_enhance.py tests/test_memory_extractor.py
```

2. 跑最小 API 冒烟：

```powershell
$env:MEMORY_BACKEND = "chromadb"
$env:POST_TURN_EXTRACT_ENABLED = "0"
$env:MEMORY_CONSOLIDATE_ENABLED = "0"
python -m pytest tests/test_document_chat_sources.py tests/test_react_planner.py tests/test_react_executor.py
```

3. staging 手动验证 file backend：

```powershell
$env:MEMORY_BACKEND = "file"
$env:MEMORY_FILE_DIR = "./data/memory"
$env:POST_TURN_EXTRACT_ENABLED = "1"
$env:MEMORY_CONSOLIDATE_ENABLED = "0"
python -m uvicorn api.main:app --reload
```

验证项：

- 聊天成功返回。
- `data/memory/MEMORY.md` 生成。
- 明确偏好写入 `user` 或 `feedback` 类型。
- 下一轮 prompt 包含 `[可用长期记忆索引]`。
- 输入 `Authorization: Bearer test-secret` 后，落盘文件只出现 `[REDACTED]`。

### 8.2 生产启用顺序

1. 首次部署只合入代码，保持：

```text
MEMORY_BACKEND=chromadb
POST_TURN_EXTRACT_ENABLED=0
MEMORY_CONSOLIDATE_ENABLED=0
```

2. 内部或 canary 环境启用：

```text
MEMORY_BACKEND=auto
POST_TURN_EXTRACT_ENABLED=0
MEMORY_CONSOLIDATE_ENABLED=0
```

3. file fallback 稳定后，再小流量启用：

```text
POST_TURN_EXTRACT_ENABLED=1
```

4. consolidation 最后启用，且先只允许手动触发；确认 `.archive/` 恢复路径可用后，再考虑自动启用：

```text
MEMORY_CONSOLIDATE_ENABLED=1
```

### 8.3 观测点

上线后一小时内至少检查以下日志事件：

- `memory_backend` 初始化是否符合预期。
- `read_index` 是否被截断，截断后是否仍能正常回答。
- `agent_memory_search` 的 fallback 次数是否异常升高。
- `post_turn_extraction` 是否出现大量 `json_parse_failed` 或 `redacted=true`。
- `consolidation` 是否未在未授权情况下触发。

### 8.4 回滚

无需回滚代码即可先关闭能力：

```text
MEMORY_BACKEND=chromadb
POST_TURN_EXTRACT_ENABLED=0
MEMORY_CONSOLIDATE_ENABLED=0
```

如果已写入 file memory：

- 不删除 `data/memory/`，先停止读取即可。
- consolidation 产生的问题优先从 `data/memory/.archive/<timestamp>/` 恢复。
- 只有在确认无业务依赖后，才清理 `data/memory/`。
