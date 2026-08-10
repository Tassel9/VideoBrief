# DocFlow 上下文压缩管线升级 — 需求规格

日期：2026-06-12（最后更新：核心闭环已完成，后端 672 条测试通过）

> 文档定位：定义 DocFlow 上下文压缩管线的目标、边界、优先级和验收标准。
> 本文是对 `CONTEXT_MEMORY_REQUIREMENT.md` 中 R-CM03（上下文窗口截断策略）的深度升级。
> 实现步骤见 `../plans/CONTEXT_COMPACTION_UPGRADE_PLAN.md`。
> 当前口径：R-CC00~R-CC07 的代码闭环已落地；R-CC08 中 feature flags、TTL cleanup 基础和日志已落地，容量水位清理与完整 smoke gate 仍作为生产增强项保留。

---

## 0. 实施状态

| 编号 | 当前状态 | 已落地内容 | 剩余边界 |
|---|---|---|---|
| R-CC00 | 已完成 | `core/tool_result_store.py` 提供统一序列化、持久化 ref、`read_tool_result` 分页读回、trace 瘦身；`BaseAgent` 和 `ReActToolExecutor` 复用 formatter。 | 默认由 `TOOL_RESULT_PERSIST_ENABLED` 控制，生产开启需配合数据保留策略。 |
| R-CC01 | 已完成 | `ContextCompactor.snip_compact()` 按 OpenAI function-calling 原子 span 裁剪，并校验消息合法性。 | 单个 span 超预算时保守保留。 |
| R-CC02 | 已完成 | `tool_result_budget()` 可扫描历史 tool 消息并在有 request context 时持久化兜底。 | 缺少 request context 时不会生成可读回 ref。 |
| R-CC03 | 已完成 | `_write_transcript()` 已接入 summary、reactive、active compact。 | transcript 清理策略仍按后续生产治理推进。 |
| R-CC04 | 已完成 | `compact` 控制工具由 `BaseAgent` 特殊处理，不进入普通 ToolManager。 | 默认由 `REACT_COMPACT_TOOL_ENABLED` 控制。 |
| R-CC05 | 已完成 | `compact_message_window()` 顺序为 budget fallback → snip → micro → threshold check → summary。 | 管线默认由 `CONTEXT_COMPACTION_PIPELINE_ENABLED` 控制。 |
| R-CC06 | 已完成 | 新增 `ContextLengthExceededError`；context length 超限按 `MAX_REACTIVE_RETRIES` 恢复，耗尽后返回结构化失败。 | 端到端真实 provider smoke 仍建议在灰度环境执行。 |
| R-CC07 | 已完成 | `_micro_compact_tool_results()` 默认保留最近 3 条工具结果，并保留 persisted ref。 | `load_skill` 结果显式跳过微压缩，避免刚加载的 Skill 被替换。 |
| R-CC08 | 部分完成 | `.env.example` 提供 feature flags、阈值、TTL/容量配置；持久化写入采用临时文件 + rename；日志避免完整正文。 | `TOOL_RESULT_MAX_TOTAL_MB` 容量水位清理、transcript 数量/TTL 清理和完整端到端 smoke gate 仍需生产化补强。 |

验收测试：

```powershell
python -m pytest tests/test_context_compactor.py tests/test_tool_result_store.py tests/test_react_loop.py
# 39 passed

python -m pytest
# 672 passed

cd frontend
npm test
# 33 passed
```

## 1. 需求背景

### 1.1 对照分析结论

经与 learn-claude-code s08 Context Compact 章节对照分析，DocFlow 当前 `ContextCompactor`（`agents/context_compactor.py`）存在以下缺口。这里的“L1/L2/L3/L4”沿用 s08 的功能层级命名，不等于执行顺序。

