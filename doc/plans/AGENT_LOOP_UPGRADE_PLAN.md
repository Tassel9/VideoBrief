# DocFlow Agent Loop 升级 — 执行计划

日期：2026-06-11

状态同步（2026-07-14）：HITL Core 已在不重写本计划循环内核的前提下，把 `approval_pending` 转换为 typed interruption，并由 Resume Worker 恢复原 Agent Run。R-AL01~05 仍按本计划独立推进；Phase 4 DAG node Store/CAS 与增量 replan 未完成且默认关闭。

> 对照 `../requirements/AGENT_LOOP_UPGRADE_REQUIREMENT.md` 和 learn-claude-code s01 对照分析结论，
> 本文档给出从当前 `_handle_react` 到极简编排循环的**分步实施方案**。
> 每一节对应一个可独立提交的变更单元。

---

## 总览

```
Phase A (P0 — 循环控制加固, 2 个任务)
  A1  R-AL01: finish_reason 统一终止判断
  A2  R-AL02: needsFollowUp 显式循环控制
       ── 约 1 个文件, ~25 行

Phase B (P1 — 架构瘦身, 2 个任务)
  B1  R-AL03: LoopState 对象
  B2  R-AL04: 循环结构瘦身（200行 → ~40行纯编排）
       ── 约 2 个文件, ~210 行

Phase C (P2 — 语义对齐, 1 个任务)
  C1  R-AL05: finish_reason="length" 循环语义对齐
       ── 约 1 个文件, ~20 行 + 测试
```

依赖关系：

```mermaid
flowchart TB
    subgraph Phase A
        A1["A1: R-AL01 finish_reason 终止判断"]
        A2["A2: R-AL02 needsFollowUp 循环控制"]
    end
    subgraph Phase B
        B1["B1: R-AL03 LoopState 对象"]
        B2["B2: R-AL04 循环结构瘦身"]
    end
    subgraph Phase C
        C1["C1: R-AL05 length 循环语义"]
    end

    A1 --> A2
    A2 --> B1
    B1 --> B2
    B2 --> C1
```

> ⚠️ **Phase A 的两个任务紧密耦合**，建议在一个 commit 中完成。
> Phase B 的 B1 是 B2 的前置（B2 依赖 LoopState 类型定义）。
> Phase C 无其他依赖，但自然排在最后（语义精细化）。

---

## 状态口径

| 状态 | 含义 |
|---|---|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

---

## Phase A（P0）：循环控制加固

### A1: R-AL01 — 用 finish_reason 统一终止判断

**目标**：将 `_handle_react` 的终止判断从推断式改为以 `finish_reason` 为准。

**当前代码**（`agents/base.py` `_handle_react`，约第 700 行）：
```python
# 情况 1：LLM 直接返回文本（无需工具或已完成推理）
if response["content"] and not response["tool_calls"]:
    final_answer = response["content"]
    ...
    break
```

**改为**：
```python
finish_reason = response.get("finish_reason")
has_tool_calls = bool(response.get("tool_calls"))

if finish_reason == "tool_calls" or (finish_reason is None and has_tool_calls):
    # 模型要调工具（或 Provider 未返回 finish_reason 但有 tool_calls）
    ...  # 执行工具，继续循环
elif finish_reason == "content_filter":
    final_answer = "抱歉，回答因内容安全策略被过滤，请重新表述您的问题。"
    break
else:
    # "stop" / "length"（无 tool_calls）/ None（无 tool_calls）
    final_answer = response.get("content") or ""
    ...  # 终止循环
```

**变更文件**：
- `agents/base.py`：`_handle_react` 方法

**验收**：
- `finish_reason == "tool_calls"` → 继续循环
- `finish_reason == "stop"` → 终止，返回 content
- `finish_reason is None` → Fallback 到 tool_calls 检查（兼容不返回该字段的 Provider）
- `finish_reason == "content_filter"` → 终止，返回安全提示
- 现有 ReAct 相关测试全绿

