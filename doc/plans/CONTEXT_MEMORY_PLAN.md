# DocFlow 上下文与记忆管理增强 — 执行计划

日期：2026-06-11（2026-06-11 确认：Phase A 全部完成 A1-A5 均已落地）

> 对照 `../requirements/CONTEXT_MEMORY_REQUIREMENT.md` 和第8章（记忆管理）对照分析结论，
> 本文档给出从当前代码到全部需求完成的**分步实施方案**。
> 2026-06-23 同步：A1/B1 基础能力和 Memory Scope Policy 已落地；跨会话同文档召回、user-scope 低预算注入、读取权限加固和 scope 灰度开关以 `MEMORY_SCOPE_POLICY_PLAN.md` 为准。
> 每一节对应一个可独立提交的变更单元。

---

## 总览

```
Phase A (P0 — ✅ 全部完成, 5 个任务)
  A1  Agent Memory 自动注入上下文
  A2  ReAct 循环上下文窗口智能摘要
  A3  ReAct 循环草稿本 (scratchpad)
  A4  SSE 端点统一使用 ReAct 循环
  A5  上下文去重与优先级排序
       ── 约 6 个文件, ~245 行

Phase B (P1 — 补齐增强, 3 个任务)
  B1  Agent Memory 生命周期 (去重 + TTL)
  B2  R-TP04 补充: Supervisor 动态重规划
  B3  ReAct 草稿本 → ToolTrace 透出
       ── 约 4 个文件, ~240 行

Phase C (P2 — 锦上添花, 1 个任务)
  C1  会话自动归档到 Agent Memory
       ── 约 2 个文件, ~35 行
```

依赖关系：

```mermaid
flowchart TB
    subgraph Phase A
        A1["A1: Agent Memory 自动注入"]
        A2["A2: 窗口智能摘要"]
        A3["A3: scratchpad 草稿本"]
        A4["A4: SSE 路径统一"]
        A5["A5: 上下文去重优先级"]
    end
    subgraph Phase B
        B1["B1: 生命周期(去重+TTL)"]
        B2["B2: Supervisor 动态重规划"]
        B3["B3: scratchpad → Trace 透出"]
    end
    subgraph Phase C
        C1["C1: 自动归档"]
    end

    A5 --> A1
    A1 --> B1
    B1 --> C1
    A3 --> B3
    A4 -->|"SSE 路径统一后<br/>才能加进度事件"| B3
```

> ⚠️ **A5 必须在 A1 之前完成**（同方法 `to_prompt_text()` 物理冲突）。
> A3 和 B3 是强关联（先有 scratchpad，再透出到 Trace），建议同一个人顺序完成。
> A1 是 B1、C1 的前提（先让 Memory 流动起来，再做治理）。

---

## Phase A-1：Agent Memory 自动注入上下文

> 目标：`MemoryManager.get_context()` 自动检索 Agent Memory 并注入上下文。
> 需求：R-CM01
> 完成标准：Agent 首次对话就能看到"上次分析这个文档发现了 3 个风险点"，无需主动调用 `agent_memory_search` 工具。

### ⚠️ 风险点

- `MemoryManager` 当前构造函数不依赖 `AgentMemoryStore`，需要新增可选参数
- ChromaDB query 增加一次检索调用，需确认 < 100ms

### 1.1 `MemoryContext` 加字段

**文件：** `memory/conversation_memory.py`，约第 50 行

**现状：**
```python
@dataclass
class MemoryContext:
    recent_messages:  List[Message]
    relevant_history: List[str]
    user_profile:     Dict[str, Any]
    summary:          str
```

**改为：**
```python
@dataclass
class MemoryContext:
    recent_messages:  List[Message]
    relevant_history: List[str]
    user_profile:     Dict[str, Any]
    summary:          str
    agent_memories:   List[str] = field(default_factory=list)
```

### 1.2 `to_prompt_text()` 追加 Agent Memory 段

**文件：** `memory/conversation_memory.py`，`MemoryContext.to_prompt_text()` 方法

**⚠️ 注意：** A5 会将此方法重构为 `_add_section()` 去重框架。A1 实施时应在 A5 的框架中新增 `agent_memories` 段，而非修改原始代码。

**改为：** 在 A5 的重构后框架中，于 `summary` 段之前插入（分析结论优先级最高）：

```python
_add_section("相关分析结论", self.agent_memories, max_items=3)
```

### 1.3 `MemoryManager` 注入 `AgentMemoryStore`

**文件：** `memory/conversation_memory.py`，`MemoryManager.__init__()`

**改为：** 新增可选参数 `agent_memory_store: Any = None`，存为 `self._agent_memory_store`。

### 1.4 `get_context()` 中自动检索

**文件：** `memory/conversation_memory.py`，`MemoryManager.get_context()`

**改为：** 在现有 `# 2. 情景记忆` 检索之后，增加：