| 维度 | s08 最佳实践 | DocFlow 现状 | 差距等级 |
|---|---|---|---|
| L1 消息数量裁剪（snip） | 消息超过阈值时保留头尾，并保护 tool_use/tool_result 配对 | ❌ 无独立 snip 层；当前 `_manage_message_window(max_messages=6)` 会直接委托摘要压缩 | 严重 |
| L2 旧结果占位（micro） | 只保留最近若干 tool_result，旧结果替换为明确占位 | ⚠️ 当前按单条 1600 字符截断，保留头尾片段，可能误导模型 | 高 |
| L3 大结果持久化（budget/persist） | 大 tool_result 先落盘，消息里仅保留引用和预览 | ⚠️ `safe_tool_result()` 已存在并有测试，且被 Subagent 局部使用；但主 ReAct 链路仍未接入，`BaseAgent._format_tool_result()` 会先截到 2000 字符，导致 compactor 层拿不到完整结果 | 严重 |
| L4 LLM 全量摘要 | 摘要前 archive transcript，再生成结构化摘要 | ⚠️ 有摘要压缩，但无 transcript 存档；摘要失败后无法恢复原始对话 | 高 |
| 应急压缩（reactive） | API 报 prompt/context too long 时触发，带明确重试预算和失败异常 | ⚠️ 当前单次 `_call_llm_with_tools()` 有 `prompt_compacted` 防重复，但没有 request/step 级明确预算和错误类型 | 中 |
| 主动 compact 控制工具 | 模型可主动触发压缩 | ❌ 无控制工具；普通 MCP 工具路径也无法直接访问 ReAct `messages` | 高 |
| 消息合法性 | 任意压缩后仍满足 OpenAI function-calling 消息序列约束 | ❌ 当前 `_summary_compact()` / `reactive_compact()` 直接切片，可能留下孤立 `assistant(tool_calls)` 或孤立 `tool` 消息 | 严重 |

### 1.2 DocFlow 当前真实压缩路径

```text
MCPToolManager.call()
  -> 返回 ToolResult(data=完整结果)
  -> BaseAgent._format_tool_result()
       -> json.dumps(data)
       -> 如果超过 2000 字符，直接截断
  -> role="tool" 消息进入 ReAct messages[]
  -> ContextCompactor.compact_message_window()
       -> _micro_compact_tool_results()：单条 tool 消息超过 1600 字符时截断头尾
       -> _summary_compact()：保留头 2 + 尾 N，中间替换为摘要/省略提示

API 报 context_length 错误时：
  -> reactive_compact()
       -> 保留头 1 + 尾部若干消息，中间替换为占位
```

核心问题：

1. 大工具结果在进入 `ContextCompactor` 前已经被 `_format_tool_result()` 截断，不能只在 compactor 层做落盘。
2. `safe_tool_result()` 当前只覆盖 Subagent 的局部 observation 和测试，未接入主 ReAct 工具调用链。
3. 落盘后必须提供可控读回路径，否则 `<persisted-output>` 只是不可恢复引用。
4. 所有压缩策略都必须保护 OpenAI function-calling 的 `assistant(tool_calls)` + `tool` 结果序列。
5. 当前 `max_messages=6` 行为非常激进，新管线需要明确这是行为变更还是兼容模式，不能混用。

### 1.3 DocFlow 实际消息格式

DocFlow 使用 OpenAI 兼容的 function-calling 格式，不是 Anthropic 原生格式。

```text
{"role": "user", "content": "用户问题..."}
{"role": "assistant", "content": "...", "tool_calls": [
  {"id": "call_1", "type": "function",
   "function": {"name": "doc_search", "arguments": "{...}"}}
]}
{"role": "tool", "tool_call_id": "call_1", "content": "搜索结果..."}
{"role": "assistant", "content": "最终回答..."}
```

| 消息类型 | role | 判别方式 |
|---|---|---|
| 用户输入 | `user` | 普通 `content` |
| 模型工具调用 | `assistant` | `msg.get("tool_calls")` 非空 |
| 工具执行结果 | `tool` | `msg.get("role") == "tool"`，并包含 `tool_call_id` |
| 模型文本回复 | `assistant` | 无 `tool_calls` |

压缩后的 `messages[]` 必须满足：

- 每条 `role="tool"` 消息必须能在前文找到对应 `assistant.tool_calls[].id`。
- 一个 `assistant(tool_calls)` 不能只保留部分后续工具结果，除非明确移除整个工具调用 span。
- 任何截断、摘要、snip、reactive 压缩都不能制造非法 function-calling 序列。

### 1.4 实现边界

