# DocFlow 上下文压缩管线升级 — 执行计划

日期：2026-06-12（最后更新：核心闭环已完成，后端 672 条测试通过）

> 对照 `../requirements/CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md`。
> 本计划只描述实现路径，不再照搬 learn-claude-code s08 的 Anthropic 消息格式。
> 当前状态：Phase A0/A1/A2、Phase B1/B2/B3 和 Phase C1 已落地；Phase A3 的容量治理和完整 smoke gate 仍作为生产增强项。

---

## 实施状态

已完成：

- `core/tool_result_store.py`：工具结果统一序列化、持久化、ref metadata、分页读回、trace 瘦身和安全截断。
- `api/main.py` / `mcp/tool_manifest.py` / `mcp/tool_manager.py`：注册 `read_tool_result`，加入 manifest、Agent 白名单和并发安全集合。
- `agents/base.py`：ReAct 工具 observation 改用共享 formatter；context length reactive retry 有明确预算；`compact` 控制工具特殊处理。
- `agents/context_compactor.py`：原子 span、消息合法性校验、`snip_compact()`、`tool_result_budget()`、transcript、`compact_history()` 和 micro 占位策略。
- 测试：`tests/test_tool_result_store.py`、`tests/test_context_compactor.py`、`tests/test_react_loop.py`、`tests/test_hook_and_permission_alignment.py` 已覆盖核心行为。

仍保留为后续生产增强：

- `TOOL_RESULT_MAX_TOTAL_MB` 容量水位清理。
- transcript 目录按 TTL/最大数量自动清理。
- 开启 `REACT_LOOP_ENABLED=1`、`TOOL_RESULT_PERSIST_ENABLED=1`、`CONTEXT_COMPACTION_PIPELINE_ENABLED=1`、`REACT_COMPACT_TOOL_ENABLED=1` 的真实端到端 smoke gate。

本轮验证：

```powershell
python -m pytest tests/test_context_compactor.py tests/test_tool_result_store.py tests/test_react_loop.py
# 39 passed

python -m pytest
# 672 passed

cd frontend
npm test
# 33 passed
```

## 0. 必须先固定的代码事实

当前 DocFlow 的真实链路决定了本计划不能从 `ContextCompactor.tool_result_budget()` 直接开始：

1. `agents/base.py::_format_tool_result()` 会先把 `ToolResult.data` JSON 化，并在超过 2000 字符时截断。
2. `mcp/tool_manager.py::safe_tool_result()` 已经存在并有测试，且被 `agents/subagent.py` 局部使用；但没有接入主 `MCPToolManager.call()` / `BaseAgent` ReAct observation formatter。
3. 工具暴露路径是 `MCPToolManager.register(Tool(...))` -> `Tool.to_function_definition()`，最终导出 OpenAI function-calling 格式。
4. `read_document` 只读取 `DOCFLOW_OUTPUT_DIR`，且默认最多读取 100KB；不能把它作为大工具结果的读回机制。
5. 压缩后的消息必须满足 OpenAI function-calling 序列合法性：不能有孤立 `role="tool"`，也不能保留半个 `assistant(tool_calls)` span。

因此，本次实施顺序必须是：

```text
Phase A0  先修工具结果进入 messages 前的持久化、读回和 trace 瘦身
Phase A1  再做原子 span / 消息合法性 / snip
Phase A2  集成窗口管线：budget fallback -> snip -> micro -> summary
Phase A3  上线治理：开关、TTL、容量、观测、回滚
Phase B   transcript、reactive retry、主动 compact
Phase C   micro 策略细化和清理
```

---

## 1. 总览

```text
Phase A (P0 - 可运行核心)
  A0  工具结果持久化 + read_tool_result 读回闭环 + trace/API 瘦身
  A1  原子 span、消息合法性校验、snip_compact
  A2  重构 compact_message_window 执行顺序
  A3  上线治理：feature flags、清理、指标、smoke gate

Phase B (P1 - 恢复与控制)
  B1  transcript 存档
  B2  reactive_compact retry budget + ContextLengthExceededError
  B3  主动 compact 控制工具

Phase C (P2 - 对齐优化)
  C1  micro_compact 改为旧结果占位，并保留 persisted ref
  C2  回归测试、文档和 tracker 同步
```

依赖关系：

```text
A0 -> A1 -> A2
A0 -> A3
A2 -> A3
A2 -> B1
A2 -> B2
A1 + B1 -> B3
A0 + A2 -> C1
```

---

## 2. Phase A0 — 工具结果持久化和读回闭环

对应需求：R-CC00