```python
# 2.5. Agent Memory 自动检索（如果配置了 store）
agent_mems = []
if self._agent_memory_store and query:
    try:
        results = self._agent_memory_store.search(
            query=query,
            top_k=int(os.getenv("AGENT_MEMORY_INJECT_TOP_K", "3")),
            user_id=user_id,
            conv_id=conv_id,
        )
        agent_mems = [
            f"[{r.get('agent_type', '')}] {r.get('content', '')[:200]}"
            for r in results if r.get('content')
        ]
    except Exception as ex:
        logger.debug(f"Agent memory 自动检索跳过: {ex}")
```

### 1.5 `api/main.py` lifespan 中传入 `AgentMemoryStore`

**文件：** `api/main.py`，约第 195 行 `MemoryManager(...)` 调用

**改为：** 增加 `agent_memory_store=_agent_memory` 参数。

---

## Phase A-2：ReAct 循环上下文窗口智能摘要

> 目标：`_manage_message_window()` 截断时对被省略的工具结果做 LLM 摘要，不再简单丢弃。
> 需求：R-CM03
> 完成标准：多步 ReAct 循环中，早期检索到的关键信息不会因窗口截断而丢失。

### ⚠️ 风险点

- 摘要 LLM 调用增加一次 API 请求（~200ms），在截断触发时发生
- 摘要本身也消耗 token，但远小于保留原始消息
- `self._client` 可能为 None（极端情况），需降级处理

### 2.1 方法签名变更

**文件：** `agents/base.py`，`BaseAgent._manage_message_window()`

**现状（静态方法）：**
```python
@staticmethod
def _manage_message_window(
    messages: List[Dict], max_messages: int = 6,
) -> None:
```

**改为（实例方法，通过 `self._client` 获取 LLM 客户端）：**

去掉 `@staticmethod`，变为 `async def`。若 `self._client` 为 None 或环境变量 `WINDOW_SUMMARIZE_ENABLED=0`，降级为旧行为（纯文本占位）。

### 2.2 截断时生成摘要

**文件：** `agents/base.py`，`_manage_message_window()` 方法体

**改为：** 在 `omitted = messages[keep_head:-keep_tail]` 截取后，增加摘要逻辑：

```python
# 对被省略的工具调用结果做摘要
tool_text = "\n".join(
    m.get("content", "") for m in omitted
    if m.get("role") == "tool"
)
if tool_text and len(tool_text) > 100:
    try:
        resp = await self._client.messages.create(
            model=self._model,
            max_tokens=200,
            temperature=0.0,
            messages=[{
                "role": "user",
                "content": (
                    "用 1-2 句话总结以下工具检索结果的关键发现，"
                    f"只保留与用户问题直接相关的信息：\n{tool_text[:2000]}"
                ),
            }],
        )
        summary_text = resp.content[0].text.strip()
        summary = f"[中间步骤摘要] {summary_text}"
    except Exception:
        summary = f"[已省略中间 {omitted_count} 条工具调用结果]"
else:
    summary = f"[已省略中间 {omitted_count} 条对话]"
```

### 2.3 ReAct 循环中调用更新

**文件：** `agents/base.py`，`_handle_react()` 方法

**改为：** 将 `self._manage_message_window(messages, max_messages=6)` 从静态调用改为 `await self._manage_message_window(messages, max_messages=6)`。

> **范围说明：** 此增强仅影响 Function Calling 路径（`_handle_react()`）。降级路径 `_handle_react_with_planner()` 不使用 `_manage_message_window`（其消息列表仅 3 条，不需要窗口管理）。

---

## Phase A-3：ReAct 循环草稿本 (Scratchpad)

> 目标：Agent 在多步推理中能读写结构化工作区，记录进度和发现。
> 需求：R-CM02
> 完成标准：工具执行后可向 scratchpad 写入"已检查第3章，发现2个格式问题"，后续推理步骤可感知。

### ⚠️ 风险点

- scratchpad 追加到 system prompt 会增加 token 消耗，需限长
- **🔴 阻断**：`ToolContext` 类在 `mcp/tool_manager.py` 中**尚不存在**，需从零创建。计划中的 §3.3 实际是新类的完整实现而非简单属性追加
- **🔴 阻断**：`_handle_react()` 第 480 行调用 `self._tool_manager.call(tc["name"], tc["arguments"])` **不传 `context` 参数**。这意味着 Function Calling 路径的工具无法收到 `Request` 引用，无法写入 scratchpad。必须在调用处增加 `context` 传参
- **并发安全**：不建议使用 `set_current_request(req)` 全局状态方案，应在 `call()` 签名中新增 `request: Optional[Request] = None` 参数

### 3.1 `Request` 加 `scratchpad` 字段

**文件：** `agents/base.py`，`Request` dataclass

**改为：**
```python
@dataclass
class Request:
    # ... 现有字段 ...
    scratchpad: Dict[str, Any] = field(default_factory=dict)
```

### 3.2 ReAct 循环中注入 scratchpad

**文件：** `agents/base.py`，`_handle_react()` 方法

**改为：** 在调用 `_call_llm_with_tools()` 前，动态构建 system prompt：

