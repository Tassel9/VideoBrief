# 上下文压缩管线

日期：2026-06-25

本文档详解 DocFlow 的四层上下文压缩管线（`ContextCompactor`），涵盖触发条件、取舍策略、回读机制和自适应学习。

---

## 一、模块职责

`agents/context_compactor.py` 负责在 ReAct 循环中管理消息窗口，防止超出 LLM 上下文限制。核心策略是**便宜的先跑，贵的后跑**——从零 API 成本到一次 LLM 调用，逐层递进。

相关文件：

| 文件 | 职责 |
|---|---|
| `agents/context_compactor.py` | 压缩管线主逻辑 |
| `core/tool_result_store.py` | 工具结果持久化存储与回读 |
| `core/compressed_origin_store.py` | 压缩原文存储与回读 |
| `core/context_optimizer.py` | Headroom 文本优化 |
| `core/lightweight_text_compressor.py` | 纯文本轻量压缩 |
| `core/compaction_learner.py` | 压缩参数自适应学习 |

---

## 二、调用时机

压缩管线在**每次 ReAct 循环调用 LLM 之前**执行，由 `BaseAgent._manage_message_window()` 触发：

```python
# agents/base.py
async def _manage_message_window(self, messages, ...):
    compactor = ContextCompactor(client=self._client, model=self._model)
    events = await compactor.compact_message_window(messages, ...)
```

此外，LLM 返回 context length 错误时会触发紧急压缩 `reactive_compact()`。Agent 也可以主动调用 `compact` 工具触发 `compact_history()`。

---

## 三、执行顺序与触发条件

```text
compact_message_window() 执行顺序：

L3: tool_result_budget     → 持久化大工具结果（需 TOOL_RESULT_PERSIST_ENABLED=1）
L1: snip_compact           → 裁剪中间消息（消息数 > snip_max_messages）
L2: micro_compact          → 微压缩旧工具结果（始终运行，保留最近 3 个）
L2.5: headroom_optimize    → 文本去冗余（估算 token > COMPACT_TOKEN_THRESHOLD）
L4: summary_compact        → LLM 摘要中间 span（消息 > 12 且估算 token > 阈值）
```

### 3.1. L3 — 工具结果预算控制

**触发条件**：`TOOL_RESULT_PERSIST_ENABLED=1`，且所有 tool 消息的 UTF-8 字节总数 > `TOOL_RESULT_BUDGET_BYTES`（默认 32,000 字节）。

**行为**：按内容大小降序遍历 tool 消息，逐个调用 `persist_tool_result()` 写入 `data/tool_results/`，原位替换为短桩：

```xml
<persisted-output ref="tool_result://request_xxx/tool_call_yyy/a1b2c3d4">
Preview: ...（前 2000 字符）
</persisted-output>
```

**权限校验**：回读时通过 `read_tool_result` 工具，校验 `user_id`、`conv_id`、`session_key`、`tenant_id`。

**去重**：SHA256 去重，相同内容只存一份。

### 3.2. L1 — 裁剪中间消息（snip_compact）

**触发条件**：消息条数 > `snip_max_messages`（默认 `max(6, REACT_SNIP_MAX_MESSAGES=50)`）。

**行为**：零 API 成本纯规则裁剪。

**原子性保证**：`_build_atomic_spans()` 将 assistant tool_calls + 对应 tool results 绑定为不可拆分的原子 span。`_validate_function_call_sequence()` 在裁剪前校验序列合法性，不合法则跳过整层。

**选择算法**：从头部往后取 span，直到填满前 3 个位置；从尾部往前取 span，直到填满剩余容量；中间未选中 span 全部裁掉，替换为占位符：

```
[已压缩中间 N 条历史消息；当前任务关键信息保留在后续上下文中]
```

**拒绝条件**：单个 span 长度超过 `max_messages` 时拒绝（避免只裁掉 1 条、其他全部保留的无效压缩）。

### 3.3. L2 — 微压缩工具结果

**触发条件**：始终运行，但只在有旧工具结果时才产生效果。

**行为**：保留最近 `MICRO_COMPACT_KEEP_RECENT`（默认 3）个工具结果，其余替换为占位符：

```
[早期工具结果已压缩；工具结果已微压缩，如需完整内容请重新执行工具]
```

`load_skill` 的工具结果**永不压缩**——技能指引缺失会导致后续工具调用出错。

已持久化的结果（含 `<persisted-output`）进一步压缩为仅保留第一行 + `Preview compacted` 提示。

### 3.4. L2.5 — Headroom 文本优化

**触发条件**：估算 token（`chars ÷ 4`）> `COMPACT_TOKEN_THRESHOLD`（默认 50,000），且 `HEADROOM_ENABLED=1`。

**行为**：调用 Headroom 库或轻量文本压缩器，对消息内容去冗余。Headroom 不可用时自动降级为 `LightweightTextCompressor`（纯 Python，去除堆栈追踪行、压缩空白）。

### 3.5. L4 — LLM 摘要压缩

**触发条件**：消息数 > `summary_target_messages`（默认 12）且估算 token > 阈值。

**行为**：一次轻量 LLM 调用，将中间被裁掉的 span 总结为结构化要点。LLM prompt 要求保留：

- 用户目标
- 关键事实
- 待办事项
- persisted ref