- 工具定义必须走当前 `MCPToolManager.register(Tool(...))` / `Tool.to_function_definition()` 或 `BaseAgent._tools_for_request()` 的 OpenAI function-calling 导出路径，不能使用 Anthropic 风格的 `input_schema`。
- `read_document` 当前只读取 `DOCFLOW_OUTPUT_DIR` 下的文件，并有 `DOCFLOW_MAX_READ_BYTES` 限制；大结果读回不能依赖普通 `read_document`，必须新增专用 `read_tool_result` 工具或等价受控机制。
- `compact` 是 ReAct 控制动作，不是普通业务工具。它需要访问并替换当前 `messages[]`，因此必须在 `BaseAgent._handle_react()` 内特殊处理，不能只注册到 `MCPToolManager`。
- transcript 和 tool result 文件应写入已忽略的运行时目录，避免污染 git 工作区；tool result 默认目录不能位于 `DOCFLOW_OUTPUT_DIR` 下，避免被普通文件工具读到或列出。
- 现有 Subagent 代码已调用 `safe_tool_result()` 并把超大结果写入子请求 scratchpad；升级时必须保留 Subagent 隔离语义，或把该路径迁移到统一 tool result store 后更新对应测试，不能让子 Agent 的临时大结果泄漏到父请求 scratchpad。

---

## 2. 需求列表

### R-CC00：统一工具结果持久化与读回闭环

**优先级**：P0（必须）

**描述**：在工具结果进入 ReAct `role="tool"` 消息之前，对过大的 `ToolResult.data` 做持久化和预览替换。该能力应整合当前未接入的 `safe_tool_result()`，或以等价实现替代。持久化引用必须可由模型通过受控工具读回，不能只留下本地路径。

**当前痛点**：

- `safe_tool_result()` 已实现但未被 `MCPToolManager.call()` 使用。
- `_format_tool_result()` 会把结果截到 2000 字符，后续 `ContextCompactor` 无法恢复完整内容。
- 原需求把落盘放在 compactor 层，接入点过晚。

**验收标准**：

- [ ] 大结果保护发生在 `_format_tool_result()` 截断之前，真实 ReAct `tool` 消息不会携带完整超大结果。
- [ ] 工具结果序列化口径统一：`str` 结果按原文保存，非字符串使用 `json.dumps(..., ensure_ascii=False, default=str)`；持久化、预览、hash、字节数和 trace metadata 均来自同一份规范化文本。
- [ ] 单次工具结果超过 `MAX_TOOL_RESULT_CHARS`（默认 8000）时，完整结果持久化，消息中保留 `<persisted-output>` 标记、不可猜测的稳定 `ref`、字符数、字节数、工具名和预览。
- [ ] 持久化路径默认位于已忽略且不属于 `DOCFLOW_OUTPUT_DIR` 的运行时目录，例如 `data/tool_results/`；如果改用其他目录，必须同步 `.gitignore` 并确认普通文件工具不可访问。
- [ ] `<persisted-output>` 和 API trace 不暴露本机绝对路径；路径只允许存在于服务器内部 metadata。
- [ ] 新增或复用受控读回工具；若使用新工具，命名为 `read_tool_result(ref, offset=0, limit=6000)`，只允许读取本系统生成的 ref。
- [ ] 读回工具支持分页/limit，不受 `read_document` 的 100KB 默认上限影响；单次返回默认不超过 `min(READ_TOOL_RESULT_DEFAULT_CHARS, MAX_TOOL_RESULT_CHARS)`，最大不超过 `MAX_TOOL_RESULT_CHARS`，避免读回结果再次被持久化形成递归。
- [ ] `read_tool_result` 必须校验当前请求的 `user_id` / `conv_id` 与 ref metadata 匹配；`session_key` 有值时也必须匹配。无法校验时默认拒绝，除非显式 admin/debug 模式。
- [ ] 所有会创建 persisted ref 的路径都必须接收当前请求上下文（至少 `request_id`、`user_id`、`conv_id`，以及可用时的 `session_key`）；缺少权限上下文时只能降级为短预览，不能生成无归属 ref。
- [ ] 主 ReAct formatter 必须同时产出两类结果：写入 `messages[]` 的 observation 文本，以及写入 `ToolTrace.result_data` / API trace 的瘦身 metadata；不能只返回字符串后让 call site 继续保存完整 `result.data`。
- [ ] 即使工具结果未达到持久化阈值，`ToolTrace.result_data` / API trace 也必须受 `TRACE_RESULT_MAX_CHARS` 或等价上限保护，避免小结果多次累积造成响应体膨胀。
- [ ] `MCPToolManager.call()`、`BaseAgent` observation formatter、`ReActToolExecutor` fallback formatter 或替代 formatter 的职责划分清晰，避免双重截断、重复落盘和不同执行路径行为不一致。
- [ ] ReAct trace / `ToolTrace.result_data` / API 返回 trace 不再重复携带完整大结果；大结果应以 ref + metadata 表示，避免 prompt 之外的响应体和日志继续膨胀。
- [ ] `safe_tool_result()` 的旧 scratchpad 溢出保护要么委托统一 tool result store，要么明确保留为 Subagent-only 兼容路径；无论哪种方式，都必须更新测试说明，避免误以为主 ReAct 已受保护。
- [ ] `react_executor` evidence/context 生成逻辑不能把 `{persisted: true, ref: ...}` metadata 当成空证据展示；应使用 observation 预览或跳过 metadata evidence。
- [ ] 单元测试覆盖：小结果不落盘、大结果落盘、重复内容去重、非法 ref 拒绝、跨用户/跨会话拒绝、分页读回、读回结果不递归持久化。