**估计改动量**：~10 行

---

### A2: R-AL02 — 引入 needsFollowUp 显式循环控制

**目标**：将 `for step in range(max_steps)` 改为 `while needs_follow_up`。

**当前代码**（`agents/base.py`）：
```python
for step in range(self._max_react_steps):
    step_index = step + 1
    ...
    if finish_reason != "tool_calls":
        final_answer = ...
        break
    ...
    continue
```

**改为**：
```python
needs_follow_up = True
turn_count = 0

while needs_follow_up and turn_count < self._max_react_steps:
    turn_count += 1
    ...
    if finish_reason != "tool_calls":
        final_answer = ...
        needs_follow_up = False
        break
    ...
    # 执行工具后隐式继续（needs_follow_up 保持 True）
```

**变更文件**：
- `agents/base.py`：`_handle_react` 方法

**验收**：
- 循环由 `needs_follow_up` 驱动
- `max_steps` 作为安全网（`turn_count >= max_steps` 时强制退出）
- 现有 ReAct 相关测试全绿

**估计改动量**：~15 行

---

## Phase B（P1）：架构瘦身

### B1: R-AL03 — LoopState 对象

**目标**：新增 `agents/loop_state.py`，收敛 loop-local 状态。

**新文件**：`agents/loop_state.py`

```python
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class LoopState:
    """Agent Loop 的跨轮次状态。

    设计原则（来自 CC query.ts 注释）：
    - loop-local 变量放在这里
    - 不属于 loop 的状态不要放（如 Request 级别的 user_id、conv_id）
    - 单次 LLM 调用内部的局部变量（如 _call_llm_with_tools 的 recovery_attempts）不在此处
    """
    turn_count: int = 0
    needs_follow_up: bool = True
    messages: List[Dict[str, Any]] = field(default_factory=list)
    react_traces: List[Any] = field(default_factory=list)
    final_answer: Optional[str] = None
    has_attempted_reactive_compact: bool = False
    length_recovery_attempts: int = 0   # 循环级：跨轮累计 finish_reason="length" 次数
    truncated: bool = False             # 最后一轮响应是否被截断

    MAX_LENGTH_RECOVERY = 3  # CC 上限：连续 3 轮 length → 强制终止
```

**变更文件**：
- 新增 `agents/loop_state.py`
- 修改 `agents/base.py`：`_handle_react` 使用 `LoopState`

**验收**：
- `LoopState` 类型定义在独立文件中
- `_handle_react` 通过 `state.xxx` 访问所有 loop-local 状态
- `has_attempted_reactive_compact` 防止同轮重复压缩
- 现有测试全绿

**估计改动量**：新文件 ~30 行 + 集成 ~30 行 = ~60 行

---

### B2: R-AL04 — 循环结构瘦身

**目标**：将 `_handle_react` 从 ~200 行缩减到 ≤50 行纯编排。

**拆分方案**：

