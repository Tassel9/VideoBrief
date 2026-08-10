# DocFlow Agent Loop 升级 — 需求规格

日期：2026-06-11

状态同步（2026-07-14）：HITL 已在现有 ReAct 路径引入 typed interruption、durable checkpoint、同一 Run 恢复和一次性副作用 ledger；这解决人工中断语义，不代表 R-AL01~05 的循环内核瘦身已完成。DAG 节点级独立 CAS/恢复仍保持关闭。

> 文档定位：DocFlow 在"Agent Loop 循环结构"方面的完整需求定义、优先级排序和验收标准。是对 `TOOL_USE_AND_PLANNING_REQUIREMENT.md` 中 R-TP02（Agent 内 ReAct 循环）的架构升级。
> 何时阅读：需要了解"当前与 learn-claude-code s01 Agent Loop 最佳实践的差距"和"做到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/AGENT_LOOP_UPGRADE_PLAN.md`。
> 前置分析：`../analysis/AGENT_LOOP_S01_ANALYSIS.md`（2026-06-11 已完成，结论记录于 §1）。

---

## 1. 需求背景

### 1.1 对照分析结论

经与 learn-claude-code s01_agent_loop 对照分析，DocFlow 当前 `_handle_react`（`agents/base.py`）存在以下核心差距：

| 维度 | s01/CC 最佳实践 | DocFlow 现状 | 差距等级 |
|---|---|---|---|
| 循环终止判断 | 以 LLM 原生 `stop_reason`/`finish_reason` 信号为准 | 推断式：`content && !tool_calls` → 终止 | **严重** |
| 循环控制标志 | `needsFollowUp` 显式布尔标志驱动循环 | 无显式标志，靠 for 循环 + break 隐式控制 | 高 |
| 循环级状态管理 | State 对象包含 `turnCount`、`hasAttemptedReactiveCompact` 等 | loop-local 变量散落在方法内部，未结构化 | 高 |
| 循环关注点分离 | 循环本身 ~30 行纯编排，其他逻辑在外部方法 | `_handle_react` ~200 行，编排+执行+格式化交织 | 高 |
| finish_reason="length" 循环语义 | length 后如仍有 tool_calls 应继续循环 | length recovery 仅影响当次调用，不影响循环控制 | 中 |
| 流式响应准备 | `needsFollowUp` 在流式场景下仍正确（检测 tool_use 块） | 当前推断式逻辑在流式场景下有误判风险 | 中 |

### 1.2 当前循环结构示意

```text
_handle_react (200 行)
  ├─ for step in range(max_steps):          ← 循环控制（隐式）
  │   ├─ _manage_message_window()            ← 消息管理
  │   ├─ _build_system_prompt()              ← prompt 构建
  │   ├─ _call_llm_with_tools()              ← LLM 调用
  │   ├─ 情况1: content && !tool_calls       ← 终止判断（推断式）
  │   ├─ 情况2: tool_calls                   ← 工具执行（串行/并行分支交织）
  │   │   ├─ 单工具串行 → call + format + trace + messages.append
  │   │   └─ 多工具并行 → asyncio.gather + 逐个 format + trace + messages.append
  │   └─ 情况3: 空响应                        ← 异常处理
  └─ 兜底 final_answer
```

**核心症状**：循环控制逻辑（什么时候继续/停止）与业务逻辑（工具怎么执行、结果怎么格式化）深度耦合在同一方法内。改动任何一个维度都需要理解全部 200 行代码。

### 1.3 目标循环结构

```text
_handle_react (~40 行，纯编排)
  ├─ while state.needs_follow_up and state.turn_count < max_steps:
  │   ├─ response = _call_llm_with_tools(...)      ← LLM 调用
  │   ├─ _append_assistant_message(messages, response)
  │   ├─ if not _has_tool_calls(response):          ← 终止判断（以 finish_reason 为准）
  │   │       state.needs_follow_up = False
  │   │       break
  │   ├─ _execute_tool_batches(messages, response.tool_calls, state)  ← 工具执行（独立方法）
  │   └─ _compact_if_needed(messages, state)        ← 消息管理（独立方法）
  └─ return _build_response(state)

关键变化：
  1. while 替代 for：循环由 needsFollowUp 驱动，max_steps 是安全网
  2. 终止判断：以 finish_reason 为准，不再推断
  3. 工具执行：抽成独立方法，串行/并行逻辑内聚
  4. 消息管理：抽成独立方法，压缩逻辑内聚
  5. State 对象：loop-local 状态结构化
```

