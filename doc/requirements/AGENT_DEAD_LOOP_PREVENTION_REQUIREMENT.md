# DocFlow Agent 死循环防护体系 — 需求规格

日期：2026-07-03

> 2026-07-15 实施状态：四类重复规则、明确 `repetition_detected` 终止原因、硬上限和部分结果保留均已落地；production 默认关闭，隔离开发环境已启用。1.3 节是 2026-07-03 的历史代码审计快照。

> 文档定位：从执行控制角度定义 DocFlow Agent 死循环（infinite loop）防护的完整需求。
> 核心命题：Agent 死循环本质是**执行控制失效**，不是推理错误。只要任务目标模糊、工具反馈重复、执行历史缺失或失败路径设计不完整，模型就容易反复尝试同一类动作。
> 与 `AGENT_LOOP_UPGRADE_REQUIREMENT.md` 的关系：后者关注 ReAct 循环的**结构优化**（finish_reason、needsFollowUp、LoopState），本文档关注循环的**安全防护**（上限、重复检测、终止分类、降级），两者正交但互补。
> 不负责：不展开具体代码实现；实现方案见 `../plans/AGENT_DEAD_LOOP_PREVENTION_PLAN.md`。

---

## 1. 需求背景

### 1.1 死循环的四类根因

| 根因 | 表现 | 本质 |
|------|------|------|
| 任务目标模糊 | 模型不清楚"做到什么程度算完成" | 缺少明确的完成标准 |
| 工具反馈重复 | 连续多次调用同一工具获得相似结果，模型以为"再试一次会有不同" | 缺少变化检测 |
| 执行历史缺失 | 模型不记得已经试过哪些路径，无法判断当前是否在重复 | 缺少历史感知 |
| 失败路径不完整 | 工具出错时只有"重试"一条路，没有降级/切换/报告机制 | 缺少失败策略 |

### 1.2 防护四维度

```
                    ┌──────────────────────────────┐
                    │      Agent 死循环防护体系       │
                    ├────────────┬────────────┬──────┤
                    │  硬上限控制  │  重复检测   │ ……   │
                    │  (兜底边界)  │ (变化感知)  │      │
                    ├────────────┴────────────┴──────┤
                    │  终止条件精细化                  │
                    │  (完成/失败/信息不足 三态区分)    │
                    ├─────────────────────────────────┤
                    │  失败恢复与降级                   │
                    │  (重试→切换→部分结果→人工接管)     │
                    └─────────────────────────────────┘
```

### 1.3 当前 DocFlow 各维度现状（基于代码审计，2026-07-03）

| 维度 | 状态 | 已有能力 | 关键缺口 |
|------|------|---------|---------|
| **硬上限控制** | ✅ 较完善 | MAX_REACT_STEPS=30, SUBAGENT_MAX_STEPS=20, CRITIC_MAX_REVISIONS=2, MAX_AGENT_TOOL_DEPTH=2, Token 预算 32768, 日预算告警 $50, 工具级 max_retries, 任务级 max_retries=3 | 部分默认值偏保守（如工具级 max_retries=0 不重试）；缺少 Max Token 消耗总量硬上限的循环级检查 |
| **重复检测** | ⚠️ 基础存在 | ToolTrace 完整记录每步工具名/参数/结果；DAG 自环检测；Skill 重复加载拦截 | **核心缺口：没有 ReAct 循环级的无进展检测**——不检测"连续 N 步调用同一工具、参数相似、无新增有效信息" |
| **终止条件** | ⚠️ 有框架 | final_answer 正常终止；max_steps 强制终止（带 force LLM）；参数缺失→追问 | **核心缺口：没有三态区分**——目前只有 success=True/False，无法区分"完成任务"、"任务失败"、"信息不足" |
| **失败恢复与降级** | ✅ 较好 | 三级降级链（FC→Planner→Direct）；工具自动恢复（RETRY/SWITCH_TOOL）；工具级 fallback 回调；上下文过长恢复；Critic 熔断；任务 dead_letter | **关键缺口：没有人工接管路径**——工具连续失败 N 次后没有自动升级到人工复核的机制 |

---

## 2. 需求列表

### R-DL01：ReAct 循环级重复检测（无进展检测）

**优先级**：P0（必须 — 核心缺口）

**描述**：在 `_handle_react` 循环中引入基于 `ToolTrace` 序列的重复模式检测。当检测到连续多步没有产生新增有效信息时，触发"切换策略或提前终止"。

