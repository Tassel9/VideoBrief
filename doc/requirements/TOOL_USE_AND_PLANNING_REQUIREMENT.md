# DocFlow 工具使用与规划增强 — 需求规格

日期：2026-06-10

> 2026-07-28 运行时同步：工具规划能力现由唯一 AgentHarness 组合；Router 选择 plan-and-solve 时按需创建 Supervisor。旧 `SUPERVISOR_ENABLED` 与旧 Orchestrator 路径已退役，正文中的相关内容仅作为历史需求基线。

> 文档定位：DocFlow 在"LLM 自主工具使用"和"动态规划"方面的完整需求定义、优先级排序和验收标准。
> 何时阅读：需要了解"当前与第5/6章最佳实践的差距"和"做到什么程度算完成"时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/TOOL_USE_AND_PLANNING_PLAN.md`。
> 前置分析：`第5/6章对照分析`（本次对话中已完成，结论记录于 §1）。

---

## 1. 需求背景

### 1.1 对照分析结论

经与《Building Effective Agents》第5章（工具使用 / Tool Use）和第6章（规划 / Planning）对照分析，DocFlow 当前实现存在以下结构性差距：

| 维度 | 第5/6章最佳实践 | DocFlow 现状 | 差距等级 |
|---|---|---|---|
| 工具选择机制 | LLM 理解工具描述后自主决定调用 | `ReActToolPlanner` 关键词规则匹配 | **严重** |
| 工具调用时机 | LLM 推理过程中动态调用 → 观察 → 再推理 | 请求开始前批量执行，结果一次性拼入 context | **严重** |
| 工具-规划一体化 | 规划指导工具调用，工具结果反馈规划 | 工具层（MCP）与 Agent 层（Orchestrator）完全断裂 | **严重** |
| 动态重规划 | 根据中间结果调整计划 | Supervisor 一次性分解，无观察-修订循环 | **严重** |
| 模型原生能力 | 使用 Function Calling / Tool Use API | 未使用任何模型原生 function calling | 高 |
| 执行策略路由 | 按复杂度自动选策略（Router Level 1 零延迟默认启用） | `ExecutionRouter` 需 `ROUTER_ENABLED` 环境变量开启 | 中 |
| Supervisor 任务分解 | 复杂任务按需触发 LLM 分解 | 需 `SUPERVISOR_ENABLED` 环境变量开启（设计上由 Router 按需触发，不全局默认） | 中 |
| 计划透明性 | 用户可审阅和修改执行计划 | 计划完全黑盒 | 中 |
| 工具调用可见性 | 用户看到 Agent 做了什么 | 工具轨迹存在但展示偏工程化（已有 `CHAT_RESPONSE_TRACE_REQUIREMENT.md` 跟踪） | 低 |

### 1.2 架构断裂示意

当前 DocFlow 存在两条独立且互不知晓的执行路径：

```text
路径 A（工具层）：                     路径 B（Agent 层）：
用户消息                               用户消息
  ↓                                      ↓
ReActToolPlanner（关键词匹配）          SupervisorAgent / 意图路由
  ↓                                      ↓
ReActToolExecutor（MCP 工具调用）       AgentOrchestrator._execute()
  ↓                                      ↓
ToolTrace / evidence_items              BaseAgent._call_llm()（无工具）
  ↓                                      ↓
format_context() 拼成文本 ──────────→  作为 context 传入 LLM
                                       （LLM 从未参与工具选择）
