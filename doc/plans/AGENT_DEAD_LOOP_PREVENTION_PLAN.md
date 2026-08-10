# DocFlow Agent 死循环防护体系 — 实施方案

日期：2026-07-03

> 2026-07-15 状态更新：R-DL01 重复检测、R-DL02 `termination_reason`、既有硬上限和部分结果保留已落地并有自动化回归；production 默认关闭，隔离开发栈通过 `DEAD_LOOP_DETECTION_ENABLED=1` 及 `3/2/3/3` 阈值启用。本文后续“未实施”描述保留为 2026-07-03 方案基线，不再代表当前运行状态。

> 文档定位：Agent 死循环（infinite loop）防护的完整实施方案、改动清单和测试策略。
> 何时阅读：查阅技术方案细节、改动文件和测试策略时阅读。
> 不负责：不展开需求背景和验收标准；需求定义看 `../requirements/AGENT_DEAD_LOOP_PREVENTION_REQUIREMENT.md`。

---

## 1. 实施总览

```
Phase 1（P0）: 🟢 R-DL02 三态终止 + R-DL01 重复检测（核心安全缺口）
Phase 2（P1）: 🟢 R-DL04 硬上限补全 + R-DL03 人工接管（恢复链闭合）
Phase 3（P2）: 🟢 R-DL05 工具部分结果增强（工具体验优化）
```

> **历史状态（2026-07-03）**：当时全部需求未实施；当前状态以上方 2026-07-15 更新为准。
>
> 与 `AGENT_LOOP_UPGRADE_PLAN.md` 的关系：后者关注 ReAct 循环的**结构优化**（while 替代 for、LoopState 对象、finish_reason 驱动），本计划关注循环的**安全防护**（上限检测、重复终止、升级路径），两者正交互补。**本计划的 R-DL01/02 设计为独立可实施，不依赖 Loop 升级先完成**。

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |

---

## 3. Phase 1（P0）：三态终止 + 重复检测

### 3.1 R-DL02：终止状态三态区分（先做 — 后续依赖）

**技术方案**：

在 `agents/types.py` 中新增 `TerminationReason` 枚举（9 个值），在 `AgentResponse`（`agents/base.py`）中增加 `termination_reason` 可选字段，通过 `__post_init__` 从 `success` 字段自动推导默认值以保证**完全向后兼容**。

```python
# agents/types.py 新增
class TerminationReason(Enum):
    TASK_COMPLETED      = "task_completed"       # 正常完成
    TASK_PARTIAL        = "task_partial"         # 部分完成（max_steps 后 force LLM 成功）
    TASK_FAILED         = "task_failed"          # 执行失败
    INSUFFICIENT_INFO   = "insufficient_info"    # 信息不足
    REPETITION_DETECTED = "repetition_detected"  # R-DL01 触发
    MAX_STEPS_REACHED   = "max_steps_reached"    # 步数上限且 force LLM 也失败
    CONTENT_FILTERED    = "content_filtered"     # 安全过滤
    CONTEXT_EXCEEDED    = "context_exceeded"     # 上下文超限
    CIRCUIT_BREAKER     = "circuit_breaker"      # 熔断

# agents/base.py AgentResponse 扩展
@dataclass
class AgentResponse:
    # ... 现有字段保持不变 ...
    termination_reason: Optional["TerminationReason"] = None

    def __post_init__(self):
        if self.termination_reason is None:
            self.termination_reason = (
                TerminationReason.TASK_COMPLETED if self.success
                else TerminationReason.TASK_FAILED
            )
```

**`_handle_react` 中 6 处终止路径**需显式设置非默认值：
- max_steps 后 force LLM 成功 → `TASK_PARTIAL`
- max_steps 后 force LLM 也失败 → `MAX_STEPS_REACHED`
- finish_reason="content_filter" → `CONTENT_FILTERED`
- 上下文超限恢复失败 → `CONTEXT_EXCEEDED`
- Critic 熔断 → `CIRCUIT_BREAKER`
- R-DL01 触发 → `REPETITION_DETECTED`

**改动文件**（~60 行修改 + ~80 行测试）：

| 文件 | 改动 | 行数 |
|------|------|------|
| `agents/types.py` | 新增 `TerminationReason` 枚举（9 值） | +15 |
| `agents/base.py` | `AgentResponse` 增加字段 + `__post_init__`；`_handle_react` 6 处终止路径；`_handle_direct` 1 处 | +35 |
| `agents/subagent.py` | `spawn_subagent` 透传 | +3 |
| `api/main.py` | chat 响应增加字段 | +6 |
| `tests/test_termination_reason.py` | **新增** — 6 种终止场景 + 向后兼容推导 | +80 |

---