**检测规则**：

| 规则 ID | 条件 | 动作 | 可配置项 |
|---------|------|------|---------|
| DL-SAME-TOOL | 连续 N 步调用同一工具名 | 记录 WARNING；若同时命中 DL-SAME-PARAMS → 触发 | `DEAD_LOOP_SAME_TOOL_THRESHOLD`（默认 3） |
| DL-SAME-PARAMS | 连续 N 步工具名相同 且 参数相似度 > 阈值 | 触发终止 | `DEAD_LOOP_SAME_PARAMS_THRESHOLD`（默认 2），相似度阈值 0.8 |
| DL-NO-NEW-INFO | 连续 N 步工具调用成功但 observation 摘要无实质性新内容（基于文本相似度或关键信息去重） | 触发终止 | `DEAD_LOOP_NO_NEW_INFO_THRESHOLD`（默认 3） |
| DL-ALL-FAIL | 连续 N 步工具调用全部失败 | 触发降级而非继续重试 | `DEAD_LOOP_ALL_FAIL_THRESHOLD`（默认 3） |

**检测时机**：每步工具执行完毕、ToolTrace 记录后，在下一轮 LLM 调用前执行检测。

**触发后的动作链**：
1. 记录 CRITICAL 日志（含触发规则、最近 N 步摘要）
2. 向消息窗口注入提示："你似乎陷入了重复模式。请换一种思路，或基于已有信息直接给出回答。"
3. 若提示后仍触发 → 强制终止，返回已有最佳结果 + `termination_reason = "repetition_detected"`

**验收标准**：
- [x] 新增 `agents/dead_loop_detector.py`，实现上述 4 条规则
- [x] 在 `_handle_react` 每步工具执行后调用检测
- [x] 首次触发时注入提示消息并允许继续 1 轮
- [x] 连续两次触发时强制终止
- [x] 所有阈值通过环境变量可配置
- [x] 新增测试：模拟同工具同参数循环、模拟无新信息循环、模拟全部失败循环
- [x] 现有 ReAct 测试全绿

**影响范围**：新增 `agents/dead_loop_detector.py`；修改 `agents/base.py` `_handle_react`

---

### R-DL02：终止状态三态区分

**优先级**：P0（必须 — 核心缺口）

**描述**：将 `AgentResponse` 的终止判断从二元（success=True/False）扩展为明确的终止原因枚举。

**TerminationReason 枚举**：

| 枚举值 | 含义 | 触发条件 | 对用户的表现 |
|--------|------|---------|------------|
| `TASK_COMPLETED` | 任务正常完成 | LLM 返回 final_answer（finish_reason="stop"） | 返回完整回答 |
| `TASK_PARTIAL` | 任务部分完成 | 达到 max_steps 后 force LLM 生成了回答 | 返回回答 + "⚠️ 回答可能不完整" |
| `TASK_FAILED` | 任务执行失败 | 工具持续报错、LLM 返回空响应、异常终止 | 返回错误信息 + 建议 |
| `INSUFFICIENT_INFO` | 信息不足无法完成 | 工具返回空结果且无其他工具可用；参数缺失且无法推断 | 返回追问，请用户补充信息 |
| `REPETITION_DETECTED` | 检测到重复模式 | R-DL01 规则触发 | 返回已有最佳结果 + "检测到重复模式，已提前终止" |
| `MAX_STEPS_REACHED` | 达到步数上限 | turn_count >= max_steps（且 force LLM 也失败） | 返回 "处理超时，请简化问题" |
| `CONTENT_FILTERED` | 内容被安全过滤 | finish_reason="content_filter" | 返回安全提示 |
| `CONTEXT_EXCEEDED` | 上下文超限 | 压缩后仍超模型限制 | 返回 "上下文过长，请缩小范围" |
| `CIRCUIT_BREAKER` | Critic/工具熔断 | 连续失败触发熔断 | 返回已有结果 + 熔断提示 |

**AgentResponse 扩展**：

```python
@dataclass
class AgentResponse:
    # ... 现有字段保持不变 ...
    termination_reason: "TerminationReason" = None  # 通过 __post_init__ 自动推导默认值
```
> **向后兼容设计**：`termination_reason` 默认为 `None`，在 `__post_init__` 中根据 `success` 字段自动推导——`success=True` → `TASK_COMPLETED`，`success=False` → `TASK_FAILED`。确保现有代码中所有 `AgentResponse(success=True/False)` 的调用无需修改。