---

### R-CC01：L1 消息数量裁剪（snip_compact）

**优先级**：P0（必须）

**描述**：当 ReAct 消息列表超过阈值（默认 50 条）时，自动裁剪中间旧对话。裁剪以“原子 span”为单位，而不是裸消息切片。原子 span 包括：

- 单条普通 `user` / 纯文本 `assistant` 消息。
- 一组 `assistant(tool_calls)` 加其后所有对应 `role="tool"` 结果消息。

**验收标准**：

- [ ] `ContextCompactor` 新增 `snip_compact()` 方法。
- [ ] 消息数不超过阈值时原样返回。
- [ ] 超过阈值时保留头部初始上下文、尾部当前工作，并插入一条占位消息；正常情况下总消息数必须 `<= max_messages`，不能出现 head 3 + tail 47 + placeholder = 51 的 off-by-one 问题。
- [ ] 如果单个必须保留的原子 span 本身超过 `max_messages`，优先保证消息序列合法，不强行拆 span；同时记录 over-budget 事件，交给 budget/micro/summary 后续阶段继续压缩。
- [ ] 裁剪只能发生在原子 span 边界，不能保留半个工具调用。
- [ ] 裁剪后通过消息合法性校验：无孤立 `tool`，无缺失结果的 `assistant(tool_calls)`。
- [ ] L1 为纯本地操作，0 API 调用。
- [ ] 单元测试覆盖：普通裁剪、多工具调用 span、切口落在 tool 批次内部、刚好等于阈值、单个 span 超过阈值、无法安全裁剪。

---

### R-CC02：消息窗口预算兜底（window-level budget fallback）

**优先级**：P0（必须）

**描述**：R-CC00 是主路径，负责工具结果进入消息前的持久化。`ContextCompactor` 仍需保留一个窗口级兜底：如果历史消息中仍存在未持久化的大 `role="tool"` 内容，应在 snip/micro 前先持久化并替换为引用。

**验收标准**：

- [ ] `ContextCompactor` 提供 `tool_result_budget()` 或同等方法作为兜底。
- [ ] `tool_result_budget()` 必须接收 request context，用于写入 `user_id` / `conv_id` / 可选 `session_key` metadata；没有 context 时只能跳过持久化并记录 warning。
- [ ] 该方法扫描全部 `role="tool"` 消息，而不仅是末尾连续 tool 批次；历史大结果同样可能撑爆上下文。
- [ ] 大小计算使用 UTF-8 bytes 或字段名明确为 chars，不能把 `BYTES` 环境变量按字符数实现。
- [ ] 对已经包含 `<persisted-output>` 的消息不重复落盘。
- [ ] 对历史消息缺少可用 `tool_call_id`、`tool_name` 或 request metadata 的情况必须有明确降级策略：可生成内部 synthetic id 用于 metadata，但不能生成无权限边界、无法读回校验的 ref。
- [ ] 多条小结果累计超阈值时也能降到预算以内，不因单条低于 `PERSIST_THRESHOLD` 而无动作。
- [ ] 单元测试覆盖：末尾批次、历史 tool 消息、已持久化消息、多条累计超限、中文字节数。

---

### R-CC03：L4 摘要和破坏性压缩前 transcript 存档

**优先级**：P1（重要）

**描述**：任何会替换或删除大量历史消息的操作，在执行前必须保存完整 transcript。包括 `_summary_compact()`、`compact_history()` 和 `reactive_compact()`。`reactive_compact()` 当前不调用 LLM，但同样是破坏性压缩，因此也必须存档。

**验收标准**：