---

## 2. 需求列表

### R-AL01：以 finish_reason 统一终止判断

**优先级**：P0（必须）

**描述**：将 `_handle_react` 的终止判断从推断式（`content && !tool_calls`）改为以 LLM 原生 `finish_reason` 信号为准。`_call_llm_with_tools` 已经在 `parsed["finish_reason"]` 中返回了该字段（值来自 `LLMResponse.finish_reason`，即 OpenAI API 的 `choices[0].finish_reason`），循环应直接使用它。

**finish_reason 取值与循环动作**：

| finish_reason | 含义 | 循环动作 |
|---|---|---|
| `"tool_calls"` | 模型请求调用工具 | 执行工具 → 结果喂回 → 继续循环 |
| `"stop"` | 模型正常结束 | 返回 content → 终止循环 |
| `"length"` | 达到 max_tokens 上限 | 见 R-AL05（需检查 tool_calls 是否存在） |
| `"content_filter"` | 内容被安全过滤 | 返回安全提示 → 终止循环 |
| `None` | Provider 未返回此字段 | **Fallback**：检查 `tool_calls` 是否存在；有则继续，无则终止 |

**当前痛点**：
- 推断式逻辑在边界情况（模型返回文本但 `finish_reason` 仍为 `tool_calls`）下会误终止
- 未处理 `content_filter` 场景（OpenAI 合规过滤），当前会进入空响应异常分支
- 未来流式模式下 `finish_reason` 可能滞后于 tool_use 块，推断式完全不可靠

**验收标准**：
- [ ] `_handle_react` 的循环继续/终止决策基于 `response["finish_reason"]` 字段
- [ ] `finish_reason == "tool_calls"` → 继续循环（执行工具）
- [ ] `finish_reason == "stop"` → 终止循环（返回 content）
- [ ] `finish_reason == "content_filter"` → 终止循环（返回安全提示）
- [ ] `finish_reason is None` → Fallback 到 tool_calls 检查（有则继续，无则终止）
- [ ] `finish_reason == "length"` 且存在 tool_calls → 继续循环（见 R-AL05）
- [ ] 现有 ReAct 相关测试全部通过（`pytest tests/ -k "react"`）

**影响范围**：`agents/base.py` `_handle_react` 方法

---

### R-AL02：引入 needsFollowUp 显式循环控制标志

**优先级**：P0（必须）

**描述**：将当前 `for step in range(max_steps)` + `break` 的隐式循环控制，改为 `while state.needs_follow_up` 显式布尔标志驱动。`max_steps` 降级为安全网（`and state.turn_count < max_steps`）。

**当前痛点**：
- `for` + `break` 方式无法直接表达"模型决定是否继续"的语义
- 未来流式模式下，需要在收到 tool_use 块时立即设置 `needsFollowUp = True`，当前结构不支持
- CC 源码明确使用 `needsFollowUp` 标志（`query.ts:554-558`）

**验收标准**：
- [ ] 循环结构从 `for step in range(max_steps)` 改为 `while state.needs_follow_up`
- [ ] `needs_follow_up` 初始为 `True`
- [ ] 检测到 `finish_reason != "tool_calls"` 时设为 `False`
- [ ] `turn_count >= max_steps` 时循环安全退出（不依赖 needsFollowUp）
- [ ] 现有 ReAct 循环测试全部通过

**影响范围**：`agents/base.py` `_handle_react` 方法

---

### R-AL03：引入 LoopState 对象

**优先级**：P1（应该）