```python
async def _handle_react(self, req: Request) -> AgentResponse:
    """ReAct 主循环 —— 纯编排层。"""
    t0 = time.monotonic()
    state = LoopState()
    state.messages = [{"role": "user", "content": self._build_user_message(req)}]
    tools = self._tools_for_request(req)
    if not tools:
        return await self._handle_direct(req)

    while state.needs_follow_up and state.turn_count < self._max_react_steps:
        state.turn_count += 1

        await self._manage_message_window(state.messages, max_messages=6)

        effective_sp = self._build_system_prompt(
            getattr(req, "answer_mode", "standard") or "standard"
        )
        if req.scratchpad:
            effective_sp = self._inject_scratchpad(effective_sp, req.scratchpad)

        response = await self._call_llm_with_tools(
            system_prompt=effective_sp,
            messages=state.messages,
            tools=tools,
            max_tokens=self._effective_output_budget(req),
            requested_max_tokens=self._requested_output_budget(req),
        )

        # ── 终止判断（以 finish_reason 为准，含 fallback）──
        finish_reason = response.get("finish_reason")
        has_tool_calls = bool(response.get("tool_calls"))

        if finish_reason in (None, "stop", "content_filter", "length") and not has_tool_calls:
            # 终止路径
            state.final_answer = response.get("content") or ""
            state.needs_follow_up = False
            if finish_reason == "content_filter":
                state.final_answer = "抱歉，回答因内容安全策略被过滤，请重新表述您的问题。"
            if finish_reason == "length":
                state.truncated = True
                state.length_recovery_attempts += 1
            self._record_final_trace(state, req, response)
            break

        if finish_reason == "length":
            state.truncated = True
            state.length_recovery_attempts += 1
            if state.length_recovery_attempts >= LoopState.MAX_LENGTH_RECOVERY:
                logger.warning("react.length_recovery_exhausted turns=%s", state.turn_count)
                state.final_answer = (response.get("content") or "") + (
                    "\n\n⚠️ 回答因连续长度限制而被截断，请尝试简化您的问题。"
                )
                state.needs_follow_up = False
                break
            logger.warning(
                "react.length_with_tool_calls turn=%s tools=%s",
                state.turn_count,
                [tc["name"] for tc in response["tool_calls"]],
            )

        # ── 工具执行路径 ──
        self._append_assistant_message(state, response)
        await self._execute_tool_batches(state, response["tool_calls"], req)
        # needs_follow_up 保持 True，隐式继续下一轮

    return self._build_react_response(state, req, t0)
```

**抽出的方法**：

| 方法 | 职责 | 来源 |
|------|------|------|
| `_append_assistant_message(state, response)` | 将 assistant 消息追加到 messages；**含 tool_calls 格式转换**：从 `[{"id":..., "name":..., "arguments":...}]` 转为 OpenAI 嵌套格式 `[{"id":..., "type":"function", "function":{"name":..., "arguments":...}}]` | 原 `_handle_react` 中段 |
| `_build_tool_context(req)` | 构建传给 `_tool_manager.call()` 的 context 字典（~18 字段），避免串行/并行分支中重复 | 从原 `_handle_react` 串行/并行两处提取 |
| `_execute_tool_batches(state, tool_calls, req)` | 调用 `partition_tool_calls` + 串行/并行执行 + trace 记录 + `messages.append(tool_result)` | 原 `_handle_react` 中后段（~120行） |
| `_execute_single_tool(state, tc, req)` | 单工具串行执行 + observation 格式化 + ToolTrace 构造 | 从 `_execute_tool_batches` 再拆 |
| `_execute_concurrent_tools(state, batch, req)` | 多工具 `asyncio.gather` 并行执行 + 逐个处理异常/格式化/trace | 从 `_execute_tool_batches` 再拆 |
| `_inject_scratchpad(system_prompt, scratchpad)` | scratchpad JSON 注入 system prompt（含长度截断） | 原 `_handle_react` 前段 |
| `_record_final_trace(state, req, response)` | 记录最终 answer 的 ToolTrace（`decision_reason="final_answer"`） | 原 `_handle_react` 情况1 |
| `_build_react_response(state, req, t0)` | 构建 AgentResponse（含 stats 更新 + 截断提示追加） | 原 `_handle_react` 末尾 |

**变更文件**：
- `agents/base.py`：重构 `_handle_react` + 新增 7 个私有方法

**验收**：
- `_handle_react` ≤ 50 行
- 每个抽出方法职责单一，可独立测试
- 串行/并行工具执行逻辑不再重复
- 现有 ReAct 相关测试全绿（`pytest tests/ -k "react"`）
- 三级降级保护不变（`_handle_react_with_fallback` 不变）

**估计改动量**：~150 行（拆分+重组，净增约 40 行）