```

**核心症状**：LLM 收到的是一个"已经检索好的上下文文本"，而不是"一组可以自主决定调用的工具"。Agent 始终处于被动接收信息的角色，缺少第5章描述的"感知-决策-行动"闭环。

---

## 2. 需求列表

### R-TP01：LLM 驱动的工具选择（Function Calling）

**优先级**：P0（必须）

**描述**：用模型原生 Function Calling 能力替代当前 `ReActToolPlanner` 的关键词匹配。LLM 接收工具定义（名称、描述、参数 schema），基于用户请求自主决定是否调用工具、调用哪个工具、传什么参数。

**当前痛点**：
- `ReActToolPlanner.plan()` 用硬编码关键词集合（`SUMMARY_KEYWORDS`、`DOCUMENT_KEYWORDS` 等）判断意图
- 用户说"帮我看看这份文档讲了什么"不会触发 `doc_summarize`（因为不含"摘要"关键词）
- 用户说"检查一下有没有错"不会触发 `doc_proofread`（因为不含"纠错"关键词）
- 灵活性为零：新增工具必须修改关键词集合

**用户故事**：
- 作为用户，无论我用什么措辞表达需求，系统都能理解我的意图并选择合适的工具。
- 作为开发者，新增一个文档处理工具只需注册到 `MCPToolManager`，无需修改任何路由逻辑。

**验收标准**：
- [ ] Agent 的 system prompt 中注入可用工具列表（名称 + 描述 + 参数 schema），格式兼容 DeepSeek function calling
- [ ] LLM 在推理过程中自主决定调用工具，输出结构化 tool_call（而非依赖关键词匹配）
- [ ] 支持单次多工具并行调用（如同时 `doc_search` + `agent_memory_search`）
- [ ] 支持多轮工具调用（LLM 观察第一轮结果后决定是否需要第二轮）
- [ ] `ReActToolPlanner` 作为 fallback 保留：当 LLM function calling 不可用时（如模型不支持），自动降级到关键词匹配
- [ ] 新增工具只需在 `MCPToolManager` 注册，无需改动 planner/router 代码
- [ ] **按 Agent 类型过滤工具**：不同 Agent 看到不同的工具子集（如 `ReviewAgent` 可调用 `doc_search`（查找待审校段落）+ `doc_proofread`，但不应调用 `doc_summarize`；`TechnicalAgent` 可调用 `doc_search` + `doc_summarize` + `doc_keywords`，但不暴露 `doc_proofread`），避免模型在无关工具上浪费 token 或做出错误调用

---

### R-TP02：Agent 内 ReAct 观察-推理-行动闭环

**优先级**：P0（必须）

**描述**：将当前"先检索、后生成"的线性管道改造为 Agent 内部的 ReAct 循环。Agent 在推理过程中可以：观察已有上下文 → 推理是否需要更多信息 → 调用工具获取 → 观察工具结果 → 继续推理 → 最终生成回答。

**当前痛点**：
- 工具调用发生在 Agent 执行**之前**（`_run_react_tools()` → `orchestrator.run()`），Agent 收到的 context 是静态快照
- Agent 无法在推理中途说"这个信息不够，我再查一下"
- 如果第一轮检索不理想，没有机会补充检索

**用户故事**：
- 作为用户，当我问"文档 A 的接口定义是什么？和文档 B 比有什么差异？"时，Agent 应该先查 A、再查 B、然后对比，而不是一次性粗粒度检索。

**验收标准**：
- [ ] Agent 支持 `Thought → Action → Observation → Thought → ... → Final Answer` 循环
- [ ] 循环有最大步数限制（默认 5 步，可配置），防止无限循环
- [ ] 每步的 thought / action / observation 记录在 `ToolTrace` 中，前端可展示
- [ ] 循环在以下条件终止：(a) LLM 输出 final_answer（有文本内容且无 tool_calls），(b) 达到最大步数，(c) 连续 2 步无新工具调用（Phase 1 先实现 (a)(b)，(c) 作为 Phase 2 优化项）
- [ ] 工具调用失败时 Agent 能感知并决定重试/跳过/降级
- [ ] 与现有 `ReActToolExecutor` 的 ToolTrace 格式兼容

---

### R-TP03：工具层与 Agent 层统一

**优先级**：P0（必须）

**描述**：消除当前"工具层"和"Agent 层"之间的架构断裂。Agent 直接持有 `MCPToolManager` 引用，通过 function calling 协议调用工具。`AgentOrchestrator.run()` 不再需要前置 `_run_react_tools()`。

**当前痛点**：
- `api/main.py` 中 `document_chat` 先调 `_run_react_tools()` 再调 `_orchestrator.run()`
- 两套系统各自维护独立的 trace 和 context 格式
- `ReActExecutionResult.format_context()` 产生的是纯文本，LLM 无法区分"这是检索到的证据"和"这是我自己的推理"

**目标架构**：

```text
用户消息
  ↓