```python
effective_system_prompt = self.system_prompt
if req.scratchpad:
    sp_json = json.dumps(req.scratchpad, ensure_ascii=False)
    if len(sp_json) > int(os.getenv("SCRATCHPAD_MAX_CHARS", "2000")):
        sp_json = sp_json[:int(os.getenv("SCRATCHPAD_MAX_CHARS", "2000"))] + "..."
    effective_system_prompt = (
        f"{self.system_prompt}\n\n"
        f"[当前任务进度]\n{sp_json}"
    )

response = await self._call_llm_with_tools(
    system_prompt=effective_system_prompt,
    messages=messages,
    tools=tools,
)
```

### 3.3 新建 `ToolContext` 类并暴露 scratchpad 写入

**文件：** `mcp/tool_manager.py`

**⚠️ 前置说明：** `ToolContext` 类当前不存在，需要从零创建。

**新增类：**

```python
@dataclass
class ToolContext:
    """工具执行上下文，在 MCPToolManager.call() 中构建并传递给工具 handler。"""
    request_id: str = ""
    user_id: str = ""
    conv_id: str = ""
    doc_id: Optional[str] = None
    request: Optional[Any] = None  # Request 对象引用，用于 scratchpad 等

    @property
    def scratchpad(self) -> dict:
        """当前请求的草稿本，工具可写入以记录进度。"""
        return self._request.scratchpad if self._request else {}
```

**关键实现细节：**

1. `MCPToolManager.call()` 签名新增 `request: Optional[Request] = None` 参数，在内部构建 `ToolContext` 并合并到传给 handler 的 `context` dict 中
2. `BaseAgent._handle_react()` 中调用 `self._tool_manager.call()` 时**必须传入 `request=req`**（当前不传，需修复）
3. `ReActToolExecutor._execute_one()` 同样需传入 request 引用

> **范围说明：** scratchpad 注入仅影响 Function Calling 路径（`_handle_react()`）。降级路径 `_handle_react_with_planner()` 不使用 scratchpad（其 Request 对象不经过 ReAct 循环）。

---

## Phase A-4：SSE 端点统一使用 ReAct 循环

> 目标：`/chat/stream` 和 `/documents/chat/stream` 行为与 `/chat` 一致，都走 ReAct 循环。
> 需求：R-CM05
> 完成标准：两个 SSE 端点不再调用 `_run_react_tools()`，Agent 内部自行驱动 ReAct。

### ⚠️ 风险点

- SSE 端点有 `progress` 事件（executing / reviewing 阶段），需要适配新路径
- `_stream_chat` 当前代码较长（~120 行），`documents_chat_stream` 复用同一函数
- 两个 SSE 端点（`/chat/stream` + `/documents/chat/stream`）都需要统一
- **🔴 缺口**：`_stream_chat` 缺少 `_record_agent_memories()` 和 `update_profile()` 调用（对比 `/chat` 端点 L512/L522），需补齐
- **UX bug**：`_stream_chat` 中 "reviewing" progress 事件在 Agent 实际执行之前就发送了，需修正顺序

### 4.1 保留条件分支，确保 ReAct 路径行为正确

**文件：** `api/main.py`，`_stream_chat()` 函数

**现状（已有条件分支，约第 605 行）：**
```python
if _react_loop_enabled:
    react_result = None
    knowledge_used = False
    full_context = mem_ctx.to_prompt_text()
else:
    react_result = await _run_react_tools(...)
    ...
```

**改为：** 保留条件分支（向后兼容旧路径），但需确保 ReAct 启用时：
1. `knowledge_used` 从 `result.react_traces` 正确获取
2. 两个路径的 `full_context` 构建逻辑清晰
3. 不再依赖 `react_result` 做任何后续判断（如 `evidence_items()`）

### 4.2 调整 context 构建

**文件：** `api/main.py`，`_stream_chat()` 函数

**改后逻辑：**
```python
# ReAct 循环启用时，Agent 内部自行检索
full_context = mem_ctx.to_prompt_text()
```

### 4.3 调整 `knowledge_used` 来源

**文件：** `api/main.py`，`_stream_chat()` 函数

**改为：** 从 `result.react_traces` 判断（ReAct 循环启用时）。与 `/chat` 端点保持一致。

```python
knowledge_used = (
    any(getattr(t, 'tool_name', '') in {"knowledge_search", "doc_search"}
        and getattr(t, 'success', False)
        for t in (result.react_traces or []))
    if result.react_traces
    else False
)
```

### 4.4 补齐 `_stream_chat` 的 memory 写入

**文件：** `api/main.py`，`_stream_chat()` 函数

**问题：** 当前 `_stream_chat` 在 `result` 返回后只做了 `add_message`，缺少以下两处调用（对比 `/chat` 端点）：