目标：大工具结果在进入 `role="tool"` 消息前完成持久化。`ContextCompactor` 只做兜底，不再承担主路径落盘。

### 2.1 新增工具结果存储模块

建议新增文件：`core/tool_result_store.py`

职责：

- 提供统一序列化函数：`str` 结果保留原文，非字符串使用 `json.dumps(..., ensure_ascii=False, default=str)`；持久化正文、预览、hash、bytes/chars 统计和 trace metadata 必须来自同一份规范化文本。
- 生成稳定且不可猜测的 ref，例如 `tool_result://{request_id}/{tool_call_id}/{random_id}`。
- 将完整结果写入已忽略且不属于 `DOCFLOW_OUTPUT_DIR` 的运行时目录，默认 `data/tool_results/`。`data/` 已被 `.gitignore` 忽略；如果改用其他目录，必须同步 `.gitignore`，并确认普通文件工具不可访问。
- 保存 JSON metadata：`ref`、`tool_name`、`tool_call_id`、`request_id`、`user_id`、`conv_id`、`session_key`、`size_chars`、`size_bytes`、`content_sha256`、`created_at`、`path`。
- 提供分页读取：`read(ref, offset=0, limit=6000)`。
- 复用 `content_sha256` 做去重，避免缓存命中或重复工具结果造成磁盘膨胀。
- 拒绝非本模块生成的 ref，避免任意文件读取。
- 对外返回只包含 ref 和 metadata，不返回绝对文件路径。

建议接口：

```python
@dataclass
class PersistedToolResult:
    ref: str
    path: Path
    size_chars: int
    size_bytes: int
    content_sha256: str
    preview: str

def normalize_tool_result_text(data: Any) -> str: ...

def persist_tool_result(
    text: str,
    *,
    tool_name: str,
    tool_call_id: str,
    request_id: str,
    user_id: str,
    conv_id: str,
    session_key: str = "",
    preview_chars: int,
) -> PersistedToolResult: ...

def read_tool_result_ref(
    ref: str,
    *,
    offset: int = 0,
    limit: int = 6000,
    user_id: str = "",
    conv_id: str = "",
    session_key: str = "",
) -> dict: ...

def format_persisted_output(item: PersistedToolResult) -> str: ...
```

### 2.2 替换 ReAct observation formatter

文件：

- `core/tool_result_store.py`
- `agents/base.py`
- `agents/react_executor.py`

共享 formatter 放在 `core/tool_result_store.py` 或等价低层模块。`BaseAgent._format_tool_observation()` 只作为薄 wrapper，保留现有 `_format_tool_result()` 作为测试兼容 wrapper：（注：`ReActToolExecutor` 已于 2026-06-27 移除，formatter 只需覆盖 `BaseAgent._handle_react()` 内的 call site）

```python
@dataclass
class FormattedToolObservation:
    content: str
    trace_data: Any
    persisted: bool = False
    ref: str = ""

def format_tool_observation(
    result: Any,
    *,
    tool_name: str,
    tool_call_id: str,
    request_context: dict,
) -> FormattedToolObservation:
    ...
```

实现规则：

- 失败结果保持短错误文本，`trace_data` 只记录短错误 metadata。
- 小结果保留规范化文本，不超过 `MAX_TOOL_RESULT_CHARS`；`trace_data` 可以保留原结构，但需要受 `TRACE_RESULT_MAX_CHARS` 或等价限制保护。
- 大结果调用 `persist_tool_result()`，返回 `<persisted-output>` 标记。
- 大结果的 `trace_data` 必须替换为 `{persisted: true, ref, tool_name, size_chars, size_bytes, content_sha256}`，不能继续保留完整 `result.data`。
- 不再先做 2000 字符硬截断；2000 只作为 preview 默认值。
- 如果工具名是 `read_tool_result`，handler 必须先把 `limit` clamp 到 `min(READ_TOOL_RESULT_MAX_CHARS, MAX_TOOL_RESULT_CHARS)`，默认 limit 使用 `min(READ_TOOL_RESULT_DEFAULT_CHARS, MAX_TOOL_RESULT_CHARS)`；formatter 还必须把该工具列入不递归持久化名单，确保读回内容不会再次触发 `<persisted-output>`。
- 三处 ReAct 工具执行 call site 都改用共享 formatter（可经 `BaseAgent._format_tool_observation()` 薄 wrapper）：
  - `load_skill` 规划屏障路径。
  - 串行工具路径。
  - 并发工具路径。