**验收标准**：
- [x] 在 `agents/types.py`（已有文件）中新增 `TerminationReason` 枚举（9 个值）
- [x] `AgentResponse` 增加 `termination_reason` 字段（默认 `None`，通过 `__post_init__` 从 `success` 自动推导）
- [x] `_handle_react` 的所有终止路径设置正确的 `termination_reason`
- [x] `_handle_react_with_fallback` 的异常路径设置正确的 `termination_reason`
- [x] `_handle_direct` 设置正确的 `termination_reason`
- [x] 子 Agent（`subagent.py`）设置正确的 `termination_reason`
- [x] API 层（`api/main.py`）在响应中透传 `termination_reason`
- [x] 现有所有测试的 `AgentResponse` 断言兼容新字段

**影响范围**：`agents/types.py`（新增枚举）、`agents/base.py`（AgentResponse 扩展 + 所有终止路径）、`agents/subagent.py`、`api/main.py`、大量测试文件

---

### R-DL03：人工接管升级路径

**优先级**：P1（应该 — 关键缺口）

**描述**：当自动化恢复机制耗尽时，系统应能主动请求人工接管，而非无限重试或静默失败。

**升级条件**：

| 条件 | 阈值 | 配置项 |
|------|------|--------|
| 同一工具连续失败 | ≥ 3 次 | `ESCALATE_TOOL_FAIL_COUNT`（默认 3） |
| 自动恢复（RETRY + SWITCH_TOOL）耗尽 | 同一步骤已用过自动恢复 | 当前已有 `_auto_recover_used` |
| 子 Agent 全部失败 | 所有并行子 Agent 返回失败 | 无（直接触发） |
| Critic 连续不通过触发熔断 | ≥ CRITIC_CONSECUTIVE_FAIL | 已有 |

**升级动作**：
1. 生成升级请求（`EscalationRequest`），包含：
   - 原始请求摘要
   - 已执行的步骤和结果
   - 失败原因
   - 建议的人工处理方向
2. 存入 `EscalationManager` 的待处理队列（当前使用内存队列，后续可接入数据库持久化）
3. 向用户返回："此问题需要人工协助处理，已创建升级请求 #{id}。以下是已获取的部分结果：[...]"
4. 通过 Webhook/通知渠道告知管理员（可选）

**验收标准**：
- [x] 新增 `agents/escalation.py`，包含 `EscalationManager` + `EscalationRequest` 数据结构
- [x] 在 `_handle_react` 工具执行失败路径中检查升级条件
- [x] 升级后不阻塞当前请求，返回部分结果 + 升级通知
- [x] `EscalationManager` 支持查询待处理升级列表
- [x] 新增测试：模拟工具连续失败触发升级

**影响范围**：新增/修改 `agents/escalation.py`；修改 `agents/base.py` `_handle_react`；可选 `api/main.py` 新增升级查询接口

---

### R-DL04：硬上限审计与补全

**优先级**：P1（应该）

**描述**：对现有所有硬上限进行一次审计，确保每个可无限循环的路径都有明确的兜底边界，并补全缺失的上限。

**审计清单**：

| 检查点 | 当前上限 | 是否充分 | 建议 |
|--------|---------|---------|------|
| ReAct 步数 | MAX_REACT_STEPS=30 | ✅ 充分 | — |
| 子 Agent 步数 | SUBAGENT_MAX_STEPS=20 | ✅ 充分 | — |
| 子 Agent 超时 | SUBAGENT_TIMEOUT_SEC=120 | ✅ 充分 | — |
| Critic 修订轮次 | CRITIC_MAX_REVISIONS=2 | ✅ 充分 | — |
| Stop Hook 续接 | MAX_STOP_HOOK_CONTINUATIONS=1 | ✅ 充分 | — |
| 上下文压缩重试 | MAX_REACTIVE_RETRIES=1 | ✅ 充分 | — |
| **Token 消耗总量** | **无循环级检查** | ❌ 缺失 | 新增 `MAX_REACT_TOTAL_TOKENS`（默认 65536） |
| **工具调用总次数** | **无跨工具计数** | ❌ 缺失 | 新增 `MAX_TOTAL_TOOL_CALLS`（默认 50） |
| 任务重试次数 | max_retries=3 | ✅ 充分 | — |
| **工具级重试** | **max_retries=0** | ⚠️ 偏保守 | 建议默认改为 1（至少允许一次瞬时故障重试） |
| LLM 调用重试 | 3 次（_call_llm_with_tools 内部） | ✅ 充分 | — |
| Token 预算（单请求） | 32768 | ✅ 充分 | — |
| 输出 Token 预算 | 按 answer_mode（1200~8192） | ✅ 充分 | — |

