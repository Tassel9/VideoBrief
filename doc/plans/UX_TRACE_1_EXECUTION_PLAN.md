# UX-TRACE-1 执行计划

日期：2026-06-10

> 对照 `CHAT_RESPONSE_TRACE_REQUIREMENT.md` 和 `UX_TRACE_1_IMPLEMENTATION_STATUS.md`，
> 本文档给出从当前代码到全部需求完成的**分步实施方案**。
> 每一节对应一个可独立提交的变更单元。

---

## 总览

```
Phase 1 (后端)     answer_mode 参数 + max_tokens 分支    ── 约 4 个文件
Phase 2 (前端)     回答深度分段控件                        ── 约 2 个文件
Phase 3 (后端)     trace_summary 响应字段                  ── 约 1 个文件（与 P1 同文件，建议串行）
Phase 4 (前端)     气泡内执行摘要 + 可展开执行记录          ── 约 2 个文件
Phase 5 (前端)     阶段化生成状态                          ── 约 1 个文件
```

依赖关系：

```mermaid
flowchart LR
  P1["Phase 1
后端 answer_mode"] --> P2["Phase 2
前端深度控件"]
  P1 --> P3["Phase 3
后端 trace_summary"]
  P3 --> P4["Phase 4
前端执行记录气泡"]
  P2 -.-> P4
  P5["Phase 5
阶段化状态"]
```

> **注意：** Phase 1 和 Phase 3 都修改 `api/main.py`（邻行区域），不可并行开发；
> 建议按 P1 → P3 顺序在同一分支推进。
> Phase 4 的 `startNewTask` 引用 Phase 2 的 `setAnswerMode`（虚线依赖），P2 应在 P4 前完成。
> Phase 5 独立，无依赖。

### ⚠️ 前置技术债：`agents/` 代码重复

`agents/agent_orchestrator.py` 与 `agents/base.py` 各自定义了完整且同名的
`Request`、`BaseAgent`、`AgentResponse`、`OrchestratorResult`、`AgentStats`。
`base.py` 的 `_call_llm` 已支持 `tools` 参数（更先进），但 API 实际 import 的是
`agent_orchestrator.py`。

**本计划 Phase 1 同时修改两个文件**，确保两端 `Request` 和 `_call_llm` 同步。
彻底消除重复不在本需求范围内。

---

## Phase 1：后端 answer_mode 参数 + max_tokens 分支

> 目标：`/documents/chat` 接受 `answer_mode`，后端据此调整生成参数。
> 完成标准：Swagger UI 中传入 `answer_mode: "detailed"` 得到更长回答。

### 1.1 `DocumentChatRequest` 加字段

**文件：** `api/main.py`，约第 374 行

**现状：**
```python
class DocumentChatRequest(BaseModel):
    message: str
    user_id: str = "anonymous"
    conv_id: Optional[str] = None
    doc_id:  Optional[str] = None
    top_k:   int = 4
```

**改为：**
```python
class DocumentChatRequest(BaseModel):
    message: str
    user_id: str = "anonymous"
    conv_id: Optional[str] = None
    doc_id:  Optional[str] = None
    top_k:   int = 4
    answer_mode: str = "standard"  # "brief" | "standard" | "detailed"
    show_trace: bool = True        # 是否返回 trace_summary

    @field_validator("answer_mode")
    @classmethod
    def _check_mode(cls, v: str) -> str:
        if v not in ("brief", "standard", "detailed"):
            raise ValueError("answer_mode must be brief, standard, or detailed")
        return v
```

> **注意：** 需要在文件顶部追加 `from pydantic import field_validator`（如尚未导入）。
>
> **已知限制：**
> - 主 `/chat` 端点的 `ChatRequest` 模型暂不同步增加 `answer_mode`，本需求以文档聊天为核心场景。
> - 主 `/chat` 端点的 `ChatResponse` 不含 `sources`/`tool_traces`/`trace_summary`（通用聊天的 trace 可见性不在本需求范围）。
> 以上两项后续可作为 Phase 1b 补充。

### 1.2 `Request` dataclass 传递 `answer_mode`（两处同步）

**文件：** `agents/agent_orchestrator.py`（约第 90 行）**和** `agents/base.py`（约第 70 行）

> 两个文件各自定义了同名的 `Request` dataclass，必须同步修改。