- call site 必须使用 `formatted.content` 写入 `messages[]`，使用 `formatted.trace_data` 写入 `ToolTrace.result_data`。（注：`ReActToolExecutor` 已移除，仅 `BaseAgent._handle_react()` 内的 ReAct 路径需要覆盖）

`<persisted-output>` 最少包含：

```text
<persisted-output ref="tool_result://..." tool="doc_search" chars="..." bytes="...">
Full output persisted. Use read_tool_result(ref="...", offset=0, limit=6000) to read it in chunks.
Preview:
...
</persisted-output>
```

### 2.3 处理现有 safe_tool_result()

文件：

- `mcp/tool_manager.py`
- `agents/subagent.py`
- `tests/test_tool_result_overflow.py`
- `tests/test_subagent.py`

当前 `safe_tool_result()` 已被 Subagent 使用，不能简单删除或改变为父请求可见 scratchpad 写入。二选一：

- 迁移到 `core/tool_result_store.py` 并让旧函数委托新实现，保留 Subagent 隔离语义和测试兼容。
- 或保留旧函数为 Subagent-only 兼容路径，但在注释和测试名中明确它不保护主 ReAct 链路，主链路改测共享 formatter 与 `core/tool_result_store.py`。

推荐第一种，风险小；如果短期保留 scratchpad 兼容，必须防止子 Agent 的大结果写入父请求 scratchpad。

### 2.4 新增 read_tool_result 工具

文件：

- `api/main.py`
- `mcp/tool_manifest.py`
- `mcp/tool_manager.py`
- `tests/test_tool_result_store.py` 或 `tests/test_tool_result_overflow.py`

注册时机：

- 不依赖 `FILE_TOOLS_ENABLED`。
- 只要 ReAct 工具系统启用，就应该可见；否则模型拿到 persisted ref 后无法读回。
- 必须在 `api/main.py` 最终 `_orchestrator.inject_tool_manager(_tool_manager)` 之前注册，否则已注入 Agent 的工具列表不会包含该工具。

工具定义：

```python
Tool(
    name="read_tool_result",
    description="Read a previously persisted tool result by ref with pagination.",
    category="system",
    handler=...,
    schema={
        "type": "object",
        "properties": {
            "ref": {"type": "string"},
            "offset": {"type": "integer"},
            "limit": {"type": "integer"},
        },
        "required": ["ref"],
    },
)
```

白名单：

- `general`
- `technical`
- `review`

Manifest：

- read-only
- low risk
- no approval
- webchat allowed

Handler 规则：

- 从 `context["_tool_context"]` / Request 上读取当前 `user_id`、`conv_id`、`session_key`。
- 调用 `read_tool_result_ref()` 时传入这些字段，`user_id` / `conv_id` 不匹配时返回权限错误；如果 ref metadata 或当前请求任一侧带有非空 `session_key`，也必须要求 `session_key` 精确匹配。
- `limit` 默认 `min(READ_TOOL_RESULT_DEFAULT_CHARS, MAX_TOOL_RESULT_CHARS)`，最大不超过 `min(READ_TOOL_RESULT_MAX_CHARS, MAX_TOOL_RESULT_CHARS)`。
- 返回 `{success, ref, offset, limit, next_offset, content, truncated, size_chars}`，便于模型继续分页读取。
- 不返回绝对 path。

还需同步：

- `mcp/tool_manager.py::_AGENT_TOOL_WHITELIST` 加入 `read_tool_result`。
- `agents/base.py::CONCURRENCY_SAFE_TOOLS` 加入 `read_tool_result`。
- `mcp/tool_manifest.py::DEFAULT_TOOL_MANIFESTS` 加入 `read_tool_result`，设置为 read-only、low risk、no approval、webchat allowed、gateway exposed。
- `agents/react_executor.py` 的 evidence/context 抽取逻辑识别 `{persisted: true, ref: ...}` metadata：不要把它当作空文档证据；需要上下文时使用 observation 中的预览。
- `api/main.py::_count_result_items()` 对 `{persisted: true}` metadata 返回 0 或 `item_count`，不要误报命中。

测试：

- 大结果落盘后可通过 ref 读回。
- `offset`/`limit` 正常分页。
- 非法 ref 被拒绝。
- 跨用户、跨 conv、跨 session 的 ref 被拒绝。
- 路径穿越 ref 被拒绝。
- ReAct trace 中只出现 ref metadata，不出现完整大结果。
- `read_tool_result(limit=50000)` 会被 clamp，不会再次产生 `<persisted-output>`。
- sources / trace_summary 不出现空标题、空 chunk 的 persisted metadata 假证据。