**描述**：将当前散落在 `_handle_react` 内部的 loop-local 变量（step_index、react_traces、各种恢复标志）收敛到结构化的 `LoopState` 对象中。参考 CC State 对象的 10 字段设计，但仅包含 DocFlow 当前需要的字段。

**LoopState 字段设计**：

| 字段 | 类型 | 用途 | 来源 |
|------|------|------|------|
| `turn_count` | `int` | 当前轮次计数 | CC `turnCount` |
| `needs_follow_up` | `bool` | 是否继续循环 | CC `needsFollowUp`（R-AL02） |
| `messages` | `List[Dict]` | 当前迭代的消息数组 | CC `messages` |
| `react_traces` | `List[ToolTrace]` | 工具执行轨迹 | DocFlow 现有 |
| `final_answer` | `Optional[str]` | 最终回答文本 | DocFlow 现有 |
| `has_attempted_reactive_compact` | `bool` | 本轮是否已尝试响应式压缩 | CC `hasAttemptedReactiveCompact` |
| `length_recovery_attempts` | `int` | 循环级 length 出现次数（跨轮累计，**非** `_call_llm_with_tools` 内部单次重试计数） | 新增（用于循环级熔断：连续 3 轮 length → 强制终止） |
| `truncated` | `bool` | 最后一轮响应是否被截断 | 新增（用于最终回答追加 `[回答可能不完整]` 提示） |

**当前痛点**：
- `_call_llm_with_tools` 内部的 `recovery_attempts` 是该方法局部变量（单次 LLM 调用的重试计数），`_handle_react` 无法感知"本轮是否发生了 length"
- 缺少 `has_attempted_reactive_compact`，同轮可能重复触发压缩
- `step_index` 在 for 循环内是隐式的，无法跨方法传递
- 没有字段追踪"上一轮是否被截断"，最终回答无法追加截断提示

**验收标准**：
- [ ] 新增 `agents/loop_state.py`，定义 `LoopState` dataclass
- [ ] `_handle_react` 使用 `LoopState` 管理所有 loop-local 状态
- [ ] `has_attempted_reactive_compact` 防止同轮重复压缩
- [ ] `length_recovery_attempts` 对循环层可见（不超过 3 次上限）
- [ ] 现有 ReAct 循环测试全部通过

**影响范围**：新增 `agents/loop_state.py`；修改 `agents/base.py` `_handle_react`

---

### R-AL04：循环结构瘦身 —— 关注点分离

**优先级**：P1（应该）

**描述**：将 `_handle_react` 从 ~200 行缩减到 ~40 行纯编排循环。工具执行逻辑、消息管理逻辑、响应构建逻辑各自抽成独立方法。

**拆分方案**：

```text
_handle_react (~40 行)                  ← 纯编排：调用 LLM → 检查结果 → 分发执行
  ├─ _append_assistant_message()        ← 将 LLM 响应追加到 messages
  ├─ _execute_tool_batches()            ← 工具执行（含串行/并行分区）
  │   ├─ _execute_single_tool()         ← 单工具串行执行
  │   └─ _execute_concurrent_tools()    ← 多工具并行执行
  ├─ _compact_if_needed()               ← 消息窗口压缩（委托 ContextCompactor）
  └─ _build_react_response()            ← 构建 AgentResponse
```

**当前痛点**：
- 200 行的 `_handle_react` 难以快速理解循环控制流
- 串行/并行工具执行逻辑重复（两处几乎相同的 ToolTrace 构造代码）
- 消息追加、trace 记录、observation 格式化交织在一起

**验收标准**：
- [ ] `_handle_react` ≤ 50 行（不含 docstring）
- [ ] `_execute_tool_batches` 独立方法，内聚串行/并行逻辑
- [ ] `_append_assistant_message` 独立方法
- [ ] `_build_react_response` 独立方法
- [ ] 现有 ReAct 循环测试全部通过
- [ ] 三级降级保护（FC → Planner → Direct）不变

**影响范围**：`agents/base.py` 重构（不涉及外部接口变化）

---

### R-AL05：finish_reason="length" 时的循环语义对齐

**优先级**：P2（可以）