**现状（两份文件相同）：**
```python
@dataclass
class Request:
    message:     str
    user_id:     str
    conv_id:     str
    context:     str = ""
    history:     Optional[List[Dict[str, str]]] = None
    intent:      Optional[IntentCategory] = None
    urgency:     Optional[UrgencyLevel]   = None
    request_id:  str = field(default_factory=lambda: str(uuid.uuid4())[:8])
```

**改为（两份文件相同）：**
```python
@dataclass
class Request:
    message:     str
    user_id:     str
    conv_id:     str
    context:     str = ""
    history:     Optional[List[Dict[str, str]]] = None
    intent:      Optional[IntentCategory] = None
    urgency:     Optional[UrgencyLevel]   = None
    request_id:  str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    answer_mode: str = "standard"  # "brief" | "standard" | "detailed"
```

### 1.3 `BaseAgent._call_llm` 按模式设置 `max_tokens`（两处同步）

**文件：** `agents/agent_orchestrator.py`（约第 148 行）**和** `agents/base.py`（约第 138 行）

> 两个文件各自定义了 `BaseAgent._call_llm`，签名略有不同（base.py 多了 `tools` 参数）。
> 以下以 `agent_orchestrator.py` 为基准；`base.py` 需要在保持 `tools` 参数的前提下同样加入模式分支。

**`agent_orchestrator.py` 现状：**
```python
async def _call_llm(self, req: Request) -> str:
    def _clean(s: str) -> str:
        return s.encode("utf-8", errors="ignore").decode("utf-8")

    messages = []
    if req.context:
        messages.append({"role": "user", "content": f"[背景信息]\n{_clean(req.context)}"})
        messages.append({"role": "assistant", "content": "好的，我已了解背景信息。"})
    messages.append({"role": "user", "content": _clean(req.message)})

    resp = await self._client.messages.create(
        model=self._model,
        max_tokens=1024,
        system=self.system_prompt,
        messages=messages,
    )
    return resp.content[0].text
```

**改为（在 `BaseAgent` 类内部）：**
```python
class BaseAgent:
    """所有 Agent 的基类，封装 LLM 调用和统计。"""

    # ── 回答深度配置 ─────────────────────────────────────────────────
    _MODE_MAX_TOKENS = {
        "brief": 800,
        "standard": 1500,
        "detailed": 2800,
    }

    # ... 其余现有代码 ...

    async def _call_llm(self, req: Request) -> str:
        def _clean(s: str) -> str:
            return s.encode("utf-8", errors="ignore").decode("utf-8")

        mode = getattr(req, "answer_mode", "standard") or "standard"
        max_tokens = self._MODE_MAX_TOKENS.get(mode, 1500)

        messages = []
        if req.context:
            messages.append({"role": "user", "content": f"[背景信息]\n{_clean(req.context)}"})
            messages.append({"role": "assistant", "content": "好的，我已了解背景信息。"})
        messages.append({"role": "user", "content": _clean(req.message)})

        system_prompt = self._build_system_prompt(mode)

        resp = await self._client.messages.create(
            model=self._model,
            max_tokens=max_tokens,
            system=system_prompt,
            messages=messages,
        )
        return resp.content[0].text

    def _build_system_prompt(self, mode: str) -> str:
        """按模式拼接 system prompt 约束。"""
        base = self.system_prompt
        if mode == "brief":
            return base + (
                "\n\n当前为简短模式：只输出核心结论，使用列表形式，不超过 5 条。"
                "不需要展开解释、证据或建议。"
            )
        if mode == "detailed":
            return base + (
                "\n\n当前为详细模式：请展开说明，列出证据依据，指出信息局限性，"
                "并给出下一步建议。使用结构化格式（标题、列表、分段）。"
            )
        return base  # standard: 原样
```

**`agents/base.py` 适配要点：**
- `_call_llm` 签名保持 `(self, req: Request, tools: Optional[List[...]] = None)` 不变
- 在 `**kwargs` 构建中，用 `max_tokens=max_tokens` 替换硬编码 `max_tokens=1024`
- 同样调用 `self._build_system_prompt(mode)` 替换 `system=self.system_prompt`

### 1.4 `/documents/chat` 传递 `answer_mode`

**文件：** `api/main.py`，约第 1100 行