```python
# 缺失 1：Agent Memory 写入（/chat 端点 L512）
_record_agent_memories(
    user_id=user_id, conv_id=conv_id,
    message=message, result=result,
    evidence=react_result.evidence_items() if react_result else [],
    tool_trace_ids=react_result.trace_ids() if react_result else [],
)

# 缺失 2：异步用户画像更新（/chat 端点 L522）
asyncio.create_task(_memory.update_profile(user_id, conv_id))
```

**改为：** 在 `yield "done"` 之前补上这两处调用，确保三个端点行为一致。

> **⚠️ ReAct 启用时 `react_result` 为 None：** `_record_agent_memories()` 的 `evidence` 和 `tool_trace_ids` 参数需从 `result.react_traces` 中提取（而非 `react_result`）。

### 4.5 修正 `_stream_chat` progress 事件顺序

**文件：** `api/main.py`，`_stream_chat()` 函数

**问题：** 当前 "reviewing" 事件（~L630）在 `_orchestrator.run()` 之前发送。应调整为 `executing → run → reviewing → done`。

---

## Phase A-5：上下文去重与优先级排序

> 目标：多种记忆源注入时，自动去重并按优先级排序，避免上下文冗余。
> 需求：R-CM08
> 完成标准：同一条信息出现在多个源中时，只保留优先级最高的版本；上下文不冗余。

### ⚠️ 风险点

- 去重是纯字符串操作（基于前 80 字符匹配），不调 LLM
- 优先级排序依赖记忆源的可信度标记，需与 R-CM04（verified_level）配合
- **🔴 Bug**：`recent_messages` 是 `List[Message]`（dataclass 实例），不是 `List[str]`。`_add_section` 对 `Message` 对象调用 `self._clean(item)` 会得到 dataclass 的 `repr()` 字符串而非消息内容。需对 `recent_messages` 做特殊处理（预格式化为 `f"{m.role.value}: {m.content}"`）
- **⚡ 冲突**：A1 和 A5 都要修改 `to_prompt_text()` 方法，并行开发会产生物理冲突。建议先做 A5（建立去重框架），再在框架中做 A1（新增 `agent_memories` 段）

### 5.1 `to_prompt_text()` 增加去重逻辑

**文件：** `memory/conversation_memory.py`，`MemoryContext.to_prompt_text()`

**改为：** 在拼接各段时，维护一个 `seen_prefixes` 集合，基于每条内容的前 80 字符去重。优先级：agent_memory > episodic > user_profile > recent_messages。

```python
def to_prompt_text(self) -> str:
    parts = []
    seen = set()

    def _add_section(label: str, items: List[str], max_items: int = 3):
        added = 0
        for item in items:
            prefix = self._clean(item)[:80]
            if prefix in seen:
                continue
            seen.add(prefix)
            if added == 0:
                parts.append(f"[{label}]")
            parts.append(f"- {self._clean(item)}")
            added += 1
            if added >= max_items:
                break

    _add_section("相关分析结论", self.agent_memories, max_items=3)
    # 其余段按优先级依次调用 _add_section
    # 单值字段（非列表）的特殊处理：
    if self.summary:
        _add_section("会话摘要", [self.summary], max_items=1)
    if self.user_profile:
        _add_section("用户画像", [json.dumps(self.user_profile, ensure_ascii=True)], max_items=1)
    _add_section("相关历史", self.relevant_history, max_items=3)
    # ⚠️ recent_messages 是 List[Message]，需预格式化为 List[str]：
    _add_section("最近对话", [
        f"{m.role.value}: {m.content}" for m in self.recent_messages
    ], max_items=5)
```

> **注意：** `recent_messages` 类型为 `List[Message]`，必须在传入 `_add_section` 前预格式化为字符串列表。

### 5.2 优先级常量定义

**文件：** `memory/conversation_memory.py`

**新增：**
```python
# 上下文源优先级（数值越小越优先）
CONTEXT_PRIORITY = {
    "agent_memory_verified": 1,
    "agent_memory": 2,
    "episodic": 3,
    "user_profile": 4,
    "working_memory": 5,
}
```

---

## Phase B-1：Agent Memory 生命周期（去重 + TTL）

> 目标：相同结论不重复存储，低价值记忆自动过期。
> 需求：R-CM04
> 完成标准：用户两次问相同问题只产生一条记忆记录；超过 TTL 的记忆不再被检索到。

### ⚠️ 风险点

- `canonical_key` 的去重粒度需谨慎设计——太粗会覆盖不同结论，太细会去重失效
- `update()` 操作需要 ChromaDB 支持（当前 `add()` 可能抛重复 ID 异常）
- **ID 冲突**：当前 `add_record()` 使用 `_make_id()` 生成 memory_id（基于 `content[:240]` 哈希），B1 新增 `_make_canonical_key()`（基于 `content[:100]` 哈希）。两套 ID 系统可能冲突——需统一使用 `canonical_key` 作为 `collection.add()` 的 `ids` 参数，废弃旧的 `_make_id` 逻辑

### 1.1 写入前去重

**文件：** `memory/agent_memory.py`，`AgentMemoryStore.add_record()`