---

## Phase C（P2）：语义对齐

### C1: R-AL05 — finish_reason="length" 循环语义对齐

**目标**：将 length 截断时的循环行为从"隐式依赖推断式逻辑"改为"显式决策 + 可观测 + 熔断保护"。

**当前实际行为**（在 `_handle_react` 中）：
- `response["tool_calls"]` 非空 → 进入工具执行分支（行为正确但隐式）
- `response["content"]` 非空且无 `tool_calls` → 直接作为 final_answer（可能是不完整的截断回答）

**改进点**（已在 B2 的 `_handle_react` 重构代码中一体实现，C1 是独立验证 + 测试补充）：
1. 用 `finish_reason == "length"` 显式判断
2. length + 无 tool_calls → 设置 `state.truncated = True`，`_build_react_response` 追加截断提示
3. length + 有 tool_calls → 记录 warning 日志 + 执行工具后继续
4. `state.length_recovery_attempts` 跨轮累计，≥3 时强制终止（防无限 length 循环）

**变更文件**：
- `agents/base.py`：`_build_react_response`（追加截断提示逻辑）
- `tests/`：新增 2 条测试用例

**新增测试**：
1. `test_length_with_tool_calls_continues_loop`：模拟 `finish_reason="length"` + tool_calls 非空 → 验证继续循环
2. `test_consecutive_length_triggers_circuit_breaker`：模拟连续 3 轮 length → 验证强制终止

**验收**：
- `finish_reason="length"` + 有 tool_calls → 显式日志 + 继续循环
- `finish_reason="length"` + 无 tool_calls → `truncated=True`，回答末尾有 `⚠️` 提示
- 连续 3 轮 length → 强制终止
- 新增 2 条测试 PASS

**估计改动量**：~20 行（`_build_react_response` 增强） + ~50 行测试

---

## 实施顺序建议

```
第 1 步：Phase A（A1+A2 一起做）
  └─ commit: "refactor(agent-loop): finish_reason 终止判断 + needsFollowUp 循环控制"
     改动：agents/base.py

第 2 步：Phase B.1
  └─ commit: "feat(agent-loop): 新增 LoopState 对象"
     改动：新增 agents/loop_state.py + 修改 agents/base.py

第 3 步：Phase B.2
  └─ commit: "refactor(agent-loop): 循环结构瘦身，200行 → 40行纯编排"
     改动：agents/base.py 重构

第 4 步：Phase C
  └─ commit: "fix(agent-loop): finish_reason=length 时循环语义对齐"
     改动：agents/base.py + tests/
```

每步完成后运行 `pytest tests/ -k "react" -v` 确保回归。

---

## 风险与回滚

| 风险 | 缓解措施 |
|------|---------|
| `finish_reason` 在不同 Provider 下语义不一致 | R-AL01 保留 `finish_reason is None` → Fallback 到 `tool_calls` 检查；值比较使用白名单（`"tool_calls"` / `"stop"` / `"length"` / `"content_filter"`），未知值视为 None |
| 部分 Provider 不返回 `finish_reason` 字段 | 当 `finish_reason is None` 时，回退到检查 `tool_calls` 是否存在——有则继续，无则终止（等价于当前推断式逻辑） |
| 重构破坏现有降级路径 | 每一步完成后运行 `pytest tests/ -k "react" -v` 确保回归 |
| LoopState 引入后与 Request 职责重叠 | LoopState 只放 loop-local 状态；Request 保持请求级状态（user_id、conv_id、scratchpad 等）不变 |
| 串行/并行工具拆分后行为差异 | 拆分时 `_build_tool_context(req)` 方法保持 context dict 完全不变；`partition_tool_calls` 逻辑不变 |
| `_append_assistant_message` 的 tool_calls 格式转换遗漏 | 该方法是原 `_handle_react` 中段代码的 1:1 提取，转换逻辑不新增不删除 |