AgentOrchestrator.run()
  ↓
意图识别 → 路由到 Agent
  ↓
Agent.handle()
  ├─ Thought: 需要检索文档
  ├─ Action: doc_search("接口定义")
  ├─ Observation: [chunk_0, chunk_1, ...]
  ├─ Thought: 信息足够，开始回答
  └─ Final Answer: ...
  ↓
ToolTrace（统一审计轨迹）
```

**验收标准**：
- [ ] `MCPToolManager` 的工具列表可转换为 OpenAI/DeepSeek function calling 兼容的 tools 参数
- [ ] `BaseAgent` 新增 `_call_llm_with_tools()` 方法，支持传入 tools 并解析 tool_calls 响应
- [ ] `BaseAgent.handle()` 内置 ReAct 循环，`_execute()` → `_call_llm_with_tools()` → 解析 tool_calls → 执行工具 → 观察 → 循环
- [ ] `AgentOrchestrator.run()` 不再依赖前置 `_run_react_tools()`（旧路径保留为 fallback）
- [ ] `ReActToolPlanner` 和 `ReActToolExecutor` 保留但降级为"直接工具模式"的入口（用于非对话场景如 `/react/execute` API）
- [ ] 无需工具的 Agent（如 `EscalationAgent` 人工复核占位）自动跳过 ReAct 循环，走直接 LLM 调用路径

---

### R-TP04：动态重规划（Supervisor 观察-修订循环）

**优先级**：P1（重要）

**描述**：让 Supervisor 的 DAG 执行支持中间观察和动态调整。当一个子任务完成后，Supervisor 检查其结果，判断是否需要修订后续计划。

**当前痛点**：
- `SupervisorAgent.decompose()` 一次性输出 TaskPlan，DAGExecutor 原样执行
- 如果子任务 A 发现"文档缺少关键字段"，子任务 B 仍按原计划执行，不会调整
- 没有 Google DeepResearch 式的"识别知识缺口 → 补充查询"机制

**用户故事**：
- 作为用户，当我问"全面分析这份技术文档"时，Agent 应在分析过程中发现缺失信息时主动补充检索，而非基于不完整信息给出结论。

**验收标准**：
- [ ] DAGExecutor 支持 `checkpoint` 回调：每完成一个子任务，可选择性触发 Supervisor 重新评估剩余计划
- [ ] Supervisor 提供 `revise_plan()` 方法：基于已完成任务的结果，输出修订后的 TaskPlan
- [ ] 修订次数有上限（默认 2 次），防止无限重规划
- [ ] 简单任务不触发重规划（由 ExecutionRouter 判断）
- [ ] DAG 执行过程中 ToolTrace 持续追加，不丢失审计信息

---

### R-TP05：ExecutionRouter 默认启用 + Supervisor 按需触发

**优先级**：P1（重要）

**描述**：将 ExecutionRouter 从"可选增强"提升为"默认基础组件"，由其 Level 1 规则引擎（零延迟）处理所有请求的路由决策。Supervisor（任务分解）不作为全局默认——仅当 Router 判断请求复杂度达到 `PLAN_AND_SOLVE` 阈值时才触发，避免简单问候也走 LLM 分解。

> **设计修正（2026-06-10 审查）**：原需求写"Supervisor 默认启用"存在逻辑矛盾——Supervisor 的 LLM 分解每次调用增加 ~1-2s 延迟，如果默认启用，"你好"也会触发一次 LLM 调用。正确做法是 **Router 默认启用（Level 1 规则引擎 < 1ms）、Supervisor 由 Router 按需触发**。

**当前痛点**：
- `ExecutionRouter` 和 `SupervisorAgent` 需分别设置环境变量 `ROUTER_ENABLED` 和 `SUPERVISOR_ENABLED`
- 默认路径（未设置环境变量）走的是简化版意图路由 + 关键词协作检测，未使用两级复杂度评估
- 设计意图（根据复杂度自动选策略）与实际行为（永远走默认路径）不一致

**验收标准**：
- [ ] `ExecutionRouter` 在 `AgentOrchestrator` 初始化时默认启用（无需环境变量），其 Level 1 规则引擎对所有请求生效
- [ ] `SupervisorAgent` 保持按需创建（由 Router 的 `PLAN_AND_SOLVE` 策略触发），不作为全局默认初始化
- [ ] 简单查询（问候、短消息）经 Router Level 1 评估后走 `DIRECT_TOOL`，零额外 LLM 调用
- [ ] LLM 调用失败时 Router 自动降级到规则引擎 / 单 Agent 模式
- [ ] 可通过环境变量显式禁用 Router（`ROUTER_ENABLED=0`），Supervisor 仍可通过 `SUPERVISOR_ENABLED=1` 手动启用
- [ ] 端到端延迟不因 Router 默认启用而显著增加（P50 增量 < 1ms，因为 Level 1 是纯规则匹配）

---

### R-TP06：执行计划用户可见

**优先级**：P2（期望）

**描述**：当使用 Supervisor 进行任务分解时，将生成的执行计划呈现给用户，支持用户审阅和确认（可选）。

**用户故事**：
- 作为用户，当系统需要多步分析时，我希望看到"我将按以下步骤处理：1. 分析文档结构 → 2. 提取关键技术点 → 3. 检查格式问题"，并在确认后开始执行。
- 作为高级用户，我希望能修改或跳过某些步骤。

**验收标准**：
- [ ] `trace_summary` 中新增 `plan` 字段：当使用 Supervisor 时，返回子任务列表摘要
- [ ] 前端在助手消息气泡中展示"执行计划"折叠区（类似 `CHAT_RESPONSE_TRACE_REQUIREMENT.md` 的执行记录区）
- [ ] 计划展示包含：步骤序号、Agent 名称、任务描述、依赖关系
- [ ] 用户可在发送消息时通过 `confirm_plan: bool` 参数选择"先审阅计划再执行"模式（Phase 2）
- [ ] 计划审阅模式的用户交互不阻塞后续消息流

---

### R-TP07：工具定义标准化与能力声明

**优先级**：P2（期望）

**描述**：将 `MCPToolManager` 中的工具定义统一转换为 OpenAI/DeepSeek function calling 兼容格式，并支持工具能力声明的自动生成。

**验收标准**：
- [ ] `Tool.to_function_definition()` 方法：将 Tool 的 schema 转换为 `{"type": "function", "function": {"name": ..., "description": ..., "parameters": ...}}` 格式
- [ ] `MCPToolManager.get_function_definitions()` 方法：返回所有已注册工具的 function calling 定义列表
- [ ] 工具 description 自动从 Tool 元数据生成，限制在 1024 字符以内
- [ ] 参数 schema 兼容 JSON Schema draft-07
- [ ] `/skills` API 返回的 skill 列表中包含 function calling 格式的定义（可选字段）

---

## 3. 非功能需求

### 3.1 性能

| 指标 | 目标 | 测量方式 |
|---|---|---|
| ReAct 循环单步延迟 | < 500ms（不含 LLM 推理时间） | ToolTrace.latency_ms |
| Function calling 响应解析 | < 50ms | 代码埋点 |
| Router Level 1 规则评估 | < 1ms | 代码埋点 |
| Router 默认启用后 P50 端到端延迟增量 | < 1ms（Level 1 纯规则） | `/monitor` metrics |
| 最大 ReAct 步数 | 5（可配置） | `MAX_REACT_STEPS` 环境变量 |

### 3.2 兼容性

| 要求 | 说明 |
|---|---|
| 向后兼容 | 旧 API 端点（`/react/plan`、`/react/execute`、`/documents/chat`）行为和响应格式不变 |
| 降级路径 | Function calling 不可用时 → 自动降级到关键词 planner |
| 模型兼容 | 同时支持 DeepSeek（当前）和 OpenAI 兼容的 function calling 格式 |
| 环境变量 | 新增配置项有合理默认值，不配置也能正常运行 |

### 3.3 可观测性

| 要求 | 说明 |
|---|---|
| Trace 完整性 | 每次工具调用（含 function calling 触发的）都记录 ToolTrace |
| ReAct 步骤可见 | 前端可展示 Agent 的 Thought → Action → Observation 轨迹 |
| 降级告警 | function calling 降级到关键词匹配时记录 WARNING 日志 |
| 成本追踪 | ReAct 循环中的每次 LLM 调用纳入 CostTracker |

---

## 4. 优先级排序

```text
Phase 1（P0 — 核心闭环）：R-TP01 + R-TP02 + R-TP03
  → 让 Agent 真正能"自主使用工具"
  → 这是从"确定性管道"到"自主智能体"的关键一跃