**改为：** 在 `self._collection.add()` 之前增加：

```python
# 去重检查
canonical_key = self._make_canonical_key(
    user_id=user_id, doc_id=doc_id or "",
    agent_type=agent_type, content=clean_content,
)
try:
    existing = self._collection.get(ids=[canonical_key])
    if existing and existing["documents"]:
        # 已有相似结论，更新而非新增
        self._collection.update(
            ids=[canonical_key],
            documents=[clean_content[:self.MAX_CONTENT_CHARS]],
            metadatas=[metadata],
        )
        return canonical_key
except Exception:
    pass  # 首次写入或查询失败，走正常 add 流程
```

### 1.2 `_make_canonical_key()` 辅助方法

**文件：** `memory/agent_memory.py`

**新增：**
```python
@staticmethod
def _make_canonical_key(
    user_id: str, doc_id: str, agent_type: str, content: str,
) -> str:
    """生成去重用的 canonical key。"""
    import hashlib
    fingerprint = hashlib.md5(
        f"{user_id}:{doc_id}:{agent_type}:{content[:100]}".encode()
    ).hexdigest()[:16]
    return f"canon_{fingerprint}"
```

### 1.3 `search()` 过滤过期记录

**文件：** `memory/agent_memory.py`，`AgentMemoryStore.search()`

**改为：** 在结果返回前过滤 `expires_at < now` 的记录：

```python
now = datetime.now().isoformat()
items = [
    item for item in items
    if not item.get("expires_at") or item["expires_at"] > now
]
```

### 1.4 `cleanup_expired()` 方法 + 触发机制

**文件：** `memory/agent_memory.py`

**新增清理方法：**
```python
def cleanup_expired(self) -> int:
    """清理过期记忆，返回删除条数。"""
    try:
        all_results = self._collection.get()
        if not all_results or not all_results["ids"]:
            return 0
        now = datetime.now().isoformat()
        expired_ids = []
        for i, mid in enumerate(all_results["ids"]):
            meta = all_results["metadatas"][i] if all_results["metadatas"] else {}
            expires = meta.get("expires_at", "")
            if expires and expires < now:
                expired_ids.append(mid)
        if expired_ids:
            self._collection.delete(ids=expired_ids)
            logger.info(f"清理了 {len(expired_ids)} 条过期 Agent Memory")
        return len(expired_ids)
    except Exception as ex:
        logger.warning(f"Agent Memory 过期清理失败: {ex}")
        return 0
```

**触发机制：**

在 `api/main.py` lifespan 中启动一个轻量 asyncio 定时任务：

```python
async def _cleanup_loop(store, interval_minutes: int = 60):
    while True:
        await asyncio.sleep(interval_minutes * 60)
        try:
            n = store.cleanup_expired()
            if n > 0:
                logger.info(f"Agent Memory 定时清理: {n} 条")
        except Exception:
            pass

# lifespan 中
asyncio.create_task(_cleanup_loop(_agent_memory,
    interval_minutes=int(os.getenv("AGENT_MEMORY_CLEANUP_INTERVAL_MINUTES", "60"))))
```

---

## Phase B-2：R-TP04 补充 — Supervisor 动态重规划

> 目标：完成 `TOOL_USE_AND_PLANNING_REQUIREMENT.md` R-TP04 的剩余 20%：
> DAG 执行中的 checkpoint 回调 + Supervisor 的 `revise_plan()`。
> 需求：R-CM06
> 完成标准：子任务 A 发现"文档缺少关键字段"后，Supervisor 可修订后续子任务 B。

### ⚠️ 风险点

- `revise_plan()` 是额外的 LLM 调用，增加 ~1-2s 延迟
- 修订后的 plan 需要和原 DAG 状态合并，已完成任务不能重复执行
- **🔴 前置缺失**：`TaskPlan` 类缺少 `to_prompt_text()` 方法，`revise_plan()` 代码中调用它但方法不存在，需先实现
- **🟡 Bug**：`_execute_task()` 中 mode 分支是死代码（`"direct"` 和 `"react"` 分支执行完全相同逻辑），需在此任务中一并修复
- **🟡 Bug**：`_execute_task()` 中 upstream `on_failure` 判断有误——第 278 行 `cancelled=task.on_failure == "skip"` 读了下游自身的策略而非上游的 `on_failure`，应为 `cancelled=(on_failure == "skip")`

### 2.0 前置：`TaskPlan.to_prompt_text()` 方法

**文件：** `agents/supervisor_agent.py`，`TaskPlan` 类

**新增方法：**
```python
def to_prompt_text(self) -> str:
    """将 TaskPlan 序列化为 LLM 可读的文本。"""
    lines = [f"策略: {self.strategy}"]
    for t in self.tasks:
        lines.append(
            f"  Task {t.id}: [{t.agent}] {t.instruction} "
            f"(mode={t.mode}, depends_on={t.depends_on}, on_failure={t.on_failure})"
        )
    return "\n".join(lines)
```

### 2.1 `SupervisorAgent.revise_plan()` 实现