LLM 调用失败时退化为纯占位符 `[已省略中间 N 条历史消息]`。

---

## 四、紧急压缩（reactive_compact）

**触发条件**：LLM 返回 context length 错误（`_is_context_length_error` 检测关键字 `prompt_too_long`、`context_length`、`maximum context`、`too many tokens`、`token limit`）。

**行为**：调用 `snip_compact(max_messages=4)` 极端裁剪，只保留 4 条消息。最多重试 `MAX_REACTIVE_RETRIES`（默认 1）次，超限抛出 `ContextLengthExceededError`。

每次 reactive compact 前保存完整转录到 `logs/transcripts/`。

---

## 五、主动压缩（compact_history）

**触发条件**：Agent 通过 function calling 调用 `compact` 工具。

**行为**：整段对话历史被 LLM 总结为一条 `[Conversation compacted]` 消息。保留目标、约束、重要发现、persisted ref 和剩余工作。LLM 调用失败时退化为基于规则的本地摘要：

```python
# 本地摘要保留
- 最近 6 条消息的前 300 字符
- 所有 tool_result:// ref
- 目标描述
```

---

## 六、回读机制

被压缩的内容并未丢失，可通过两个工具回读：

### 6.1. read_tool_result

读取被 L3 持久化的工具结果原文：

```
ref 格式: tool_result://{request_id_slug}/{tool_call_id_slug}/{uuid_hex}
```

权限校验：`user_id` + `conv_id` + `session_key` + `tenant_id`。

### 6.2. read_compressed_content

读取被压缩管线处理前的完整原文：

```
ref 格式: compressed://{category}/{sha256_prefix_16}
category: message_window | rag | history
```

权限校验：`user_id` + `conv_id` + `session_key` + `tenant_id`。TTL 过期（默认 3,600 秒）后不可读。

### 6.3. 转录冷存储

每次 L1/L4/reactive 压缩前，完整消息历史写入 `logs/transcripts/transcript_{timestamp}_{uuid}.jsonl`。仅用于审计和调试，不进入模型上下文。

---

## 七、自适应学习（CompactionLearner）

`core/compaction_learner.py` 按模型维度追踪压缩效果，自动调整阈值：

| 追踪指标 | 用途 |
|---|---|
| snip 触发频率 | 调整 `snip_max_messages` |
| micro 压缩量 | 调整 `MICRO_COMPACT_KEEP_RECENT` |
| headroom 效果 | 调整 Headroom 启用策略 |
| summary 触发频率 | 调整 `summary_target_messages` |
| reactive 次数 | **关键信号**——频繁触发则降低 `token_threshold` |

调整算法：reactive 次数超过阈值时，将模型对应的 `token_threshold` 乘以衰减因子（0.7-0.9），让便宜层更早介入。

---

## 八、关键环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `CONTEXT_COMPACTION_PIPELINE_ENABLED` | 1 | 压缩管线总开关 |
| `COMPACT_TOKEN_THRESHOLD` | 50,000 | L2.5/L4 触发估算阈值 |
| `TOOL_RESULT_PERSIST_ENABLED` | 0 | L3 工具结果持久化开关 |
| `TOOL_RESULT_BUDGET_BYTES` | 32,000 | L3 触发字节阈值 |
| `MICRO_COMPACT_KEEP_RECENT` | 3 | L2 保留最近工具结果数 |
| `REACT_SNIP_MAX_MESSAGES` | 50 | L1 消息数上限 |
| `WINDOW_SUMMARIZE_ENABLED` | 1 | L4 LLM 摘要开关 |
| `HEADROOM_ENABLED` | 0 | L2.5 Headroom 开关 |
| `COMPRESSED_ORIGIN_ENABLED` | 0 | 压缩原文存储开关 |
| `MAX_REACTIVE_RETRIES` | 1 | 紧急压缩最大重试次数 |
| `TRANSCRIPT_DIR` | logs/transcripts | 转录存储目录 |

---

## 九、消息序列合法性约束

所有压缩层级共享两个校验：

1. **`_validate_function_call_sequence()`**：确保消息序列中 assistant tool_calls 有对应的 tool result，无孤儿 tool 消息，无未完成的 tool_calls
2. **`_build_atomic_spans()`**：将 assistant tool_calls + 对应 tool results 绑定为原子 span，压缩时永不拆散

不合法序列 → 压缩跳过，写入 warning 日志。

---

## 十、无条件丢弃规则

所有压缩前执行 `_strip_reasoning_content()`，剥离 Anthropic 式 `reasoning_content` 字段。这部分是模型内部推理过程，对后续对话无信息量，但占用大量空间。

---

## 十一、相关文档

| 文档 | 说明 |
|---|---|
| [CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md](../requirements/CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md) | 压缩需求规格 |
| [CONTEXT_COMPACTION_UPGRADE_PLAN.md](../plans/CONTEXT_COMPACTION_UPGRADE_PLAN.md) | 压缩实施方案 |
| [COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md](../requirements/COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md) | 文本压缩/回读/学习需求 |
| [COMPACTION_TEXT_READBACK_LEARN_PLAN.md](../plans/COMPACTION_TEXT_READBACK_LEARN_PLAN.md) | 文本压缩/回读/学习方案 |
| [agent-framework.md](agent-framework.md) | Agent 框架（调用入口） |