Phase 2（P1 — 规划增强）：R-TP04 + R-TP05
  → Supervisor 动态重规划 + Router 默认启用（Supervisor 由 Router 按需触发）
  → 让复杂任务真正受益于规划能力，同时保持简单查询零开销

Phase 3（P2 — 体验优化）：R-TP06 + R-TP07
  → 计划可见 + 工具定义标准化
  → 提升用户信任感和开发者体验
```

---

## 5. 与现有需求的关系

| 现有需求/文档 | 与本需求的关系 |
|---|---|
| `MULTI_AGENT_COLLABORATION_REQUIREMENT.md` R-MA02（LLM Supervisor） | 本需求 R-TP04 在此基础上增加动态重规划能力 |
| `MULTI_AGENT_COLLABORATION_REQUIREMENT.md` R-MA04（ExecutionRouter） | 本需求 R-TP05 将 Router 从可选提升为默认（Level 1 规则引擎），Supervisor 保持由 Router 按需触发 |
| `MULTI_AGENT_COLLABORATION_REQUIREMENT.md` R-MA05（Agent-as-Tool） | 本需求 R-TP01 提供底层 function calling 基础，Agent-as-Tool 可复用 |
| `CHAT_RESPONSE_TRACE_REQUIREMENT.md`（执行轨迹可见性） | 本需求 R-TP06 在此基础上增加"计划可见性"；R-TP02 增加 ReAct 步骤可见 |
| `TOOL_USE_AND_PLANNING_PLAN.md` | 本需求的实施方案 |

---

## 6. 不做的事（明确边界）

- **不做**完整的 LangChain / CrewAI 迁移 —— DocFlow 保持轻量自研框架
- **不做**多轮对话中的跨请求工具状态持久化 —— 每次请求独立
- **不做**工具市场 / 插件系统 —— 工具由开发者通过代码注册
- **不做**Streaming function calling —— Phase 1 先做非流式，后续再考虑
- **不做**工具的自动发现和注册 —— 保持显式注册的确定性
- **不做**ReAct 步骤的实时流式推送（SSE）—— 使用现有轮询/同步返回机制

---

## 7. 术语定义

| 术语 | 定义 |
|---|---|
| Function Calling | LLM 原生能力：模型输出结构化 tool_call 而非自由文本，指定要调用的函数名和参数 |
| ReAct 循环 | `Thought → Action → Observation → Thought → ... → Final Answer` 的交替推理-行动模式 |
| 工具层 | `MCPToolManager` + `ReActToolPlanner` + `ReActToolExecutor` 组成的工具管理/执行模块 |
| Agent 层 | `AgentOrchestrator` + `BaseAgent` 子类组成的 Agent 路由/执行模块 |
| 确定性管道 | 不依赖 LLM 做路由/工具选择决策，按预设规则线性执行的流程 |
| 自主智能体 | LLM 在推理过程中自主决定工具选择和执行策略的系统 |