**文件：** `agents/supervisor_agent.py`

**新增方法：**
```python
async def revise_plan(
    self,
    original_plan: TaskPlan,
    completed_results: List[TaskResult],
) -> Optional[TaskPlan]:
    """基于已完成任务的结果，修订剩余计划。

    Args:
        original_plan: 原始 TaskPlan
        completed_results: 已完成任务的执行结果

    Returns:
        修订后的 TaskPlan，或 None（无需修订）
    """
    # 提取已完成任务的关键发现
    findings = []
    for tr in completed_results:
        if tr.response and tr.response.success:
            findings.append(
                f"[{tr.task_id}] {tr.response.content[:300]}"
            )

    if not findings:
        return None

    prompt = f"""原始计划:
{original_plan.to_prompt_text()}

已完成任务的结果:
{"\n".join(findings)}

请判断剩余任务是否需要调整。如果需要，输出修订后的 JSON 计划（与原始格式相同）；
如果不需要，输出: {{"needs_revision": false}}"""

    resp = await self._client.messages.create(
        model=self._model, max_tokens=1024, temperature=0.0,
        system="你是任务规划专家，根据中间结果判断是否需要调整后续计划。",
        messages=[{"role": "user", "content": prompt}],
    )
    raw = resp.content[0].text
    # 解析 JSON 响应：先尝试完整 JSON，再尝试从文本中提取
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        s, e = raw.find("{"), raw.rfind("}") + 1
        if s >= 0 and e > s:
            data = json.loads(raw[s:e])
        else:
            logger.warning(f"revise_plan 响应无法解析: {raw[:200]}")
            return None

    if data.get("needs_revision") is False:
        return None
    return TaskPlan.from_dict(data)
```

### 2.2 `DAGExecutor` checkpoint 回调

**文件：** `agents/supervisor_agent.py`，`DAGExecutor.execute()` 方法

**改为：** 新增 `checkpoint_callback` 参数：

```python
async def execute(
    self,
    plan: TaskPlan,
    orchestrator,
    cancel_event: Optional[asyncio.Event] = None,
    checkpoint_callback: Optional[Callable] = None,
) -> DAGResult:
```

每完成一个子任务后调用 `checkpoint_callback`，如果返回新的 `TaskPlan` 则替换剩余 DAG。修订次数达 `MAX_REVISIONS`（默认 2）后跳过回调。

> **⚠️ 回调时机：** 在每个子任务完成后（`_execute_task` 写入 `results` 后）、下一层开始前调用。需传入已完成任务列表和当前 plan，返回新 plan 或 None。

### 2.3 `AgentOrchestrator._run_with_supervisor()` 注册回调

**文件：** `agents/orchestrator.py`

**改为：** 传入 checkpoint 回调，内部调用 `self._supervisor.revise_plan()`。

---

## Phase B-3：ReAct 草稿本 → ToolTrace 透出

> 目标：scratchpad 中的关键发现通过 ToolTrace 暴露给前端，实现"推理进度可见"。
> 需求：R-CM02 延伸
> 完成标准：前端可看到 Agent 在推理过程中的阶段性发现。

### ⚠️ 风险点

- 此为 UX 增强，不改变核心逻辑，改动量小
- 需要与前端协商 ToolTrace 的展示格式

### 3.1 ToolTrace 新增 scratchpad 快照

**文件：** `agents/react_executor.py`，`ToolTrace` dataclass

**改为：** 新增可选字段：
```python
scratchpad_snapshot: Optional[Dict[str, Any]] = None
```

### 3.2 ReAct 循环中记录快照

**文件：** `agents/base.py`，`_handle_react()` 方法

**改为：** 每次工具调用后，如果 `req.scratchpad` 有变更，记录快照到 `ToolTrace.scratchpad_snapshot`。

---

## Phase C-1：会话自动归档到 Agent Memory

> 目标：会话结束后自动提取关键结论存入 Agent Memory。
> 需求：R-CM07
> 完成标准：一次 ≥5 条消息的交流后，关键结论自动写入 `agent_memory`。

### ⚠️ 风险点

- 归档是异步操作，不应阻塞用户响应
- 短对话（如"你好"→"你好"）不应归档

### 1.1 `MemoryManager.archive_session_to_agent_memory()` 实现

**文件：** `memory/conversation_memory.py`