- [ ] `ContextCompactor` 新增 `_write_transcript()` 方法。
- [ ] 写入 `logs/transcripts/transcript_{timestamp}_{short_id}.jsonl`，文件名避免同秒覆盖。
- [ ] JSONL 一行一条原始消息，使用 `ensure_ascii=False` 和 `default=str`。
- [ ] 写入失败只记录 warning，不阻塞主流程。
- [ ] 存档发生在消息被修改之前。
- [ ] 单元测试覆盖：成功写入、写入失败不抛异常、summary/reactive/compact_history 均触发存档。

---

### R-CC04：主动 compact 控制工具

**优先级**：P1（重要）

**描述**：向模型暴露一个名为 `compact` 的控制工具，让模型可主动压缩当前 ReAct 历史。该工具需要访问当前 `messages[]`，因此必须在 `BaseAgent._handle_react()` 中特殊处理，不能作为普通业务工具交给 `MCPToolManager.call()`。

**验收标准**：

- [ ] `BaseAgent._tools_for_request()` 或等价位置追加 OpenAI function-calling 格式的 `compact` 工具定义。
- [ ] 工具参数包含可选 `focus: string`。
- [ ] `compact` 不进入普通并发工具批次；若模型同时返回 `compact` 和其他工具调用，应只执行 `compact`，并让压缩后新一轮重新规划。
- [ ] 处理流程保持 function-calling 序列合法：先记录 assistant 的 compact tool_call 和对应 tool result，再用 `compact_history()` 替换消息窗口，或采用等价的合法序列处理方式。
- [ ] `compact_history()` 先写 transcript，再生成结构化摘要，最后用摘要重建 `messages[]`。
- [ ] 返回确认消息，例如 `[Compacted. Conversation history has been summarized.]`。
- [ ] 单元测试覆盖：compact 工具可见、特殊处理不调用 ToolManager、压缩后下一轮 LLM 消息合法、compact 与其他工具并发请求时的处理策略。

---

### R-CC05：修正压缩管线执行顺序

**优先级**：P0（必须）

**描述**：压缩必须遵循“便宜的先跑，贵的后跑；完整内容先持久化，旧内容再占位”的原则。

推荐顺序：

```text
工具结果进入消息前：
  R-CC00: persist/preview large tool result

每轮 LLM 调用前：
  R-CC02: window-level budget fallback
  R-CC01: snip by atomic spans
  R-CC07: micro compact old tool results
  token/message threshold check
  R-CC03/L4: summary compact if still too large

API prompt_too_long:
  R-CC06: reactive compact with retry budget
```

**验收标准**：

- [ ] `compact_message_window()` 内部顺序为 budget fallback → snip → micro → threshold check → summary。
- [ ] R-CC00 在 `role="tool"` 消息追加前执行。
- [ ] micro 不得删除 `<persisted-output>` ref，否则读回闭环会断。
- [ ] token/char 阈值优先使用当前请求模型配置或上下文窗口估算；无模型配置时才使用 `COMPACT_TOKEN_THRESHOLD` 默认值，避免硬编码 50000 导致小上下文模型仍报错。
- [ ] 每个阶段后可选执行消息合法性校验；至少测试中必须校验。
- [ ] 集成测试验证：大结果先持久化，旧结果再占位，最终消息序列合法。

---

### R-CC06：reactive_compact 重试预算和明确失败

**优先级**：P1（重要）

**描述**：当 API 返回 context length / prompt too long 错误时，允许执行有限次 reactive compact。超过预算后抛出明确异常，不继续静默重试。

**验收标准**：

- [ ] 新增 `ContextLengthExceededError`。
- [ ] retry budget 的作用域明确：至少覆盖单次 `_call_llm_with_tools()`；推荐同时在 ReAct request 级记录，避免每一步重置后反复压缩。
- [ ] 默认 reactive 重试次数为 1，可通过环境变量配置。
- [ ] 异常消息包含当前消息数、估算 token/字符数、已执行压缩阶段和 retry 次数。
- [ ] 外层 ReAct fallback 不能吞掉 `ContextLengthExceededError` 并静默降级为 direct LLM 回答；必须透出明确失败，或返回 `success=False` 且包含错误详情。
- [ ] 日志记录每次 reactive compact 的触发、压缩前后规模和最终失败。
- [ ] 单元测试覆盖：第一次 context_length 后压缩并重试、第二次仍失败则抛异常、非 context_length 异常不吞掉。