**验收标准**：
- [x] 新增 `MAX_REACT_TOTAL_TOKENS` 环境变量支持，在 `_handle_react` 中跨轮累计 input+output tokens，超限时终止
- [x] 新增 `MAX_TOTAL_TOOL_CALLS` 环境变量支持，在 `_handle_react` 中跨轮累计工具调用次数，超限时终止
- [x] 工具级 `max_retries` 默认值从 0 改为 1
- [x] 新增加上两项的测试用例

**影响范围**：`agents/base.py`（`_handle_react`）、`mcp/tool_manager.py`（默认值）

---

### R-DL05：工具级降级增强 — 返回部分结果

**优先级**：P2（可以）

**描述**：当工具执行部分成功（如检索到 3/5 个目标文档）或超时但有中间结果时，应能返回部分结果而非标记为完全失败。

**当前痛点**：
- 工具只有 success=True/False
- 部分成功被当作完全失败，LLM 可能因此重复尝试
- 超时时中间结果被丢弃

**改进**：
- `ToolResult` / `UnifiedToolOutput`（工具结果数据结构）增加 `partial` 标志和 `partial_data` 字段
- 工具 handler 可在超时/部分失败时设置 `partial=True` 并附带已有结果
- 格式化时对部分结果加 `[部分结果]` 前缀

**验收标准**：
- [x] `ToolResult` 或 `UnifiedToolOutput` 增加 `partial: bool` 和 `partial_data` 字段
- [x] `_format_tool_result` 对 `partial=True` 的结果加前缀标记
- [x] 至少 1 个关键工具（如 `doc_search`）支持部分结果返回

**影响范围**：`mcp/unified_output.py`（UnifiedToolOutput）、`agents/base.py`（`_format_tool_result`）、`mcp/document_skills.py`（doc_search handler）

---

## 3. 非需求（明确不做）

| 特性 | 原因 |
|------|------|
| 基于 RL/学习的自适应阈值 | 当前先上固定规则，积累数据后再考虑自适应 |
| LLM 驱动的循环健康度评估（让 LLM 自己判断是否在重复） | 成本高、延迟大，且 LLM 自身可能在循环中不可靠 |
| 跨请求的 Agent 行为模式分析 | 属于可观测性/运维层面，独立专题 |
| 前端实时展示循环检测状态 | 独立前端需求 |

---

## 4. 与其他需求的关系

| 关联需求文档 | 关系 |
|-------------|------|
| `AGENT_LOOP_UPGRADE_REQUIREMENT.md` | **正交互补**。AL 系列关注循环结构（怎么控制继续/停止），DL 系列关注循环安全（怎么防止失控）。DL 系列中的 R-DL01（重复检测）和 R-DL02（三态终止）设计为**独立可实施**，不依赖 AL 先完成——`TerminationReason` 枚举在 `agents/types.py` 中独立定义，`DeadLoopDetector` 基于现有 `ToolTrace` 序列工作。两者最终的 `TerminationReason` 枚举可合并。 |
| `TOOL_ROBUSTNESS_REQUIREMENT.md` | R-DL04/DL05 涉及工具级重试和部分结果，与工具鲁棒性需求有交集 |
| `EXCEPTION_HANDLING_RECOVERY_REQUIREMENT.md` | R-DL03 人工接管是异常恢复链的最后一环 |
| `SKILL_CONFLICT_RESOLUTION_REQUIREMENT.md` | 不直接相关 |

---

## 5. 优先级总结

| 优先级 | 需求 | 核心价值 | 预计改动量 |
|--------|------|---------|-----------|
| **P0** | R-DL01 重复检测 | 填补最大安全缺口，直接防止最常见的死循环模式 | ~150 行新代码 + 测试 |
| **P0** | R-DL02 三态终止 | 让系统"知道为什么停"，为上层决策提供依据 | ~80 行修改 + 大量测试适配 |
| **P1** | R-DL03 人工接管 | 闭合失败恢复链的最后一环 | ~100 行新代码 + 测试 |
| **P1** | R-DL04 硬上限补全 | 消灭最后两个无上限路径 | ~30 行修改 + 测试 |
| **P2** | R-DL05 部分结果 | 减少误判失败导致的无效重试 | ~50 行修改 + 测试 |