### 3.2 R-DL01：ReAct 循环级重复检测（无进展检测）

**技术方案**：

新增 `agents/dead_loop_detector.py`，实现纯函数式 `DeadLoopDetector`。在 `BaseAgent._handle_react()` 的每轮工具执行后插入 `detector.check()` 调用。

```
_handle_react 循环体内:
  ├─ response = _call_llm_with_tools(...)
  ├─ if no tool_calls: break  # 正常终止
  ├─ _execute_tool_calls(...) → 生成 ToolTrace
  ├─ DeadLoopDetector.check(tool_traces[-N:])  ← 新增
  │   ├─ 未触发: continue
  │   ├─ 首次触发: 注入自救提示 → continue
  │   └─ 二次触发: 强制终止 → termination_reason=REPETITION_DETECTED
  └─ continue
```

**4 条检测规则**（按优先级排序）：

| 优先级 | 规则 ID | 条件 | 阈值（环境变量） |
|--------|---------|------|-----------------|
| 1 | DL-SAME-PARAMS | 连续 N 步同工具 + 参数相似度 > 0.8 | `DEAD_LOOP_SAME_PARAMS_THRESHOLD=2` |
| 2 | DL-NO-NEW-INFO | 连续 N 步成功但 observation 无新增句（≥20 字） | `DEAD_LOOP_NO_NEW_INFO_THRESHOLD=3` |
| 3 | DL-ALL-FAIL | 连续 N 步全部失败 | `DEAD_LOOP_ALL_FAIL_THRESHOLD=3` |
| 4 | DL-SAME-TOOL | 连续 N 步调用同一工具名 | `DEAD_LOOP_SAME_TOOL_THRESHOLD=3` |

**参数相似度**采用字符级 Jaccard：对常见查询字段（query, filename, doc_id）做归一化后计算交集/并集比。

**双阶段响应**：
1. 首次触发 → 向 messages 注入 `[系统提示] 检测到重复模式（{规则}）：{详情}。请换一种思路…`，允许继续 1 轮
2. 连续二次触发 → 强制终止，返回已有最佳结果 + `termination_reason=REPETITION_DETECTED`

**改动文件**（~150 行新代码 + ~150 行测试）：

| 文件 | 改动 | 行数 |
|------|------|------|
| `agents/dead_loop_detector.py` | **新增** — DeadLoopDetector + DeadLoopCheckResult + 4 条规则 + 参数相似度 | +120 |
| `agents/base.py` | `_handle_react` 插入检测调用 + 双阶段响应 | +30 |
| `.env.example` | 新增 `DEAD_LOOP_DETECTION_ENABLED` + 4 个阈值变量 | +5 |
| `tests/test_dead_loop_detector.py` | **新增** — 4 条规则各 3 case + 集成 2 case | +150 |

**向后兼容**：默认不启用（`DEAD_LOOP_DETECTION_ENABLED=0`），不影响现有测试。

---

## 4. Phase 2（P1）：硬上限补全 + 人工接管

### 4.1 R-DL04：硬上限审计与补全

**补全 2 个缺失的循环级上限 + 1 个默认值调整**：

| 项 | 环境变量 | 默认值 | 实现 |
|----|---------|--------|------|
| ReAct 跨轮 Token 总量 | `MAX_REACT_TOTAL_TOKENS` | 65536 | `_handle_react` 循环内累计 input+output tokens |
| 跨轮工具调用总次数 | `MAX_TOTAL_TOOL_CALLS` | 50 | `_handle_react` 循环内累计所有工具调用 |
| 工具级默认重试 | — | 0→1 | `mcp/tool_manager.py` 默认值 |

**改动文件**（~21 行修改 + ~30 行测试）：

| 文件 | 改动 | 行数 |
|------|------|------|
| `agents/base.py` | 两个累计器 + 超限检查 | +20 |
| `mcp/tool_manager.py` | max_retries 默认值 | ±1 |
| `.env.example` | 新增 `MAX_REACT_TOTAL_TOKENS`、`MAX_TOTAL_TOOL_CALLS` | +3 |
| `tests/test_dead_loop_detector.py` | 新增 2 上限 case | +30 |

---

### 4.2 R-DL03：人工接管升级路径

**技术方案**：

新增 `agents/escalation.py`（轻量级内存升级队列 + EscalationRequest 数据结构），在 `_handle_react` 工具失败路径中，当自动恢复耗尽时触发升级。

**EscalationManager**：
- `create()` — 生成升级请求（含原始请求摘要、已执行步骤、失败原因）
- `list_pending()` — 查询待处理列表（用于管理接口）
- `acknowledge()` / `resolve()` — 状态管理
- 升级不阻塞当前请求：记录后立即向用户返回部分结果 + 升级编号