---

## 3. Phase A1 — 原子 span、合法性校验、snip_compact

对应需求：R-CC01

目标：所有消息裁剪都以合法 span 为单位，避免 function-calling 消息损坏。

### 3.1 新增 span 和校验 helper

文件：`agents/context_compactor.py`

建议 helper：

```python
def _assistant_tool_call_ids(msg: dict) -> list[str]: ...

def _build_atomic_spans(messages: list[dict]) -> list[tuple[int, int]]:
    """Return half-open spans [start, end)."""

def _validate_function_call_sequence(messages: list[dict]) -> tuple[bool, str]: ...
```

span 规则：

- 普通 `user` / 纯文本 `assistant`：单消息 span。
- `assistant(tool_calls)`：与其后连续、且 `tool_call_id` 属于该 assistant 的所有 `tool` 消息组成一个 span。
- 如果发现缺失 tool result，校验返回 false；压缩层不应继续制造更坏的消息，应该记录 warning 并保守保留相关 span。

### 3.2 实现 snip_compact()

文件：`agents/context_compactor.py`

关键规则：

- 默认 `max_messages=50`。
- 插入 placeholder 也计入 max，所以不能使用 head 3 + tail 47 + placeholder。
- 推荐默认：head 最多 3 条消息，tail 尽可能多；正常情况下最终 `len(result) <= max_messages`。
- 如果单个必须保留的 atomic span 自己就超过 `max_messages`，不要拆 span；返回合法但 over-budget 的结果，并在 `CompactEvent.detail` 中记录原因，交给 budget/micro/summary 后续阶段继续压缩。
- 裁剪只在 span 边界发生。
- placeholder 使用普通 `role="user"`：

```python
{"role": "user", "content": "[已压缩中间 N 条历史消息；当前任务关键信息保留在后续上下文中]"}
```

### 3.3 测试

新增或扩展：`tests/test_context_compactor.py`

必须覆盖：

- `test_validate_function_call_sequence_ok`
- `test_validate_rejects_orphan_tool`
- `test_validate_rejects_missing_tool_result`
- `test_snip_keeps_total_under_max_messages`
- `test_snip_does_not_split_multi_tool_span`
- `test_snip_exact_threshold_no_change`
- `test_snip_single_span_larger_than_limit_preserves_legality`
- `test_snip_invalid_existing_sequence_fails_safe`

---

## 4. Phase A2 — 重构 compact_message_window

对应需求：R-CC02、R-CC05

目标：统一每轮 LLM 调用前的窗口压缩顺序。

### 4.1 扩展 CompactEvent

文件：`agents/context_compactor.py`

当前 `CompactEvent(level, before_count, after_count, omitted_count)` 容易混用“消息数”和“字符数”。改为：

```python
@dataclass
class CompactEvent:
    stage: str
    before_messages: int
    after_messages: int
    before_chars: int = 0
    after_chars: int = 0
    omitted_count: int = 0
    detail: str = ""
```

如需兼容旧日志，可保留 `level` property：

```python
@property
def level(self) -> str:
    return self.stage
```

### 4.2 实现 window-level budget fallback

文件：`agents/context_compactor.py`

该方法是兜底，不是主路径：

- 接收 `request_context`，至少包含 `request_id`、`user_id`、`conv_id`，并在可用时包含 `session_key`。缺少权限上下文时不能生成 persisted ref，只记录 warning 并留给 micro/summary 处理。
- 扫描全部 `role="tool"` 消息。
- 跳过已包含 `<persisted-output` 的消息。
- 使用与 A0 相同的 `persist_tool_result()`。
- 对历史消息如果只有 `tool_call_id` 而没有工具名，`tool_name` 记为 `unknown_tool`；如果连 `tool_call_id` 都缺失，只能生成内部 synthetic id 用于 metadata，但在缺少 `user_id` / `conv_id` 时仍不得生成可读回 ref。
- `TOOL_RESULT_BUDGET_BYTES` 真正按 UTF-8 bytes 计算；如果想按字符数，变量名改成 `TOOL_RESULT_BUDGET_CHARS`。
- 多条累计超限时，按大小降序持久化，直到低于预算或没有可处理项。

### 4.3 compact_message_window 执行顺序

文件：`agents/context_compactor.py`

推荐签名：

```python
async def compact_message_window(
    self,
    messages: list[dict],
    *,
    request_context: dict | None = None,
    summary_target_messages: int = 12,
    snip_max_messages: int = 50,
    token_threshold: int | None = None,
) -> list[CompactEvent]:
    ...
```

兼容策略：