**描述**：将 `finish_reason == "length"` 时的循环语义从"隐式依赖推断式逻辑"改为"显式决策 + 可观测 + 熔断保护"。

**当前实际行为**（`_call_llm_with_tools` 返回后，在 `_handle_react` 中）：
- 若 `response["content"]` 和 `response["tool_calls"]` 均非空 → 当前推断式逻辑会进入工具执行分支（行为正确，但隐式）
- 若仅有 `response["content"]` → 当前推断式逻辑会将其作为 `final_answer`（可能是一个被截断的不完整回答）
- 若仅有 `response["tool_calls"]` → 进入工具执行分支（正确）

**改进点**：
1. **显式化**：用 `finish_reason == "length"` 显式判断，而非依赖 `content && !tool_calls` 推断
2. **可观测**：length 发生时记录 warning 日志（含 `turn_count`、涉及的 `tool_names`、`truncated` 标志）
3. **防御**：当 `finish_reason == "length"` 且无 `tool_calls` 时，若 content 非空也作为 final_answer 返回，但设置 `state.truncated = True`，最终回答追加 `[回答可能不完整]` 标记
4. **熔断**：`state.length_recovery_attempts` 跨轮累计，连续 ≥3 轮 `finish_reason == "length"` → 强制终止（防止无限 length 循环）

**验收标准**：
- [ ] 当 `finish_reason == "length"` 且 `tool_calls` 非空时 → 显式日志 + 执行工具后继续循环
- [ ] 当 `finish_reason == "length"` 且无 `tool_calls` 时 → 返回 content（设置 `truncated=True`）
- [ ] `LoopState.length_recovery_attempts` 跨轮累计，≥3 时强制终止
- [ ] `LoopState.truncated` 为 True 时，`_build_react_response` 在 final_answer 末尾追加 `⚠️ 回答可能因长度限制而不完整`
- [ ] 新增测试用例：模拟 length 截断 + tool_calls 场景；模拟连续 3 轮 length 熔断场景

**影响范围**：`agents/base.py` `_handle_react`；`tests/` 新增测试

---

## 3. 非需求（明确不做）

以下 s01/CC 的特性在当前阶段不纳入需求：

| 特性 | 原因 |
|------|------|
| 流式响应（SSE streaming） | 需要全链路改造（API → LLM Client → Agent Loop → 前端），独立专题 |
| `pendingToolUseSummary`（后台 Haiku 摘要） | 高级优化，需要额外的低成本模型支持 |
| `stopHookActive` 停止钩子 | 当前无 hooks 系统，待引入后再加 |
| `StreamingToolExecutor`（流式工具执行） | 依赖流式响应，独立专题 |

---

## 4. 与其他需求的关系

| 关联需求 | 关系 |
|---------|------|
| R-TP02（Agent 内 ReAct 循环） | **本需求是对 R-TP02 的架构升级**。R-TP02 建立了 ReAct 循环的基础能力（FC + 工具执行 + 降级），本次在其上叠加循环结构优化。 |
| R-TP01（Function Calling 基础设施） | 无直接依赖。`_call_llm_with_tools` 的接口不变。 |
| R-CM03（上下文窗口截断策略） | `_compact_if_needed` 委托给 `ContextCompactor`，压缩升级独立进行。 |
| R-EH01（LLM API 自动重试） | `_call_llm_with_tools` 的重试逻辑不变。 |
| CONTEXT_COMPACTION_UPGRADE | `LoopState.autoCompactTracking` 为压缩管线升级预留接口。 |

---

## 5. 优先级总结

| 编号 | 需求 | 优先级 | 预计改动量 |
|------|------|--------|----------|
| R-AL01 | finish_reason 统一终止判断 | P0 | ~10 行 |
| R-AL02 | needsFollowUp 显式循环控制 | P0 | ~15 行 |
| R-AL03 | LoopState 对象 | P1 | ~60 行（新文件 + 集成） |
| R-AL04 | 循环结构瘦身 | P1 | ~150 行重构 |
| R-AL05 | length 循环语义对齐 | P2 | ~20 行 + 测试 |