**新增方法：**
```python
async def archive_session_to_agent_memory(
    self,
    agent_memory_store: Any,
    user_id: str,
    conv_id: str,
) -> None:
    """将当前会话的关键结论提取并归档到 Agent Memory。"""
    messages = await self._get_working_memory(user_id, conv_id)
    min_messages = int(os.getenv("SESSION_ARCHIVE_MIN_MESSAGES", "5"))
    if len(messages) < min_messages:
        return  # 短对话不归档

    # ⚠️ 注意：工作记忆可能已被 _compress() 压缩（只保留最近 5 条），归档质量可能下降

    # 用 LLM 提取关键结论
    text = "\n".join(
        f"{m.role.value}: {m.content}" for m in messages[-10:]
    )
    prompt = f"""从以下对话中提取关键结论和发现（JSON 格式）。
对话:
{text}

返回格式: {{"findings": ["结论1", "结论2"], "risks": ["风险1"]}}"""

    try:
        resp = await self._client.messages.create(
            model=self._model, max_tokens=512, temperature=0.0,
            messages=[{"role": "user", "content": prompt}],
        )
        # 解析 JSON → 逐条写入 AgentMemoryStore
        data = json.loads(raw[s:e]) if (s := raw.find("{"), e := raw.rfind("}") + 1) and s >= 0 and e > s else {}
        for finding in data.get("findings", []):
            agent_memory_store.add_record(
                trace_id=f"archive_{conv_id}", user_id=user_id, conv_id=conv_id,
                agent_type="archiver", memory_type="session_archive",
                source_type="auto_archive", content=finding,
            )
        for risk in data.get("risks", []):
            agent_memory_store.add_record(
                trace_id=f"archive_{conv_id}", user_id=user_id, conv_id=conv_id,
                agent_type="archiver", memory_type="risk_archive",
                source_type="auto_archive", content=risk,
            )
    except Exception as ex:
        logger.warning(f"会话归档失败: {ex}")
```

### 1.2 `/chat` 端点中触发异步归档

**文件：** `api/main.py`，`chat()` 函数

**改为：** 在现有 `asyncio.create_task(_memory.update_profile(...))` 之后追加：

```python
# 异步归档到 Agent Memory（不阻塞响应）
if _agent_memory:
    asyncio.create_task(
        _memory.archive_session_to_agent_memory(
            _agent_memory, req.user_id, conv_id
        )
    )
```

---

## 文件改动汇总

| 任务 | 文件 | 改动行数 | 风险 |
|---|---|---|---|
| A1 | `memory/conversation_memory.py`, `api/main.py` | ~40 行 | 低 |
| A2 | `agents/base.py`, `tests/test_react_loop.py` | ~50 行 | 中（新增 LLM 调用 + 测试重构） |
| A3 | `agents/base.py`, `mcp/tool_manager.py` | ~80 行 | 中（需从零创建 ToolContext 类 + FC 路径传 context） |
| A4 | `api/main.py` | ~40 行 | 中（补齐 memory 写入 + 修正 progress 顺序） |
| A5 | `memory/conversation_memory.py` | ~35 行 | 中（需处理 Message 类型 + 与 A1 物理冲突） |
| B1 | `memory/agent_memory.py`, `api/main.py` | ~55 行 | 低 |
| B2 | `agents/supervisor_agent.py`, `agents/orchestrator.py` | ~170 行 | 中（新增 to_prompt_text + revise_plan + 修复 2 个 bug） |
| B3 | `agents/react_executor.py`, `agents/base.py` | ~15 行 | 低 |
| C1 | `memory/conversation_memory.py`, `api/main.py` | ~35 行 | 低 |
| **合计** | **10 个文件** | **~520 行** | |

> **注意：** 所有新增环境变量需在对应实施代码中新增 `os.getenv()` 读取，上述行数估算已包含。

### ⚡ 并行开发冲突提醒

| 冲突对 | 冲突文件 | 建议 |
|---|---|---|
| A1 ↔ A5 | `memory/conversation_memory.py` `to_prompt_text()` | **先 A5 后 A1**：A5 先建立去重框架，A1 在框架中新增 `agent_memories` 段 |
| A2 ↔ 现有测试 | `tests/test_react_loop.py` | A2 改变 `_manage_message_window` 签名后需同步更新 2 个测试用例 |

---

## 工时估算

| Phase | 任务数 | 预估工时 | 可并行 |
|---|---|---|---|
| Phase A | 5 | 3h | ⚠️ A1/A5 有文件冲突（同方法），建议顺序：A5→A1；A2/A3/A4 可并行 |
| Phase B | 3 | 3h | B1/B2 可并行；B3 需 A3 完成 |
| Phase C | 1 | 0.5h | 需 B1 完成 |
| **合计** | **9** | **~6.5h** | |

---

## 错误处理策略

每个任务需遵循统一的降级原则：**新增功能失败时，静默降级为旧行为，不阻塞请求**。

| 任务 | 失败场景 | 降级行为 | 日志级别 |
|---|---|---|---|
| A1 | AgentMemoryStore 不可用 / 超时 | 跳过自动注入，`agent_memories` 为空列表 | WARNING（首次）/ DEBUG（后续） |
| A2 | LLM 摘要调用失败 | 降级为 `[已省略中间N条...]` 文本 | WARNING |
| A2 | `self._client` 为 None | 直接走旧行为 | DEBUG |
| A3 | scratchpad 序列化失败 | 不追加到 system prompt | WARNING |
| A5 | 去重逻辑异常 | 不去重，直接拼接 | ERROR |
| B1 | `collection.update()` 失败 | 走正常 `add()` 流程，容忍偶尔重复 | WARNING |
| B1 | `cleanup_expired()` 异常 | 跳过本次清理 | WARNING |
| B2 | `revise_plan()` LLM 调用失败 | 返回 None，DAG 继续按原计划执行 | WARNING |
| C1 | 归档 LLM 调用失败 | 跳过本次归档 | WARNING |