**现状（构建 orch_req 处）：**
```python
orch_req = OrcReq(
    message=req.message,
    user_id=req.user_id,
    conv_id=conv_id,
    context=full_context,
    history=history,
    request_id=request_id,
)
```

**改为：**
```python
orch_req = OrcReq(
    message=req.message,
    user_id=req.user_id,
    conv_id=conv_id,
    context=full_context,
    history=history,
    request_id=request_id,
    answer_mode=req.answer_mode,
)
```

**同步修复：`_stream_chat` 中的 `OrcReq` 构造**（同一文件，约第 578 行）：

`/chat/stream` 和 `/documents/chat/stream` 共用 `_stream_chat`，其内部同样构建 `OrcReq` 且缺少 `answer_mode`。需要同步添加：

```python
# _stream_chat 中（约第 578 行）
# 现状：
orch_req = OrcReq(
    message=message, user_id=user_id, conv_id=conv_id,
    context=full_context, history=history, request_id=request_id,
)
# 改为：
orch_req = OrcReq(
    message=message, user_id=user_id, conv_id=conv_id,
    context=full_context, history=history, request_id=request_id,
    answer_mode="standard",  # SSE 端点暂不暴露深度控制，固定 standard
)
```

### 1.5 Phase 1 验证方式

```bash
# 在 Swagger UI (http://localhost:8010/docs) 或 curl：
curl -X POST http://localhost:8010/documents/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"总结这个文档","answer_mode":"detailed","doc_id":"<任意ready文档ID>"}'
# 预期：回答明显长于 current max_tokens=1024 的结果
```

---

## Phase 2：前端回答深度分段控件

> 目标：UI 输入区出现 `简短 | 标准 | 详细` 分段按钮，请求携带 `answer_mode`。
> 依赖：Phase 1 完成。

### 2.1 TypeScript 接口和 API 函数

**文件：** `frontend/src/api/docflow.ts`

**`ChatResponse` 接口**（约第 113 行）——无需改，响应结构不变。

**`chatWithDocument` 函数签名**（约第 249 行）：

**现状：**
```typescript
export async function chatWithDocument(args: {
  message: string
  docId?: string
  convId?: string
  userId?: string
  topK?: number
}): Promise<ChatResponse> {
  return requestJson<ChatResponse>('/documents/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      message: args.message,
      user_id: args.userId ?? 'web-user',
      conv_id: args.convId,
      doc_id: args.docId,
      top_k: args.topK ?? 4,
    }),
  })
}
```

**改为：**
```typescript
export async function chatWithDocument(args: {
  message: string
  docId?: string
  convId?: string
  userId?: string
  topK?: number
  answerMode?: string
}): Promise<ChatResponse> {
  return requestJson<ChatResponse>('/documents/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      message: args.message,
      user_id: args.userId ?? 'web-user',
      conv_id: args.convId,
      doc_id: args.docId,
      top_k: args.topK ?? 4,
      answer_mode: args.answerMode ?? 'standard',
    }),
  })
}
```

### 2.2 `App.tsx` 增加状态和控件

**文件：** `frontend/src/App.tsx`

**(a) 加状态（约第 90 行，与其他 useState 并列）：**

```typescript
const [answerMode, setAnswerMode] = useState<string>('standard')
```

**(b) 调用 chatWithDocument 时透传（约第 316 行）：**

**现状：**
```typescript
const response: ChatResponse = await chatWithDocument({
  message,
  docId: targetDocId,
  convId,
  topK: 4,
})
```

**改为：**
```typescript
const response: ChatResponse = await chatWithDocument({
  message,
  docId: targetDocId,
  convId,
  topK: 4,
  answerMode,
})
```

**(c) 在 textarea 和发送按钮之间加分段控件（约第 590 行，`</textarea>` 之后、底部工具栏之前）：**

在 `</textarea>` 后插入：
```tsx
<div className="flex items-center gap-1 px-2 pb-2">
  <span className="mr-2 text-xs text-zinc-400">回答深度</span>
  {(['brief', 'standard', 'detailed'] as const).map((mode) => (
    <button
      key={mode}
      type="button"
      onClick={() => setAnswerMode(mode)}
      className={`rounded px-2.5 py-1 text-xs font-medium transition ${
        answerMode === mode
          ? 'bg-zinc-200 text-zinc-900'
          : 'text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700'
      }`}
    >
      {{ brief: '简短', standard: '标准', detailed: '详细' }[mode]}
    </button>
  ))}
</div>
```