**3 个触发路径**：
1. 同一工具连续失败 ≥ 3 次 + 自动恢复已用 → `_handle_react` 工具失败路径
2. 所有可用工具均失败 → `_handle_react` 工具选择阶段
3. DAG 子任务全部失败 → `AgentOrchestrator._run_with_supervisor()`

**改动文件**（~100 行新代码 + ~80 行测试）：

| 文件 | 改动 | 行数 |
|------|------|------|
| `agents/escalation.py` | **新增** — EscalationManager + EscalationRequest | +60 |
| `agents/base.py` | 工具失败路径插入升级检查 | +25 |
| `agents/orchestrator.py` | 注入 + DAG 全失败升级 | +15 |
| `.env.example` | 新增 `ESCALATE_TOOL_FAIL_COUNT` | +2 |
| `tests/test_escalation.py` | **新增** | +80 |

---

## 5. Phase 3（P2）：工具部分结果增强

### 5.1 R-DL05：工具级降级增强 — 返回部分结果

在 `UnifiedToolOutput`（`mcp/unified_output.py`）增加 `partial: bool` + `partial_data` 字段；`_format_tool_result()`（`agents/base.py`）对部分结果加 `[部分结果]` 前缀；`doc_search` 工具 handler（注册于 `mcp/document_skills.py`）作为首个接入工具。

**改动文件**（~24 行修改 + ~25 行测试）：

| 文件 | 改动 | 行数 |
|------|------|------|
| `mcp/unified_output.py` | 新增 2 字段 | +4 |
| `agents/base.py` | `_format_tool_result` 部分结果前缀 | +5 |
| `mcp/document_skills.py` | doc_search 工具 handler 支持部分结果返回 | +15 |
| `tests/test_tool_result_store.py` | 新增 2 case | +25 |

---

## 6. 测试策略

| 测试文件 | 覆盖 | 估计用例数 |
|---------|------|-----------|
| `tests/test_termination_reason.py` | **新增** — 6 种场景 + `__post_init__` 推导 | 8 |
| `tests/test_dead_loop_detector.py` | **新增** — 4 规则 × 3 case + 集成 + 2 上限 case（Phase 2 追加） | 16 |
| `tests/test_escalation.py` | **新增** — 创建/队列/状态流转 | 6 |
| `tests/test_tool_result_store.py` | 修改 — 部分结果格式化 | 2 |
| 回归 | 全量 `tests/` | 全绿 |

---

## 7. 文件变更总表

| 文件 | 操作 | Phase | 行数 |
|------|------|-------|------|
| `agents/types.py` | 修改 | Phase 1 | +15 |
| `agents/dead_loop_detector.py` | **新增** | Phase 1 | +120 |
| `agents/escalation.py` | **新增** | Phase 2 | +60 |
| `agents/base.py` | 修改 | Phase 1/2/3 | +115 |
| `agents/subagent.py` | 修改 | Phase 1 | +3 |
| `agents/orchestrator.py` | 修改 | Phase 2 | +15 |
| `mcp/unified_output.py` | 修改 | Phase 3 | +4 |
| `mcp/tool_manager.py` | 修改 | Phase 2 | ±1 |
| `mcp/document_skills.py` | 修改 | Phase 3 | +15 |
| `api/main.py` | 修改 | Phase 1 | +6 |
| `.env.example` | 修改 | Phase 1/2 | +10 |
| `tests/test_termination_reason.py` | **新增** | Phase 1 | +80 |
| `tests/test_dead_loop_detector.py` | **新增** | Phase 1/2 | +180 |
| `tests/test_escalation.py` | **新增** | Phase 2 | +80 |
| `tests/test_tool_result_store.py` | 修改 | Phase 3 | +25 |
| **合计** | **5 新增 / 10 修改** | | **~729 行** |

---

## 8. 实施顺序与依赖

```
Phase 1（P0）— 独立可实施
  ├─ R-DL02 三态终止（先做：R-DL01 依赖其 TerminationReason 枚举）
  └─ R-DL01 重复检测（依赖 R-DL02 的枚举，但通过 DEAD_LOOP_DETECTION_ENABLED 可独立开关）

Phase 2（P1）— 依赖 Phase 1 对 _handle_react 结构的理解
  ├─ R-DL04 硬上限补全（改动最小，先做）
  └─ R-DL03 人工接管（需要理解工具失败路径）

Phase 3（P2）— 独立，建议最后做
  └─ R-DL05 部分结果
```

**每个 Phase 的验收门禁**：
1. 新增测试全部 `PASS`
2. 全量回归 `python -m pytest tests/ -q` 无破坏
3. `python -m compileall agents mcp core` 编译通过
4. `.env.example` 新增环境变量已同步