---

### R-CC07：L2 micro_compact 对齐占位策略

**优先级**：P2（增强）

**描述**：将当前“单条 tool 消息超过 1600 字符则保留头尾”的策略升级为“只保留最近 N 条工具结果，其余替换为明确占位”。旧结果不应保留半截内容让模型误判。

**验收标准**：

- [ ] `_micro_compact_tool_results()` 默认只保留最近 3 条 `role="tool"` 的完整内容。
- [ ] 更旧的普通 tool 结果替换为 `[早期工具结果已压缩，如需完整内容请重新执行工具]`。
- [ ] 对 `<persisted-output>` 消息保留 ref，允许删除预览但不能删除 ref。
- [ ] `MICRO_COMPACT_KEEP_RECENT` 可配置，默认 3。
- [ ] 旧环境变量 `TOOL_RESULT_MICRO_COMPACT_CHARS` 仅作为 deprecated 兼容开关，不再作为主策略。
- [ ] 单元测试覆盖：保留最近 N 条、旧结果占位、persisted ref 保留、deprecated 环境变量 warning。

---

### R-CC08：上线运行治理、观测和回滚

**优先级**：P0（必须）

**描述**：上下文压缩会影响 LLM 输入、工具读回和运行时磁盘。上线前必须具备开关、容量治理、日志观测和失败降级，确保出现异常时能快速回滚且不丢任务。

**验收标准**：

- [ ] 新能力默认由显式环境变量控制：`TOOL_RESULT_PERSIST_ENABLED`、`CONTEXT_COMPACTION_PIPELINE_ENABLED`、`REACT_COMPACT_TOOL_ENABLED`；生产开启前可灰度，异常时可单独回滚。
- [ ] Feature flag 关闭只能回退对应增强能力，不能关闭消息序列合法性保护、权限校验和“不向 API trace 暴露本机绝对路径”这类安全不变量。
- [ ] 工具结果存储有 TTL 和容量上限，例如 `TOOL_RESULT_TTL_HOURS`、`TOOL_RESULT_MAX_TOTAL_MB`；超过限制时按创建时间清理，不影响当前请求正在使用的 ref。
- [ ] transcript 存储有 TTL 或最大数量上限，例如 `TRANSCRIPT_TTL_DAYS` / `TRANSCRIPT_MAX_FILES`，避免长期占满磁盘。
- [ ] 持久化写入失败时不应让业务请求直接崩溃；应降级为安全预览并记录 warning，必要时触发更激进的 window compaction。
- [ ] 记录结构化日志或指标：持久化次数、读回次数、拒绝读回次数、压缩阶段、压缩前后 chars/tokens/messages、reactive retry 次数、失败原因。
- [ ] 所有新增文件写入均使用原子写入或临时文件 + rename，避免并发请求读到半文件。
- [ ] 上线前必须通过最小回归集和一次 `REACT_LOOP_ENABLED=1` 的端到端 smoke，验证大工具结果、读回、snip、summary、reactive 和 compact 控制工具都不破坏主链路。

---

## 3. 优先级汇总

| 编号 | 需求 | 优先级 | 说明 |
|---|---|---|---|
| R-CC00 | 统一工具结果持久化与读回闭环 | P0 | 必须先做，否则 compactor 层拿不到完整大结果 |
| R-CC01 | L1 snip_compact 消息数量裁剪 | P0 | 必须按原子 span 裁剪 |
| R-CC02 | 消息窗口预算兜底 | P0 | 防历史遗留大消息 |
| R-CC05 | 修正管线执行顺序 | P0 | 集成骨架 |
| R-CC08 | 上线运行治理、观测和回滚 | P0 | 生产可控性和磁盘安全 |
| R-CC03 | transcript 存档 | P1 | 保障可恢复和可审计 |
| R-CC04 | 主动 compact 控制工具 | P1 | 需要 BaseAgent 特殊处理 |
| R-CC06 | reactive retry 预算 | P1 | 防反复恢复失败 |
| R-CC07 | micro 占位策略 | P2 | 降低截断幻觉风险 |

---

## 4. 非目标

- 多 Agent 独立上下文隔离；见 `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md`。
- 压缩策略在线 A/B 测试。
- 基于 embedding 的语义裁剪。
- 自动从 transcript 检索并回填历史消息。
- 用普通文件读取工具开放任意运行时目录；所有读回必须通过受控 ref。