### 2.3 Phase 2 验证方式

- `npm run build` 通过。
- 浏览器中能看到发送按钮上方有 `回答深度  简短 | 标准 | 详细` 三段控件。
- 切换到"简短"发送消息，回答明显更短（≤800 tokens 产出）。
- 切换到"详细"发送消息，回答有展开说明、证据、建议。

---

## Phase 3：后端 `trace_summary` 响应字段

> 目标：`/documents/chat` 返回 `trace_summary`，包含工具数、证据数、耗时和步骤摘要。
> 依赖：Phase 1 完成（修改同一文件 `api/main.py` 的邻行区域，必须串行）。
> 注意：当 `req.show_trace` 为 False 时跳过 trace_summary 构建。

### 3.1 新增 `_build_trace_summary` 辅助函数

**文件：** `api/main.py`

在 `_run_react_tools` 函数附近（约第 1378 行之后）新增：

```python
def _build_trace_summary(
    traces: List[Any],
    evidence_items: List[Dict[str, Any]],
    latency_ms: float,
) -> Dict[str, Any]:
    """从 ReAct traces 构建前端友好的 trace_summary。"""
    steps = []
    for trace in traces:
        params = getattr(trace, "params", {}) or {}
        # 过滤敏感/过长参数
        safe_params = {
            k: v for k, v in params.items()
            if k not in {"api_key", "token", "password"}
        }
        params_text = ", ".join(
            f"{k}={_truncate(str(v), 40)}"
            for k, v in list(safe_params.items())[:3]
        )

        # 结果摘要
        items = _count_result_items(getattr(trace, "result_data", None))
        result_summary = f"命中 {items} 条结果" if items else "无结果"

        steps.append({
            "tool_name": getattr(trace, "tool_name", "unknown"),
            "status": "success" if getattr(trace, "success", False) else "failed",
            "params_summary": params_text,
            "result_summary": result_summary,
            "cached": bool(getattr(trace, "cached", False)),
        })

    return {
        "tool_count": len(traces),
        "source_count": len(evidence_items),
        "latency_ms": round(latency_ms, 1),
        "steps": steps,
    }


def _truncate(text: str, max_len: int) -> str:
    """截断文本，超出加 …"""
    if len(text) <= max_len:
        return text
    return text[:max_len] + "…"


def _count_result_items(result_data: Any) -> int:
    """计算工具返回的结果条数。"""
    if isinstance(result_data, list):
        return len(result_data)
    if isinstance(result_data, dict):
        results = result_data.get("results")
        if isinstance(results, list):
            return len(results)
    return 0
```

### 3.2 `/documents/chat` 构建并返回 `trace_summary`

**文件：** `api/main.py`，约第 1140 行

**现状：**
```python
return {
    "conv_id": conv_id,
    "doc_id": req.doc_id,
    "response": response_text,
    "agent_type": result.agent_type.value,
    "latency_ms": round(result.latency_ms, 1),
    "sources": react_result.evidence_items(),
    "tool_traces": [trace.to_dict() for trace in react_result.traces],
}
```

**改为：**
```python
trace_list = react_result.traces
evidence_list = react_result.evidence_items()

response_body = {
    "conv_id": conv_id,
    "doc_id": req.doc_id,
    "response": response_text,
    "agent_type": result.agent_type.value,
    "latency_ms": round(result.latency_ms, 1),
    "sources": evidence_list,
    "tool_traces": [trace.to_dict() for trace in trace_list],
}
if req.show_trace:
    response_body["trace_summary"] = _build_trace_summary(
        traces=trace_list,
        evidence_items=evidence_list,
        latency_ms=result.latency_ms,
    )
return response_body
```

### 3.3 Phase 3 验证方式

```bash
curl -X POST http://localhost:8010/documents/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"总结这个文档","doc_id":"<任意ready文档ID>"}'
# 预期响应中包含 trace_summary 字段：
# "trace_summary": {"tool_count":1, "source_count":2, "latency_ms":3200, "steps":[...]}
```

---

## Phase 4：前端气泡内执行摘要 + 可展开执行记录