- 可以暂时保留旧参数名 `max_messages`，但文档和内部变量必须明确它是 `summary_target_messages`，不是每轮强制窗口上限。
- 当前 `_manage_message_window(messages, max_messages=6)` 的旧行为不再作为目标行为；相关测试需要更新。

执行顺序：

```text
1. tool_result_budget()      # 兜底持久化，0 API
2. snip_compact()            # span 级消息数量裁剪，0 API
3. _micro_compact_tool_results()  # 旧结果占位，0 API
4. threshold check           # token/char 估算
5. _summary_compact()        # 仍超阈值才调用 LLM
6. validate sequence in tests / debug logs
```

`_summary_compact()` 也必须使用 A1 的 atomic spans 选择保留头尾，不能继续用裸 `messages[:keep_head] + messages[-keep_tail:]` 切片。

默认阈值：

- `COMPACT_TOKEN_THRESHOLD=50000`
- 如果 `req.model_config` 或模型 registry 能提供 context window，优先按 `context_window - output_budget - safety_margin` 得出阈值；无模型配置时才使用 `COMPACT_TOKEN_THRESHOLD=50000`。
- token 估算可先用 `chars // 4`，但事件日志应同时记录 chars，便于排查中文场景误差。

### 4.4 更新 BaseAgent 调用方

文件：`agents/base.py`

`_manage_message_window()` 保持薄封装：

```python
async def _manage_message_window(
    self,
    messages: list[dict],
    *,
    req: Request | None = None,
    summary_target_messages: int = 12,
) -> None:
    request_context = self._tool_context_for_request(req) if req is not None else None
    compactor = ContextCompactor(client=self._client, model=self._model)
    events = await compactor.compact_message_window(
        messages,
        request_context=request_context,
        summary_target_messages=summary_target_messages,
        snip_max_messages=int(os.getenv("REACT_SNIP_MAX_MESSAGES", "50")),
    )
```

`_handle_react()` 中调用：

```python
await self._manage_message_window(messages, req=req, summary_target_messages=12)
```

注意：

- 不再每超过 6 条就摘要。
- 如果为了兼容外部调用保留 `max_messages` 参数，函数注释必须说明它已不代表硬窗口大小。
- `_manage_message_window()` 签名需要接收可选 `req: Request | None`；`_handle_react()` 必须传入当前 `req`。测试中没有 req 时应验证 budget fallback 不生成无归属 ref。

### 4.5 测试调整

更新现有测试：

- `tests/test_react_loop.py::TestManageMessageWindow::test_truncation_when_over_limit` 不能再假设 8 条消息会触发摘要。
- 新测试应构造超过 `snip_max_messages` 或超过 token threshold 的场景。
- 所有压缩后消息都调用 `_validate_function_call_sequence()`。
- summary 压缩测试必须覆盖“摘要前后都不拆散 tool_call span”。

---

## 5. Phase A3 — 上线治理、清理和回滚

对应需求：R-CC08

目标：让压缩能力可灰度、可观测、可清理、可回滚。

### 5.1 Feature flags

文件：

- `.env.example`
- `agents/base.py`
- `agents/context_compactor.py`
- `core/tool_result_store.py`

新增或确认：

```text
TOOL_RESULT_PERSIST_ENABLED=0
CONTEXT_COMPACTION_PIPELINE_ENABLED=0
REACT_COMPACT_TOOL_ENABLED=0
MAX_TOOL_RESULT_CHARS=8000
TOOL_RESULT_PREVIEW_CHARS=2000
READ_TOOL_RESULT_DEFAULT_CHARS=6000
READ_TOOL_RESULT_MAX_CHARS=8000
TRACE_RESULT_MAX_CHARS=8000
TOOL_RESULT_TTL_HOURS=72
TOOL_RESULT_MAX_TOTAL_MB=512
TRANSCRIPT_TTL_DAYS=7
TRANSCRIPT_MAX_FILES=5000
MAX_REACTIVE_RETRIES=1
```

上线策略：

- 第一阶段仅开启 `TOOL_RESULT_PERSIST_ENABLED=1`，验证大结果持久化和读回。
- 第二阶段开启 `CONTEXT_COMPACTION_PIPELINE_ENABLED=1`，启用 snip/micro/summary 新管线。
- 第三阶段开启 `REACT_COMPACT_TOOL_ENABLED=1`，让模型主动 compact。
- 任一阶段异常时可以单独关闭对应能力，不影响基础聊天和工具调用。
- Feature flag 只能关闭对应增强功能；消息合法性校验、权限边界校验、API trace 不暴露本机绝对路径这类安全不变量不允许被关闭。