---

## 测试策略

### 单元测试（离线，不依赖外部服务）

| 任务 | 测试文件 | 测试内容 |
|---|---|---|
| A1 | `tests/test_context_memory.py` | `MemoryContext` 含 `agent_memories` 字段时 `to_prompt_text()` 输出正确 |
| A2 | `tests/test_context_memory.py` | `_manage_message_window` 降级为旧行为（无 client 时） |
| A2 | `tests/test_react_loop.py` | ⚠ 需重构：`BaseAgent._manage_message_window()` 从静态调用改为实例方法后，现有 2 个测试（L173、L188）需改为 `async def` + mock `AsyncLLMClient` + `await` |
| A3 | `tests/test_context_memory.py` | `Request.scratchpad` 默认空字典，写入后可在 system prompt 中看到 |
| A5 | `tests/test_context_memory.py` | 相同前缀的两条记忆在 `to_prompt_text()` 中去重 |
| B1 | `tests/test_agent_memory.py` | `_make_canonical_key()` 对相同输入产生一致输出；去重逻辑 |
| B1 | `tests/test_agent_memory.py` | `cleanup_expired()` 过滤已过期记录 |

### 集成测试（需要 ChromaDB + Redis）

| 场景 | 验证点 |
|---|---|
| Agent Memory 自动注入 | `/chat` 请求响应中包含历史分析结论引用 |
| 窗口摘要不丢信息 | 多步 ReAct 后回答仍包含第一步检索的关键数据 |
| SSE 路径统一 | `/chat/stream` 和 `/chat` 对同一问题返回相同质量的回答 |

### 回归测试

| 端点 | 验证点 |
|---|---|
| `/chat` | 行为不变（不传 `agent_memory_store` 时） |
| `/react/execute` | 旧 API 行为不变 |
| `/documents/chat` | 文档对话功能不变 |

---

## 配置项

所有新增功能通过环境变量控制，默认启用，可通过设为 `0` 逐项回退。

| 环境变量 | 默认值 | 对应任务 | 说明 |
|---|---|---|---|
| `AGENT_MEMORY_AUTO_INJECT` | `1` | A1 | 设为 `0` 关闭自动注入，回到旧行为。已在 `get_context()` 中读取 |
| `AGENT_MEMORY_INJECT_TOP_K` | `3` | A1 | 自动注入检索条数。已在 `get_context()` 中读取 |
| `MEMORY_SCOPE_POLICY_ENABLED` | `0` | MSP | 设为 `1` 启用 `visibility_scope` 分层召回；默认关闭以保持旧精确过滤行为 |
| `MEMORY_DOCUMENT_SCOPE_INJECT_ENABLED` | `1` | MSP | 控制同文档授权跨会话召回 |
| `MEMORY_USER_SCOPE_INJECT_ENABLED` | `1` | MSP | 控制 user-scope 偏好低预算注入 |
| `MEMORY_SCOPE_CANDIDATE_MULTIPLIER` | `4` | MSP | 策略检索候选扩展倍数 |
| `WINDOW_SUMMARIZE_ENABLED` | `1` | A2 | 设为 `0` 回退到纯文本占位。⚠ 实施时需在 `_manage_message_window()` 中新增 `os.getenv()` 读取 |
| `SCRATCHPAD_MAX_CHARS` | `2000` | A3 | scratchpad 注入 system prompt 的最大字符数。⚠ 实施时需在 `_handle_react()` 中新增 `os.getenv()` 读取 |
| `AGENT_MEMORY_DEFAULT_TTL_HOURS` | `72` | B1 | 新记忆默认 TTL，0 = 永不过期。已在 `add_record()` 中读取 |
| `AGENT_MEMORY_CLEANUP_INTERVAL_MINUTES` | `60` | B1 | cleanup 定时任务间隔 |
| `SESSION_ARCHIVE_MIN_MESSAGES` | `5` | C1 | 触发归档的最小消息数。已在 `archive_session_to_agent_memory()` 中读取 |
| `REACT_LOOP_ENABLED` | `0` | A4 | （已有，代码默认 `"0"`）设为 `1` 启用 ReAct 循环。注意：代码当前默认关闭，文档与代码需保持一致 |

---

## 不做的事（不在本计划范围）

- ❌ 引入 ADK Session/State 对象模型
- ❌ Event 驱动的状态更新机制
- ❌ Vertex Memory Bank 集成
- ❌ LangGraph Checkpointer 持久化
- ❌ 程序记忆（Reflection 模式）
- ❌ Agent Memory 完整监控评测（`AGENT_MEMORY_RAG_PLAN.md` P4）

以上内容保持独立，不混入本次增强。