> 目标：每条助手消息下方显示执行摘要行，点击可展开查看工具步骤和证据。
> 依赖：Phase 3 完成。

### 4.1 TypeScript 类型定义

**文件：** `frontend/src/api/docflow.ts`

新增接口（`ChatResponse` 之前）：

```typescript
export interface TraceSummaryStep {
  tool_name: string
  status: string
  params_summary: string
  result_summary: string
  cached: boolean
}

export interface TraceSummary {
  tool_count: number
  source_count: number
  latency_ms: number
  steps: TraceSummaryStep[]
}
```

`ChatResponse` 接口（约第 113 行）增加字段：

**现状：**
```typescript
export interface ChatResponse {
  conv_id: string
  doc_id?: string | null
  response: string
  agent_type: string
  latency_ms: number
  sources: SourceItem[]
  tool_traces: ToolTrace[]
}
```

**改为：**
```typescript
export interface ChatResponse {
  conv_id: string
  doc_id?: string | null
  response: string
  agent_type: string
  latency_ms: number
  sources: SourceItem[]
  tool_traces: ToolTrace[]
  trace_summary?: TraceSummary
}
```

### 4.2 `Message` 类型扩展 + 新增 import

**文件：** `frontend/src/App.tsx`

**(a) 在文件顶部 import 中增加 `TraceSummary`（约第 23 行）：**

```typescript
import {
  ApiError,
  type ChatResponse,
  type Document,
  type DocumentTask,
  type DocumentStatus,
  type MediaExtractionResponse,
  type SourceItem,
  type ToolTrace,
  type TraceSummary,    // ← 新增
  chatWithDocument,
  ...
} from './api/docflow'
```

**(b) `Message` 类型（约第 37 行）：**

**现状：**
```typescript
type Message = {
  id: string
  role: 'user' | 'assistant'
  content: string
}
```

**改为：**
```typescript
type Message = {
  id: string
  role: 'user' | 'assistant'
  content: string
  traceSummary?: TraceSummary
}
```

### 4.3 保存 `traceSummary` 到消息

**文件：** `frontend/src/App.tsx`，约第 320 行

**现状：**
```typescript
setSources(response.sources ?? [])
setToolTraces(response.tool_traces ?? [])
setMessages((items) => [
  ...items,
  { id: crypto.randomUUID(), role: 'assistant', content: response.response },
])
```

**改为：**
```typescript
setSources(response.sources ?? [])
setToolTraces(response.tool_traces ?? [])
setMessages((items) => [
  ...items,
  {
    id: crypto.randomUUID(),
    role: 'assistant',
    content: response.response,
    traceSummary: response.trace_summary,
  },
])
```

### 4.4 `MessageBubble` 加执行记录折叠区

**文件：** `frontend/src/App.tsx`，约第 860 行

**现状 `MessageBubble`：**
```tsx
function MessageBubble({ message }: { message: Message }) {
  const user = message.role === 'user'
  return (
    <div className={`flex ${user ? 'justify-end' : 'justify-start'}`}>
      <div className={`max-w-[78%] ...`}>
        {user ? (
          <span className="whitespace-pre-wrap">{message.content}</span>
        ) : (
          <div className="assistant-markdown">
            <ReactMarkdown>{message.content}</ReactMarkdown>
          </div>
        )}
      </div>
    </div>
  )
}
```