### 5.2 清理策略

文件：`core/tool_result_store.py`

实现：

- 写入前或应用启动时执行轻量 cleanup。
- 按 metadata `created_at` 清理超过 `TOOL_RESULT_TTL_HOURS` 的文件。
- 如果总目录大小超过 `TOOL_RESULT_MAX_TOTAL_MB`，按创建时间从旧到新删除，直到低于 80% 水位。
- cleanup 不能删除当前请求刚写入的 ref。
- transcript 目录按 `TRANSCRIPT_TTL_DAYS` 或 `TRANSCRIPT_MAX_FILES` 清理。

测试：

- 过期文件被清理。
- 未过期文件保留。
- 容量超过上限时先删旧文件。
- metadata 缺失或损坏时保守跳过或只清理孤立临时文件，并记录 warning。

### 5.3 原子写入和并发

实现规则：

- 先写 `{filename}.tmp`，flush 后 rename 到最终路径。
- metadata 和内容文件要么都可读，要么读回返回明确错误，不返回半文件。
- Windows 下使用 `Path.replace()`，避免并发读写看到部分内容。
- 同一 content hash 重复写入时复用已有内容文件，但 metadata 仍记录当前 request/conv 权限边界。

### 5.4 观测和日志

所有新增日志使用结构化 key，至少包含：

```text
tool_result.persisted ref=... tool=... chars=... bytes=... request_id=...
tool_result.read ref=... offset=... limit=... allowed=...
tool_result.read_denied ref=... reason=...
context.compact stage=... before_messages=... after_messages=... before_chars=... after_chars=...
context.reactive_retry attempt=... max=...
context.transcript_saved path=... messages=... reason=...
```

日志不得输出完整工具结果正文、transcript 正文或本机绝对 path。

### 5.5 上线 smoke gate

实现完成后，除单元测试外必须做一次本地 smoke：

```text
REACT_LOOP_ENABLED=1
TOOL_RESULT_PERSIST_ENABLED=1
CONTEXT_COMPACTION_PIPELINE_ENABLED=1
REACT_COMPACT_TOOL_ENABLED=1
```

手工或自动构造：

1. 一个返回超过 `MAX_TOOL_RESULT_CHARS` 的 fake/read-only 工具。
2. 模型或 fake client 先看到 `<persisted-output>`。
3. 再调用 `read_tool_result` 分页读回。
4. 触发超过 `snip_max_messages` 的长消息窗口。
5. 触发一次主动 `compact`。

通过标准：

- 无 OpenAI/DeepSeek function-calling 消息格式错误。
- API 响应和 trace 不包含完整大结果。
- `data/tool_results/` 有文件且可清理。
- 关闭任一 feature flag 后系统能退回旧路径或安全预览路径。

---

## 6. Phase B1 — transcript 存档

对应需求：R-CC03

文件：`agents/context_compactor.py`

新增：

```python
def _write_transcript(self, messages: list[dict], *, reason: str = "") -> Path | None:
    ...
```

规则：

- 目录：`logs/transcripts/`。
- 文件名：`transcript_{time_ns}_{short_uuid}.jsonl`，避免同秒覆盖。
- 写入完整原始 messages，必须在修改 messages 前调用。
- 失败只 warning，不抛异常。

接入点：

- `_summary_compact()` 开头。
- `reactive_compact()` 开头。
- `compact_history()` 开头。

测试：

- monkeypatch 日志目录到 tmp_path。
- 验证每行是合法 JSON。
- 验证写失败不影响压缩。

---

## 7. Phase B2 — reactive_compact retry budget

对应需求：R-CC06

文件：

- `agents/context_compactor.py`
- `agents/base.py`

### 7.1 新增异常

```python
class ContextLengthExceededError(Exception):
    ...
```

异常消息包含：

- message count
- estimated chars/tokens
- reactive attempts
- last compaction event

### 7.2 retry 作用域

当前 `_call_llm_with_tools()` 内已有 `prompt_compacted`，但语义不够明确。改为：

```python
reactive_retries = 0
max_reactive_retries = int(os.getenv("MAX_REACTIVE_RETRIES", "1"))
```

在捕获 context-length 错误时：

1. 如果 `reactive_retries >= max_reactive_retries`，抛 `ContextLengthExceededError`。
2. 否则调用 `reactive_compact()`，`reactive_retries += 1`，继续 retry。