**改为：**
```tsx
function MessageBubble({ message }: { message: Message }) {
  const user = message.role === 'user'
  const [traceOpen, setTraceOpen] = useState(false)
  const summary = message.traceSummary

  return (
    <div className={`flex ${user ? 'justify-end' : 'justify-start'}`}>
      <div className="min-w-0 max-w-[78%]">
        {/* 气泡本体 */}
        <div
          className={`overflow-hidden rounded-md px-4 py-3 text-sm leading-6 break-words ${
            user ? 'bg-zinc-950 text-white' : 'border border-zinc-200 bg-white text-zinc-800'
          }`}
        >
          {user ? (
            <span className="whitespace-pre-wrap">{message.content}</span>
          ) : (
            <div className="assistant-markdown">
              <ReactMarkdown>{message.content}</ReactMarkdown>
            </div>
          )}
        </div>

        {/* 执行摘要行（仅 assistant 且有 trace_summary 时显示） */}
        {!user && summary && summary.tool_count > 0 && (
          <div className="mt-1.5">
            <button
              type="button"
              onClick={() => setTraceOpen((v) => !v)}
              className="flex items-center gap-1.5 rounded px-1.5 py-0.5 text-xs text-zinc-400 transition hover:bg-zinc-100 hover:text-zinc-600"
            >
              <span>
                已检索 {summary.source_count} 个片段 · 调用 {summary.tool_count} 个工具 · 耗时 {(summary.latency_ms / 1000).toFixed(1)}s
              </span>
              <ChevronRight
                className={`size-3 transition ${traceOpen ? 'rotate-90' : ''}`}
              />
            </button>

            {traceOpen && (
              <div className="mt-2 rounded-md border border-zinc-200 bg-zinc-50 p-3 text-xs">
                <p className="mb-2 font-semibold text-zinc-700">执行记录</p>
                <ol className="space-y-2">
                  {summary.steps.map((step, i) => (
                    <li key={i} className="flex gap-2">
                      <span className="mt-0.5 shrink-0 font-mono text-zinc-400">{i + 1}.</span>
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <code className="rounded bg-zinc-200 px-1 py-0.5 text-[11px] font-medium text-zinc-800">
                            {step.tool_name}
                          </code>
                          {step.status === 'success' ? (
                            <CheckCircle2 className="size-3 text-emerald-600" />
                          ) : (
                            <AlertCircle className="size-3 text-red-500" />
                          )}
                          {step.cached && (
                            <span className="rounded bg-amber-100 px-1 text-[10px] text-amber-700">缓存</span>
                          )}
                        </div>
                        <p className="mt-0.5 text-zinc-500">
                          参数：{step.params_summary || '—'}
                        </p>
                        <p className="text-zinc-500">
                          结果：{step.result_summary}
                        </p>
                      </div>
                    </li>
                  ))}
                </ol>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
```

**注意：** `CheckCircle2`、`AlertCircle`、`ChevronRight` 已在当前文件顶部 import（`lucide-react`）。
`TraceSummary` 类型已在 Phase 4.2(a) 中从 `./api/docflow` 导入。

### 4.5 `startNewTask` 重置

`startNewTask()`（约第 343 行）需增加两行重置：

```typescript
function startNewTask() {
  setMessages([])
  setSources([])
  setToolTraces([])
  setConvId(undefined)
  setNotice('')
  setAnswerMode('standard')  // ← 新增：重置回答深度
}
```

> `setSendPhase('')` 在 Phase 5 中追加（Phase 4 期间 `sendPhase` 状态尚未声明）。

> `setMessages([])` 已清空所有消息（含 traceSummary），`setSources([])` 和 `setToolTraces([])` 保持证据面板同步。

### 4.6 Phase 4 验证方式

- 发送任意消息，助手回复下方出现 `已检索 2 个片段 · 调用 1 个工具 · 耗时 3.2s`。
- 点击该行，展开执行记录列表（工具名、参数摘要、状态图标、缓存标记）。
- 再次点击折叠。
- 右侧证据面板仍正常显示完整 Sources 和 Tool traces。
- 多条消息各自独立折叠/展开，互不影响。

---

## Phase 5：阶段化生成状态

> 目标：发送过程中用户看到三阶段文案推进，而非单一 "正在检索和生成"。
> 依赖：无（纯前端改动）。

### 5.1 增加生成阶段状态

**文件：** `frontend/src/App.tsx`

**(a) 加状态（约第 90 行）：**

```typescript
const [sendPhase, setSendPhase] = useState<string>('')
```

> **同步追加到 `startNewTask`：** 声明 `sendPhase` 后，在 `startNewTask()` 中追加 `setSendPhase('')` 以在新建任务时清空阶段状态（与 Phase 4.5 中的 `setAnswerMode` 并列）。

**(b) 修改 `handleChatSubmit`（约第 305-335 行）：**

**现状：**
```typescript
setIsSending(true)
setNotice('')

try {
  const response: ChatResponse = await chatWithDocument({...})
  ...
} catch (error) {
  ...
} finally {
  setIsSending(false)
}
```

**改为：**
```typescript
setIsSending(true)
setNotice('')
setSendPhase('检索')

// 阶段推进：1.5s → 整理证据，3.5s → 生成回答
const phaseTimer1 = setTimeout(() => setSendPhase('整理证据'), 1500)
const phaseTimer2 = setTimeout(() => setSendPhase('生成'), 3500)

try {
  const response: ChatResponse = await chatWithDocument({...})
  ...
} catch (error) {
  ...
} finally {
  clearTimeout(phaseTimer1)
  clearTimeout(phaseTimer2)
  setIsSending(false)
  setSendPhase('')
}
```

**(c) 修改 loading 展示（约第 554 行）：**

**现状：**
```tsx
{isSending ? (
  <div className="flex items-center gap-2 text-sm text-zinc-500">
    <Loader2 className="size-4 animate-spin" />
    正在检索和生成
  </div>
) : null}
```

**改为：**
```tsx
{isSending ? (
  <div className="flex items-center gap-2 text-sm text-zinc-500">
    <Loader2 className="size-4 animate-spin" />
    {sendPhase === '检索' && '正在检索文档…'}
    {sendPhase === '整理证据' && '正在整理证据…'}
    {sendPhase === '生成' && '正在生成回答…'}
    {!sendPhase && '正在检索和生成'}
  </div>
) : null}
```

### 5.2 后续升级到真实 SSE（可选）

当前 `/chat/stream` SSE 端点已返回 `progress` 事件（stage: routing/executing/reviewing）。后续如需实时阶段推进：

1. 前端 `chatWithDocument` 改用 `EventSource` 或 `fetch` + `ReadableStream` 消费 `/documents/chat/stream`。
2. 将 SSE `progress` 事件的 stage 映射为 `'检索' | '整理证据' | '生成'`。
3. 收到 `done` 事件时展示最终回答和 trace_summary。
4. **注意：** 当前 SSE `done` 事件（`api/main.py:595`）不返回 `sources`、`tool_traces`、`trace_summary`，切换到 SSE 时需同步扩展 `done` 事件 payload，或前端额外调一次 `/documents/chat` 的返回结构来获取 trace 信息。

此项不在 Phase 5 必做范围内，标记为后续增强。

### 5.3 Phase 5 验证方式

- 发送消息后，loading 行首先显示 `正在检索文档…`。
- 约 1.5 秒后自动切换为 `正在整理证据…`。
- 约 3.5 秒后自动切换为 `正在生成回答…`。
- 回答返回后 loading 消失，阶段状态重置。
- 快速响应（<1.5s）时用户只看到第一阶段；1.5~3.5s 响应时看到前两阶段；均不产生误导。

---

## 文件变更清单

| 文件 | Phase | 变更类型 |
|---|---|---|
| `api/main.py` | 1, 3 | 加字段、加函数、改响应（注意 P1→P3 串行） |
| `agents/agent_orchestrator.py` | 1 | 加字段、改 `_call_llm`、加 `_build_system_prompt` |
| `agents/base.py` | 1 | 同步修改 `Request` 和 `_call_llm`（保持 `tools` 参数） |
| `frontend/src/api/docflow.ts` | 2, 4 | 加类型、加参数 |
| `frontend/src/App.tsx` | 2, 4, 5 | 加状态、加控件、改气泡、改 loading |

---

## 验收检查清单

全部 Phase 完成后逐项核对：

- [ ] 输入区有 `简短 | 标准 | 详细` 三段切换按钮，默认 `标准`
- [ ] 简短模式回答 ≤ 5 条核心结论，长度明显短于标准
- [ ] 详细模式回答含证据展开、局限说明、下一步建议
- [ ] Swagger `/documents/chat` 接受 `answer_mode` 参数
- [ ] 后端响应包含 `trace_summary` 字段
- [ ] 每条助手消息下方有 `已检索 X 个片段 · 调用 Y 个工具 · 耗时 Zs` 摘要行
- [ ] 点击摘要行展开执行记录：工具名、参数摘要、状态、缓存标记
- [ ] 再次点击折叠，多条消息独立控制
- [ ] 右侧证据面板保留完整 `Sources` 和 `Tool traces`
- [ ] 发送过程中 loading 文案分阶段推进
- [ ] 不展示 API key、系统 prompt、完整路径等敏感信息
- [ ] `npm run build` 通过
- [ ] `npm run lint` 通过
- [ ] 后端无新增异常日志