如果要避免整个 ReAct request 多步反复触发，可在 `Request` 或 `BaseAgent` 本轮局部状态中累计 request-level retries。第一阶段至少保证单次 `_call_llm_with_tools()` 不会重复恢复。

`_handle_react_with_fallback()` 当前会捕获所有 `Exception` 并降级到 `_handle_direct()`；实现 B2 时必须特殊处理 `ContextLengthExceededError`，不能把它吞掉后继续直连 LLM。可选策略：

- 让 `ContextLengthExceededError` 透出到 API 层，由 API 返回明确失败。
- 或在 `_handle_react_with_fallback()` 中返回 `success=False` 的 `AgentResponse`，`error` 保留异常详情。

无论采用哪种策略，都不能静默生成一个缺少工具上下文的回答。

### 7.3 reactive_compact 本身

`reactive_compact()` 仍是 0 API 应急裁剪，但必须：

- 先写 transcript。
- 以 span 为单位保留头尾，不能裸切。
- 压缩后通过合法性校验。

测试：

- 第一次 context-length 触发 reactive 并重试。
- 第二次仍 context-length 时抛 `ContextLengthExceededError`。
- `_handle_react_with_fallback()` 不会把 `ContextLengthExceededError` 静默降级成 direct LLM 回答。
- 非 context-length 异常原样抛出。

---

## 8. Phase B3 — 主动 compact 控制工具

对应需求：R-CC04

目标：模型可主动请求压缩，但该请求不能走普通 ToolManager。

### 8.1 工具定义

文件：`agents/base.py`

在 `_tools_for_request()` 返回值中追加 OpenAI function-calling 格式定义：

```python
{
    "type": "function",
    "function": {
        "name": "compact",
        "description": "Summarize and compact the conversation history when context is getting long.",
        "parameters": {
            "type": "object",
            "properties": {
                "focus": {
                    "type": "string",
                    "description": "Optional topic or goal to preserve during compaction."
                }
            },
            "required": []
        }
    }
}
```

建议加开关：

- `REACT_COMPACT_TOOL_ENABLED=1`

### 8.2 特殊处理流程

文件：`agents/base.py::_handle_react()`

在追加 assistant message 之前检测 `compact`：

```text
if any tool_call.name == "compact":
  1. 只保留第一个 compact tool_call；忽略同轮其他 tool_call，让下一轮重新规划。
  2. append assistant message with only compact tool_call
  3. append role="tool" result for that compact call
  4. await compactor.compact_history(messages, focus=...)
  5. continue next ReAct step
```

这样不会出现 assistant 声明多个 tool_call、但只返回一个 tool result 的非法序列。

### 8.3 compact_history()

文件：`agents/context_compactor.py`

新增：

```python
async def compact_history(
    self,
    messages: list[dict],
    *,
    focus: str = "",
    summary_target_messages: int = 1,
) -> None:
    ...
```

规则：

- 先 `_write_transcript(reason="active_compact")`。
- 优先调用 LLM 生成结构化摘要。
- 无 client 或 LLM 失败时，降级为本地摘要：保留用户目标、最近工具名、persisted refs、最近几条消息摘要。
- 最终替换为一条普通 `user` 消息：

```text
[Conversation compacted]
Goal:
...
Important findings:
...
Persisted outputs:
...
Remaining work:
...
Constraints:
...
```

测试：

- `compact` 出现在 tools 列表。
- compact 不调用 `MCPToolManager.call()`。
- compact 与其他工具同轮返回时，只处理 compact。
- compact 后下一轮传给 LLM 的消息合法。

---

## 9. Phase C1 — micro_compact 占位策略

对应需求：R-CC07

文件：`agents/context_compactor.py`

规则：

- `MICRO_COMPACT_KEEP_RECENT=3`。
- 收集所有 `role="tool"` 消息。
- 最近 N 条保持不变。
- 更旧的普通 tool 消息替换为占位。
- 更旧的 persisted-output 消息必须保留 ref，可压缩预览：

```text
<persisted-output ref="..." tool="..." chars="..." bytes="...">
Preview compacted. Use read_tool_result(ref="...") if needed.
</persisted-output>
```

兼容：

- 如果设置了旧变量 `TOOL_RESULT_MICRO_COMPACT_CHARS` 且未设置 `MICRO_COMPACT_KEEP_RECENT`，记录 deprecation warning。
- 不再用头尾截断作为主策略。

测试：

- 只保留最近 N 条完整 tool。
- 旧普通 tool 替换为占位。
- 旧 persisted-output 保留 ref。
- deprecated 环境变量 warning。

---

## 10. Phase C2 — 回归验证和文档同步

### 10.1 必跑测试

建议新增/更新：

```text
tests/test_tool_result_store.py
tests/test_tool_result_overflow.py
tests/test_context_compactor.py
tests/test_react_loop.py
tests/test_subagent.py
tests/test_agent_toolchain_foundation.py
```

最小命令：

```powershell
pytest tests/test_tool_result_overflow.py tests/test_context_compactor.py tests/test_react_loop.py tests/test_subagent.py
```

如果改了工具注册和 manifest：

```powershell
pytest tests/test_agent_toolchain_foundation.py tests/test_openclaw_action_governance.py
```

### 10.2 必查行为

- `REACT_LOOP_ENABLED=1` 时，大 `doc_search` 结果不直接进入 messages。
- `ToolTrace.result_data`、`trace_summary` 和 sources 不携带完整大结果或 persisted metadata 假证据。
- persisted ref 可以用 `read_tool_result` 分页读回。
- 压缩后消息序列通过合法性校验。
- `_manage_message_window()` 不再因 8 条消息就做 LLM 摘要。
- `prompt_too_long` 第二次失败会抛明确异常。
- `compact` 控制工具不会进入普通并发工具批次。

### 10.3 文档同步

完成实现后同步：

- `doc/README.md`
- `doc/IMPLEMENTATION_TRACKER.md`
- `doc/trackers/CONTEXT_COMPACTION_UPGRADE_TRACKER.md`
- `doc/PROJECT_ANALYSIS.md`
- `doc/PROJECT_CHANGELOG.md`

---

## 11. 文件变更清单

| 文件 | 阶段 | 操作 | 说明 |
|---|---|---|---|
| `core/tool_result_store.py` | A0 | 新增 | 持久化、ref、分页读回 |
| `agents/base.py` | A0/B2/B3 | 修改 | observation formatter、reactive retry、compact 控制工具 |
| `agents/subagent.py` | A0 | 修改 | `safe_tool_result()` 迁移/兼容，保持 Subagent 隔离 |
| `mcp/tool_manager.py` | A0 | 修改 | 处理或迁移现有 `safe_tool_result()` |
| `mcp/tool_manifest.py` | A0 | 修改 | `read_tool_result` manifest |
| `api/main.py` | A0 | 修改 | 注册 `read_tool_result` |
| `agents/context_compactor.py` | A1/A2/B1/B2/B3/C1 | 重度修改 | span、校验、管线、transcript、summary、micro |
| `agents/react_executor.py` | A0 | 修改 | persisted metadata 不生成空 evidence |
| `.env.example` | A3 | 修改 | feature flags、TTL、容量、阈值 |
| `tests/test_tool_result_store.py` | A0 | 新增 | ref 和分页读回 |
| `tests/test_tool_result_overflow.py` | A0 | 修改 | 旧 `safe_tool_result()` 兼容/迁移行为 |
| `tests/test_context_compactor.py` | A1/A2/C1 | 新增/扩展 | span、snip、budget、micro |
| `tests/test_react_loop.py` | A0/A2/B2/B3 | 修改 | 新窗口行为、formatter、compact 工具 |
| `tests/test_subagent.py` | A0 | 修改 | Subagent 大结果不泄漏父 scratchpad，迁移后仍隔离 |
| `tests/test_agent_toolchain_foundation.py` | A0/B3 | 修改 | 工具可见性和白名单 |

---

## 12. 与现有计划的关系

- 本计划替代原 `CONTEXT_MEMORY_PLAN.md` 中仅做 LLM 摘要的窗口压缩思路。
- 本计划吸收 RAG 升级中已有的工具结果溢出保护设计，但修正其“函数存在、未接入主链路”的问题。
- 本计划不实现多 Agent 独立上下文隔离；该部分归 `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md`。

---

## 13. 实施检查清单

提交前逐项确认：

- [x] 大工具结果在进入 `messages[]` 前已持久化。
- [x] `<persisted-output>` 中的 ref 可由 `read_tool_result` 读回。
- [x] 所有裁剪以原子 span 为单位。
- [x] snip 后正常情况总消息数 `<= max_messages`；单个 span 过大时必须保持消息合法并记录 over-budget。
- [x] micro 不删除 persisted ref。
- [x] summary/reactive/active compact 前都写 transcript。
- [x] reactive retry 超限抛 `ContextLengthExceededError`。
- [x] `compact` 是 BaseAgent 控制工具，不走普通 ToolManager。
- [x] 单元测试覆盖消息合法性。
- [x] 旧的 `max_messages=6` 激进摘要假设已从测试和注释中清理。
