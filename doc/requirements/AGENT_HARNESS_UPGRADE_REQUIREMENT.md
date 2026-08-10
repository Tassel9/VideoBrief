# DocFlow Agent Harness 统一运行时与变更验证——需求规格

日期：2026-07-28
状态：核心工程已实施并通过单元测试；生产 Shadow/Canary 与性能基线待执行

> 2026-07-28 实施更新：唯一 `AgentHarness`、类型化 Middleware、CapabilitySnapshot、durable HITL 恢复接入、记忆命名空间隔离、Change Validation Harness 与旧资产退役门禁已经落地；关系事实源仍为 MySQL 8.4。文中“当前差距”保留为实施前基线，不代表当前代码状态。

> 2026-07-28 架构复审：目标态必须只有一套可执行 Agent Runtime。现有 Orchestrator、Hook、legacy API/配置只作为迁移输入，不作为新版本内的长期 Adapter 或回退实现；升级完成前必须删除旧代码并完成状态/记忆白名单迁移与旧命名空间清退。

> 文档定位：定义 DocFlow 如何把现有 Orchestrator、EvidenceBoard、Hook、MCP 工具、HITL、Memory、Trace 与 Evaluation 收敛为统一的 Agent Harness，并建立“变更识别 → 影响分析 → Eval 选择 → 对照执行 → 发布门禁”的验证闭环。
> 对应实施计划：`../plans/AGENT_HARNESS_UPGRADE_PLAN.md`。
> 口径约束：本文同时保留实施前基线与目标契约；当前已落地能力、默认开关和发布状态以第 13 节、代码、`../README.md` 与 `../IMPLEMENTATION_TRACKER.md` 为准。

---

## 1. 决策摘要

DocFlow 已具备 Agent Loop、多 Agent、工具权限、HITL、长任务恢复、上下文压缩、Prompt 治理、Trace 草案和多套评测能力，但这些能力目前分布在不同入口、对象和脚本中，尚未形成一个稳定的 Harness Contract。

本次升级采用“双层 Harness”设计：

1. **Agent Runtime Harness**：为 API、Gateway、Worker、Scheduler 和 Eval Runner 提供统一入口，固定一次 Run 的身份、能力快照、生命周期、权限、预算、事件与结果契约。
2. **Change Validation Harness**：将 Git diff 或人工 ChangeSet 映射到受影响能力和 Eval Task，执行基线/候选对照，输出可审计 GateDecision。

目标闭环：

```text
运行时：
HarnessRequest
  → Preflight / CapabilitySnapshot
  → AgentHarness Planner / Router
  → Direct / Bounded ReAct / EvidenceBoard Strategy
  → Model / Tool / HITL / Checkpoint 生命周期
  → HarnessOutcome + Trace/Artifact refs

变更验证：
Git diff / Manual ChangeSet
  → ImpactAnalyzer
  → EvalRegistry
  → EvalPlan
  → Baseline/Candidate Execution
  → ValidationReport
  → PASS / WARN / BLOCK / INSUFFICIENT_EVIDENCE
```

Harness 不是新的“总控 Agent”，也不是将所有业务状态搬到一张表。它是唯一运行时控制面，负责统一契约、生命周期、执行边界与验证门禁；EvidenceBoard、MCPToolManager、HITL 等领域组件继续拥有各自状态，但不得再存在可绕过 Harness 的第二套 Orchestrator 或旧入口。

---

## 2. 外部实现调研与可借鉴机制

本节只记录官方仓库或官方文档能够确认的机制，不把外部项目能力写成 DocFlow 当前能力。

| 项目 | 官方实现体现 | DocFlow 借鉴点 | 不直接照搬 |
|---|---|---|---|
| Hermes Agent | 提供 `pre_tool_call`、`post_tool_call`、`pre_llm_call`、Session 边界等生命周期 Hook；Memory Provider 具备 prefetch、turn sync、pre-compress、session-end 等接口 | 扩展当前五类 Hook 为覆盖 Run/Model/Tool/HITL/Checkpoint 的类型化 Middleware；安全决策必须位于工具实际执行前 | 不把所有 Hook 异常都按同一种 fail-open 规则处理；策略型 Hook 必须 fail-closed |
| OpenHarness | 以 RuntimeBundle/QueryEngine 为统一入口，将 Agent Loop、工具、权限、Hook、Skill、Memory、MCP、Task 和 Coordinator 组合为一个运行时；工具链明确执行“Permission → Hook → Execute → Hook” | 建立稳定 `AgentHarness Runtime` API 和固定工具网关顺序；能力按子系统组合而非继续散落在入口代码中 | 不复制其 CLI/TUI 或工具数量；DocFlow 保留文档业务 API 和现有 ToolManager |
| OpenAI Agents SDK | Runner 统一循环、RunConfig、Session、Guardrail、Lifecycle Hook、Handoff 与 Trace；对客户端 Session 和服务端会话状态有明确互斥边界 | 统一 RunConfig/Outcome，固定会话持久化策略，避免多套 History 同时注入；Run 级配置不修改共享 Agent 实例 | 不绑定特定模型供应商或托管 Trace 后端 |
| LangGraph | 将 Framework、Runtime、Harness 分层；Checkpointer 按步骤保存状态，Interrupt 使用同一 thread 恢复，并要求重放路径幂等 | 将“可暂停、可恢复、可重放”作为 Harness 运行时能力；副作用使用幂等键和 ledger，恢复同一 Run | 不引入图 API 作为 DocFlow 领域模型；EvidenceBoard 仍保持框架无关 |
| Inspect AI | Eval Task 明确组合 Dataset、Solver、Scorer，并记录 Run Config、限制、Sandbox、样本与聚合日志 | 建立版本化 EvalRegistry/EvalDescriptor；任务、数据集、评分器、限制和产物均可追溯 | 首期不要求迁移全部现有评测到 Inspect；先做适配器 |
| Promptfoo | 支持 Prompt 变更触发 before/after 对照、PR 报告和 CI 质量门禁 | 借鉴“变更触发 + 对照评测 + 门禁报告”模式 | DocFlow 首版继续使用 Python CLI，不增加 Node/Bun 运行时前置依赖 |

由这些项目可以归纳出成熟 Harness 的共同结构：

- 一个稳定的 Run/Session 入口，而不是每个 API 自行拼装执行链；
- 模型调用、工具调用、暂停恢复和最终收口之间存在可拦截、可排序的生命周期点；
- 权限和策略由确定性代码在执行边界强制，不依赖 Prompt 自觉；
- 状态、事件、Artifact、配置版本和评测结果能够关联到同一 Run；
- Eval 是版本化任务，不是散落脚本；变更只有通过相应门禁后才可改变默认行为。

---

## 3. DocFlow 当前基线与结构性差距

### 3.1 可直接复用的能力

| 能力 | 当前实现 | Harness 中的定位 |
|---|---|---|
| Agent 路由与执行 | `agents/orchestrator.py`、`agents/agent_orchestrator.py`、`agents/base.py`、`ExecutionRouter` | 提取已验证的规划、路由和有界 Loop 能力迁入唯一 AgentHarness；切换后删除旧 Orchestrator 模块、重复类型和导入路径 |
| 动态多 Agent 协作 | `agents/coordination/`、EvidenceBoard | 作为 AgentHarness 的复杂任务 Strategy，保留 WorkItem/Artifact/Review 权威状态，但不能作为绕过 Harness 的独立入口 |
| 工具管理 | `mcp/tool_manager.py` | 作为唯一工具注册和执行网关，Harness 不旁路执行工具 |
| 生命周期 Hook | `agents/hooks.py` | 逐项迁移为类型化 Middleware；切换时删除旧事件 API 和兼容适配，不保留双注册/双执行 |
| 权限与审批 | Permission Hook、`agents/approval_lifecycle.py`、`agents/hitl/` | 作为 deterministic gate 与 durable interrupt/resume 后端 |
| 长任务与恢复 | `agents/task_system.py`、`agents/scheduler.py`、HITL checkpoint | 复用任务状态、租约、恢复和执行账本语义 |
| 上下文与记忆 | Redis/MySQL/ChromaDB 相关模块、ContextCompactor | 由 Harness 固定本次 Run 的 ContextPolicy；升级仅白名单迁移可验证记忆，旧缓存、摘要、向量和 checkpoint 命名空间必须隔离并清退 |
| Prompt/模型治理 | PromptRegistry、PromptExperimentManager、ModelRegistry | 进入 CapabilitySnapshot，禁止恢复 Run 静默漂移版本 |
| Trace | `route_trace`、`ToolTrace`、HITL/EvidenceBoard event；结构化 Trace 需求已定稿但未实施 | Harness 只定义 EventSink 接口并依赖统一 Trace，不新建第二套事件事实源 |
| Eval | `evaluation/evaluator.py`、Prompt Eval、RAG Eval、Document Benchmark、Release Ledger | 通过 Eval Adapter 注册到统一 EvalRegistry |

### 3.2 当前主要差距

1. **入口不统一**：API、Gateway、Scheduler、Worker 和 Eval Runner 可以用不同方式组装 Router、Memory、Tool、Hook 与 Trace。
2. **运行契约不统一**：`Request`、`OrchestratorResult`、HITL Run、EvidenceBoard Run、Task Run 和 Eval Log 之间缺少统一投影与能力快照。
3. **Hook 覆盖和语义有限**：当前主要覆盖 Agent 与 Tool，缺少 Model、Context、Checkpoint、Interrupt、Resume、Finalize 等事件；异常默认隔离会使安全策略存在 fail-open 风险。
4. **恢复时版本可能漂移**：Run 恢复需要明确固定实际模型、Prompt、Skill、Tool Schema、Policy 与索引版本，而不是只依赖当前进程配置。
5. **评测体系分散**：Prompt、RAG、文档、HITL 和基线评测拥有各自脚本与报告，缺少统一 Task 描述、Owner、触发范围和 Gate 输出。
6. **无通用变更影响分析**：当前 CI 主要依赖静态路径过滤；不存在 `Git diff → 受影响能力 → Eval Task` 的通用映射。
7. **评测完整性缺少独立保护**：若被测实现同时修改数据集、评分器或阈值，当前没有统一规则阻止“候选自己降低及格线”。
8. **没有单一 Harness 报告**：无法用一个 ValidationReport 回答“改了什么、为什么跑这些任务、基线与候选差多少、是否允许发布”。
9. **旧运行时并未真正退役**：`agents/orchestrator.py` 与 `agents/agent_orchestrator.py` 等路径存在重复契约和历史引用；现有 Feature Flag、legacy API、测试与文档仍允许多套执行语义长期并存。
10. **缺少状态与记忆去污染契约**：尚未定义哪些 Redis/MySQL/ChromaDB/Checkpoint/Trace 数据可以迁移、哪些必须重建或删除，也没有证明新运行时无法继续读取旧命名空间的负向门禁。

---

## 4. 目标与非目标

### 4.1 目标

1. 所有 Agentic 入口使用同一 `AgentHarness.run()`/`resume()` 契约。
2. 每次执行生成稳定 `run_id`，并与 request、execution、trace、session、task、EvidenceBoard 和 parent run 建立显式关联。
3. 固定一次 Run 的模型、Prompt、Skill、Tool、Policy、代码与数据版本快照。
4. 建立可排序、可超时、可审计、可区分 fail-open/fail-closed 的 Middleware 机制。
5. 所有工具调用统一经过权限、审批、参数校验、执行、结果脱敏和审计链。
6. 暂停、人工审批、进程重启和重试均恢复同一非终态 Run，且不重复外部副作用。
7. 将现有评测以 Adapter 方式注册为版本化 Eval Task。
8. 根据 Git diff、符号和声明式规则选择相关 Eval，并说明选择或跳过原因。
9. 形成可复现的 baseline/candidate 对照报告和发布门禁。
10. 首期在 DocFlow 内闭环，接口保留跨项目复用空间但不提前平台化。
11. 最终生产制品只包含一套 Agent Runtime；所有 Agentic 入口只能创建或恢复 AgentHarness Run。
12. 建立旧代码、配置、路由、测试、依赖和持久状态的处置矩阵，在最终切换中完成删除或受审计迁移，不保留长期 legacy Adapter。
13. 对短期记忆、长期记忆、摘要、向量索引、Checkpoint 和 Tool Result 执行白名单迁移；无法证明来源、作用域、版本和有效性的内容不得进入新运行时。

### 4.2 非目标

| 非目标 | 说明 |
|---|---|
| 从零重写全部领域组件 | 复用并迁移已验证的 BaseAgent、EvidenceBoard、ToolManager、HITL 等能力；但旧 Orchestrator 壳、重复契约和旧入口必须在最终切换时删除 |
| 在新版本中保留旧运行时用于回退 | 回滚使用上一版本镜像和与之匹配的数据库/索引备份，不在候选制品中常驻旧实现 |
| 无差别删除用户权威数据 | 业务源文档、审计记录和法定保留数据按既有策略保留；“清退”指未经批准的数据不进入新运行时，旧备份离线、只读、限期且不可被新运行时访问 |
| 建立第二套 Trace/Event 数据库 | 复用并推进 `STRUCTURED_AGENT_TRACE_REQUIREMENT.md`，Harness 只定义 Sink 与投影 |
| 用 LLM 取代权限与门禁 | LLM 可补充解释和低风险分类，不能作为唯一安全判定 |
| 自动修改或发布 Prompt/Skill/Policy | Harness 只验证和给出 GateDecision；发布仍走审批、Canary 和回滚 |
| 首期跨项目 Harness 平台 | V1 只服务 DocFlow；跨项目只保留稳定接口 |
| 强制引入 LangGraph/Inspect/Promptfoo | 借鉴机制，通过适配器选择性接入，不成为核心依赖 |
| 使用 Bun/TypeScript 重建 Eval | DocFlow V1 使用现有 Python 工具链 |
| 让一次通过代表生产上线 | 工程测试、离线评测、Shadow、Canary、Enforce 必须分开报告 |
| 记录隐藏 CoT | 只保存结构化决策摘要、事件、引用和公开错误 |

---

## 5. 总体架构与权威边界

```text
API / Gateway / Worker / Scheduler / Eval Target
                     │
                     v
              AgentHarness Runtime
     ┌───────────────┼────────────────┐
     v               v                v
 Preflight      Planner/Router     Middleware Pipeline
 scope/budget   Direct/ReAct       context/model/tool/
 snapshot       EvidenceBoard      HITL/checkpoint/finalize
     │               │                │
     └───────────────┼────────────────┘
                     v
          Trace/Event + Artifact Refs
                     │
                     v
               HarnessOutcome

Git diff / Change Manifest / Manual Trigger
                     │
                     v
ImpactAnalyzer → EvalRegistry → EvalPlan → Isolated Runner
                                           │
                                           v
                              ValidationReport/GateDecision
```

权威边界：

- AgentHarness 是 Run 生命周期、规划/路由选择和终止语义的唯一权威；迁移完成后不存在独立 Orchestrator 入口。
- EvidenceBoard 继续决定复杂协作任务中的 WorkItem、Artifact、Review 和采纳状态，但只能由 AgentHarness Strategy 驱动。
- HITL Store 继续决定 Gate、Grant、Checkpoint 和副作用 ledger 状态。
- MCPToolManager 继续决定工具执行、重试、熔断和结构化错误。
- PromptRegistry/ModelRegistry/Skill Registry 继续决定版本对象；Harness 只固定实际选择快照。
- 统一 Trace 是执行历史事实源；HarnessOutcome 是对现有状态和 Trace 的只读聚合投影。
- EvalRegistry 是“有哪些验证任务及何时触发”的事实源；Eval Log/Report 保存每次实际执行结果。
- GateDecision 不修改线上配置，只允许发布流程读取并执行后续动作。
- 旧版本镜像与备份属于发布系统的回滚资产，不是新运行时的依赖，也不得被新运行时动态加载。

---

## 6. 核心数据契约

### 6.1 HarnessRequest

至少包含：

- `schema_version`、`run_id`、`request_id`、`execution_id`、`parent_run_id`；
- `principal_scope`：tenant/user/session/workspace/document 等授权边界；
- `entrypoint`：API、Gateway、Worker、Scheduler、Eval；
- `objective`、输入消息或安全内容引用、已有 Artifact/Evidence 引用；
- `runtime_mode`：disabled/observe/shadow/canary/enforce；
- `budget`：turn、token、cost、tool call、wall clock 和并发限制；
- `idempotency_key`、deadline、取消信号；
- 请求级模型、Prompt、Skill、工具和上下文策略覆盖，但不得修改共享实例状态。

### 6.2 CapabilitySnapshot

每次 Run 在 Preflight 完成后固定：

- `code_git_sha`、工作区 dirty 标志和部署镜像/构建 ID；
- 实际 model/provider/version 与关键生成参数；
- Prompt 名称、semver、内容 hash 与绑定代码 SHA；
- Skill ID/version/hash、加载来源与有效工具限制；
- Tool Registry 版本、Tool Schema hash、MCP Server/transport 版本；
- Router、Permission、Risk、Context、Retrieval、Review 等 policy version/hash；
- 数据集、索引、Embedding 和缓存 namespace 版本；
- Feature Flag 快照与实验分桶。

恢复同一 Run 时必须读取已固定快照。若必要能力版本已不可用，应进入 `blocked` 或经过显式兼容迁移，不能静默使用最新版。

### 6.3 HarnessRun 与 HarnessOutcome

`HarnessRun` 是跨领域只读聚合，不替代各业务 Store。固定状态建议为：

```text
created → preflight → running → evaluating → succeeded
                         ├─ waiting_human → running
                         ├─ paused → running
                         ├─ retrying → running
                         ├─ blocked
                         ├─ failed
                         └─ cancelled
```

`HarnessOutcome` 至少包含：

- 最终状态、公开输出或 Artifact ref；
- agent/router/plan 摘要；
- evidence/citation refs；
- interruptions、pending actions 和恢复 token；
- usage/cost/latency；
- policy/gate decisions；
- `trace_id`、事件范围和完整性状态；
- termination reason、公开错误码和降级信息。

### 6.4 MiddlewareContext 与 MiddlewareDecision

事件至少覆盖：

```text
on_run_start
pre_context / post_context
pre_model / post_model
pre_tool / post_tool
pre_handoff / post_handoff
on_checkpoint
on_interrupt / on_resume
pre_finalize / on_run_end
```

Middleware 声明 `id/version/order/timeout/failure_policy/idempotent/side_effect_class`。返回值使用类型化 Decision：

- `allow`；
- `block(reason_code)`；
- `require_approval(gate_spec)`；
- `inject_context(context_ref)`，仅允许在指定上下文槽位生效；
- `transform_tool_result(redacted_ref)`，只用于安全脱敏/裁剪且保留原始安全引用；
- `continue(reason)`，只允许在 `pre_finalize` 触发有界续跑。

多个决策冲突时使用确定性优先级：`block > require_approval > constrained transform/injection > allow`。Observer 结果不得改变执行。

### 6.5 ChangeSet

至少包含：

- `base_sha/head_sha`、changed files、rename/delete、新增/修改行摘要；
- 可选 symbol/module diff、配置键 diff 和依赖 diff；
- 变更作者、来源 PR/commit、工作区 dirty 状态；
- `change_kind`：code/prompt/skill/tool/policy/eval/data/config/docs；
- 手工声明的风险、预期影响和要求执行的 Eval；
- ChangeSet 内容 hash。

### 6.6 EvalDescriptor 与 EvalPlan

`EvalDescriptor` 至少包含：

- `eval_id/version/owner/status/tags/risk_level`；
- change selector：path、symbol、config key、capability 和显式依赖；
- dataset/fixture 版本与内容 hash；
- target adapter、setup、runner/solver、scorer/metrics；
- baseline 来源、阈值和允许回退量；
- sandbox、权限、secret profile、网络策略；
- timeout、token/cost/sample limits、retry 和 concurrency；
- 输出 schema、报告路径和 release gate 类型。

`EvalPlan` 保存所有 selected/skipped/fallback tasks 及其原因、依赖顺序、分片、预算和基线/候选配置。

### 6.7 ValidationReport 与 GateDecision

Gate 状态固定为：

- `PASS`：所有 hard gate 通过且证据充分；
- `WARN`：无 hard regression，但存在需人工确认的软指标或覆盖缺口；
- `BLOCK`：确定性安全、隔离、正确性或回归门禁失败；
- `INSUFFICIENT_EVIDENCE`：样本、基线、人工签字或统计证据不足；
- `INFRA_ERROR`：执行环境、依赖或评分器失败，不能映射为通过。

效果标签与门禁分离：`IMPROVED / NEUTRAL / REGRESSED / UNDETERMINED`。例如结果无回退但样本不足时可为 `INSUFFICIENT_EVIDENCE + UNDETERMINED`，不得写成“有效”。

---

## 7. 功能需求

### R-HAR01：唯一 AgentHarness Runtime

- 提供异步 `run()`、`run_stream()`、`resume()`、`cancel()` 和 `inspect()` 接口。
- API、Gateway、Worker、Scheduler 和 Eval Target 必须通过该入口创建或恢复 Run。
- 现有 Orchestrator 仅作为迁移时的行为基线和代码来源；新 Runtime 不得 import、调用或动态回退到旧 Orchestrator。
- Direct、Bounded ReAct 与 EvidenceBoard 作为同一 Runtime 下的 Strategy，共用 Run、Budget、Middleware、Trace、HITL 和终止语义。
- 迁移期的行为对照必须在 base/candidate 两个隔离制品中执行；不得用生产双写或候选进程内调用旧 Runtime 代替对照。

验收：同一请求从不同入口进入时生成相同结构的 CapabilitySnapshot、事件和 Outcome；公共 API 响应保持不变或仅 additive 扩展；候选制品的 import graph 和运行 Trace 中不存在旧 Orchestrator。

### R-HAR02：Preflight 与能力清单

- 在模型或工具执行前完成 principal scope、输入 schema、预算、模型/Prompt/Skill/Tool 可用性和策略依赖检查。
- 生成不可变 CapabilitySnapshot，并写入安全 Trace。
- 缺少高风险执行所需的权限、Trace、ledger 或策略时 fail-closed。
- 普通只读请求允许按明确策略降级，但 Outcome 必须暴露 degraded/unavailable 状态。

### R-HAR03：类型化生命周期 Middleware

- 将现有 Hook handler 逐项迁移到类型化 Middleware，并为每个旧 handler 记录 `MOVE/REPLACE/DELETE` 处置；最终制品不保留旧事件兼容 Adapter、双注册或双执行。
- 支持优先级、稳定顺序、超时、取消、幂等键和运行范围。
- 安全/权限/审批类 Middleware 使用 `failure_policy=closed`；日志、指标等 Observer 可 `failure_policy=open`。
- `pre_tool` 必须在模型已选择工具、但 ToolManager 实际 dispatch 之前运行。
- `post_tool` 必须在结果回填模型上下文之前运行，以支持脱敏和大结果引用化。
- 禁止 Middleware 直接修改隐藏全局状态或共享 Agent 配置。

### R-HAR04：有界 Agent Loop 与执行策略

- 统一最大 turn、重复工具、wall-clock、cost、token 和并发预算。
- Direct、Bounded ReAct 和 EvidenceBoard 均实现为同一 Run 生命周期下的明确 Strategy；Supervisor/DAG 仅在 Phase 0 被选为目标能力时迁入，否则连同开关、路由、测试和文档删除。
- Handoff、Agent-as-Tool 和 Subagent 必须保留 parent/child run 或 execution 关系。
- 终止原因使用固定枚举，不能只用自由文本。
- `Request`、`AgentResponse`、`OrchestratorResult` 等重复运行契约必须收敛到 Harness Contract，旧定义和旧导入路径在切换时删除。

### R-HAR05：Durable Run、恢复和幂等

- 暂停、审批、崩溃或临时依赖失败后恢复同一非终态 Run。
- Checkpoint 保存安全执行输入引用、已完成步骤、pending tool、能力快照和恢复版本；不得保存隐藏 CoT。
- 所有外部副作用使用 idempotency key、execution ledger 和前后状态对账。
- 恢复节点会重放时，节点内副作用必须幂等或移动到可单独 checkpoint 的步骤。
- 终态重跑创建新 run_id，并通过 parent_run_id 关联。

### R-HAR06：Session、Context 与 Memory 策略

- 一个 Run 只能选择一个主要会话历史事实源；Redis/MySQL 恢复与服务端 conversation continuation 不得无策略叠加导致重复上下文。
- ContextPolicy 明确最近对话、摘要、长期记忆、文档证据、Tool Result 和 Skill 指令的预算与优先级。
- 压缩前触发可治理的 `on_pre_compress`/`pre_context` 事件，保存必要引用，不依赖 Prompt 自行记忆。
- 恢复 Run 使用冻结策略；新的用户回合可创建新的 Snapshot 版本并保留关系。
- 新 Runtime 使用新的 cache/index/checkpoint schema version 与命名空间；不得在缺少显式 MigrationManifest 时扫描或读取旧命名空间。
- 可迁移记忆必须包含 owner、tenant/user/session/project scope、source、schema version、verified level、content hash 与时间信息；缺少任一强制字段时进入隔离区或删除，不能自动注入 Prompt。
- 无来源摘要、未验证 Agent 反思、隐藏 CoT、临时 scratchpad、孤儿向量、失效偏好和无法确认作用域的数据默认不迁移。
- 可从权威源文档、结构化记录或已验证 Artifact 重建的向量索引必须重建，不直接复制历史 collection。

### R-HAR07：工具、权限与隔离执行

- 所有 native/MCP/Agent-as-Tool 调用经过同一工具执行协议。
- 固定顺序：schema validation → scope/permission → risk/approval → pre_tool middleware → dispatch → ledger → post_tool middleware → model-safe observation。
- 对文件写入、Shell、外部发送、数据库修改和持久记忆写入采用分级权限与审批。
- Eval 中的不可信代码或高风险工具必须运行在声明式 sandbox/profile 内。
- 工具结果大于阈值时写入 Artifact/ToolResultStore，只将摘要和引用回填模型。

### R-HAR08：Trace、Artifact 与可观测性

- 依赖统一 `TraceRun/TraceStep/TraceEvent`，不创建 `harness_events` 第二事实源。
- Run、Model、Tool、Handoff、Checkpoint、HITL、Artifact、Eval 和 Gate 均能通过 ID 关联。
- CapabilitySnapshot、配置 hash、事件顺序、usage/cost、错误分类和降级原因进入 Trace。
- 不保存隐藏 CoT、密钥、未脱敏原文或跨租户内容。
- 高风险操作无法写入必要 Trace/ledger 时必须阻断。

### R-HAR09：统一 EvalRegistry

- 将现有 Baseline、Prompt Eval、RAG Eval、Document Benchmark、HITL Risk Eval 注册为 Adapter。
- 每个 EvalDescriptor 必须有 owner、版本、适用能力、数据集 hash、评分器、门禁与运行预算。
- Registry 启动时校验重复 ID、循环依赖、缺失 owner、无版本数据集和不合法门禁。
- Eval Task 可由 CLI、CI、定时任务或人工显式触发。

### R-HAR10：Change Impact Analyzer

- 规则优先分析 path、symbol、配置键和依赖关系；LLM 只能补充低置信度解释，不能单独减少必跑任务。
- V1 至少覆盖以下映射：

| 变更范围 | 最低必选 Eval |
|---|---|
| `config/prompts/**`、PromptRegistry/渲染逻辑 | Prompt schema/hash/release gate + 关联 Agent baseline/candidate Eval |
| `skills/**`、SkillScanner、Skill 装载/冲突逻辑 | Skill metadata/触发/冲突/安全 + 相关任务回归 |
| `agents/**` | 受影响 Agent 单元/集成 + route/trajectory/baseline Eval |
| `mcp/**`、工具 schema/权限/重试 | Tool contract、permission、HITL、结构化错误 + 相关端到端 Eval |
| `memory/**`、上下文压缩 | scope/isolation、恢复、压缩回读、长期记忆 Eval |
| `mcp/document_*`、retrieval policy、parser/worker | RAG service-path + Document Benchmark 对应格式/类别 |
| `evaluation/**`、`doc/eval_cases/**`、阈值配置 | Eval integrity gate + 旧版评分器/人工独立复核；不得由修改后的 Eval 自证通过 |
| `.github/workflows/**`、发布脚本 | CI contract/dry-run + release gate smoke |

- 未识别的高风险变更选择预定义 fallback suite 或返回 `INSUFFICIENT_EVIDENCE/BLOCK`，不得静默跳过。
- EvalPlan 必须记录每个任务为何 selected、skipped 或 fallback。

### R-HAR11：对照执行与可复现 Eval Log

- 同一 ChangeSet 的 baseline/candidate 使用相同数据、权限、模型、Prompt 以外变量、索引、随机种子和预算；无法固定的变量进入报告。
- 支持确定性断言、规则指标、LLM-assisted Judge 和人工复核，但必须分别标记 metric kind。
- Eval Runner 支持 timeout、retry、resume、shard、concurrency、token/cost/sample limits 和 sandbox。
- 基础设施失败、Judge 解析失败或样本为零返回明确状态，不能计为 0 或 1 伪装结果。
- 保存 realized run config，使结果可复跑和审计。

### R-HAR12：Gate 与评测完整性

- Hard gate 至少包括 schema、权限、租户隔离、副作用幂等、已知回归和禁止内容泄漏。
- 质量/成本/延迟阈值在 Phase 0 基线后冻结，不根据候选结果反向修改。
- Eval 数据、评分器、阈值或 Gate 代码发生变化时，必须使用旧版独立 Gate、人工签字或受保护基准进行交叉验证。
- 构建集、校准集、验证集和线上 Shadow 样本分离，禁止候选从 held-out 泄漏。
- GateDecision 只读消费报告；所有覆盖/豁免必须记录 owner、原因、期限和审计事件。

### R-HAR13：CLI、CI 与报告

- 提供 Python CLI：

```text
python scripts/validate_harness_change.py --base <sha> --head <sha> --plan-only
python scripts/validate_harness_change.py --base <sha> --head <sha> --profile pr
python scripts/run_harness_eval.py --eval <eval_id> --candidate current
```

- PR 阶段先生成 EvalPlan，再执行低成本/高相关任务；nightly/release 执行扩展套件。
- CI Summary 至少展示 ChangeSet、Capability、Selected Eval、基线/候选、回归、成本和 GateDecision。
- 报告和产物进入统一 retention 规则，不在 PR 评论中泄漏敏感输入。

### R-HAR14：运行模式与迁移

- `disabled/observe/shadow/canary` 只用于切换前的开发、隔离验证和候选环境；`enforce` 是最终生产运行模式。
- `observe` 仅产生契约和 Trace 投影；`shadow` 只允许无副作用样本；`canary` 使用独立候选制品和稳定分桶，不允许在同一进程内选择旧 Runtime。
- 原生产版本在切换前保持不变；切换采用新镜像、新 schema/namespace 和显式 MigrationManifest 的原子发布。
- 切换后的回滚只能部署上一签名镜像并恢复匹配备份，不能通过关闭 Harness 开关重新进入旧代码。
- 最终制品删除迁移期开关和旧入口选择逻辑，传入已退役环境变量时必须启动失败，不能静默忽略。
- Runtime Harness 与 Validation Harness 可分开升级，但 `enforce` 必须要求两者的发布门禁同时通过。

### R-HAR15：安全、权限和供应链

- 所有查询、Artifact、Trace、Eval 样本和报告绑定 principal scope。
- Secret 只通过受控 profile 注入，不进入 Snapshot、Trace 或报告正文。
- Middleware、Eval Adapter 和 Registry 文件需版本化、校验来源并限制可执行代码。
- 外部 MCP、模型、数据集和第三方 Eval 工具记录版本、许可证与网络策略。
- Harness 不允许通过插件绕过 ToolManager、HITL、Trace 或 release gate。

### R-HAR16：旧资产退役与记忆去污染

- Phase 0 建立完整 Disposition Matrix，覆盖源文件、符号、导入、API 路由、环境变量、Feature Flag、依赖、测试、Fixture、文档、数据库对象、Redis key、向量 collection、Checkpoint、Trace/Event 和 Tool Result namespace。
- 每项只能标记为 `KEEP / MOVE / REPLACE / MIGRATE_DATA / PURGE_DATA / DELETE`，必须有 owner、证据和目标 Phase；最终 Gate 不允许 `DEFER`、未决项或无 owner 资产。
- `MOVE/REPLACE` 只有在新路径测试通过且旧文件、旧符号和旧引用删除后才算完成；注释、deprecated alias 和死代码都视为残留。
- 数据迁移必须生成签名 MigrationManifest，记录来源、目标、schema、scope、行数/对象数、hash、拒绝原因、重建项、清退结果和审批人。
- 旧数据备份必须离线、加密、只读、限定保留期且不挂载到新 Runtime；审计或法规要求保留不等于允许运行时读取。
- 最终 Gate 必须执行负向验证：禁用符号检索为零、旧模块导入失败、旧 API 不出现在 OpenAPI、旧配置使启动失败、旧 Redis/向量 namespace 不可访问、数据库无旧双写和孤儿状态。

---

## 8. 非功能需求

### 8.1 性能

- Phase 0 先记录当前入口 P50/P95、token、cost 和工具调用基线，再冻结 Harness 额外开销阈值。
- 只读 Observer Middleware 不得串行阻塞主链；策略型 Middleware 的超时与失败策略必须显式配置。
- Impact Analyzer 首先使用本地规则和增量索引，不能每次 PR 都扫描/评测全部能力。

### 8.2 可靠性

- 事件、checkpoint 和业务状态需要原子关联时，使用同库事务/outbox 或可验证的补偿协议。
- At-least-once 投递通过幂等键、CAS 和 ledger 实现业务不重复，不宣称通用 exactly-once。
- Registry/配置加载失败在生产模式下启动失败；运行中依赖失败按批准路径降级并告警。

### 8.3 可测试性

- 所有契约和状态机有 schema、序列化、非法转换和公共 API 向后兼容测试；不得用内部旧模块兼容测试为旧代码续命。
- Middleware 有顺序、冲突合并、超时、fail-open/fail-closed 和隔离测试。
- Impact rules 使用 frozen diff fixtures 验证 selected/skipped/fallback 结果。
- Gate 使用 golden reports 验证 PASS/WARN/BLOCK/INSUFFICIENT_EVIDENCE/INFRA_ERROR。
- Fresh Install 与 Upgrade Install 必须生成相同的最终 Runtime、schema 和 namespace；禁止升级安装额外保留旧执行路径。
- 负向测试必须证明旧模块、路由、配置、表/字段、缓存 key、向量 collection 和无效记忆不能被新 Runtime 发现或读取。

### 8.4 可解释与可运维

- 任一 GateDecision 可追溯到 ChangeSet、EvalPlan、EvalLog、Metric 和阈值版本。
- 任一工具阻断、审批、降级或恢复可追溯到 Middleware/Policy 版本。
- 公开视图不显示隐藏 CoT；使用结构化 reason code 和安全摘要。

---

## 9. 验收场景

### 场景 A：统一入口

同一类文档任务分别从 HTTP API 和后台 Worker 发起。两者产生相同版本的 HarnessRequest/CapabilitySnapshot/Outcome 字段，并统一经过 Tool/HITL/Trace 管线；业务响应保持兼容。

### 场景 B：高风险工具审批与恢复

Agent 选择写文件工具后，`pre_tool` 返回 `require_approval`。Run 保存 checkpoint 并进入 waiting_human；批准后使用同一 run_id 恢复，只消费一次 Grant，外部副作用只执行一次。

### 场景 C：Skill 变更验证

Git diff 修改一个 Skill 的触发规则。ImpactAnalyzer 选择 metadata、trigger、conflict、安全和相关任务回归；报告解释未选择文档解析 Eval 的原因。任何必跑任务缺失均不允许 PASS。

### 场景 D：Prompt before/after 对照

Prompt 版本变更自动固定 control/treatment、相同 case/model/权限/种子，输出样本级 Diff、聚合指标和成本；样本不足时为 INSUFFICIENT_EVIDENCE，不写成“效果提升”。

### 场景 E：修改评分器

候选同时修改回答逻辑和 LLM Judge 阈值。系统识别 eval-integrity change，要求旧版评分器或人工复核；候选评分器不能单独生成 PASS。

### 场景 F：未知高风险变更

新增一个可执行 Shell 的模块但未命中已有规则。ImpactAnalyzer 根据依赖/风险识别为高风险，选择 fallback security suite 或阻断，并在 EvalPlan 中暴露未知映射。

### 场景 G：进程崩溃恢复

工具执行完成后进程在事件提交前崩溃。恢复逻辑查询 ledger 对账，不重复执行工具；Trace 标记 audit recovery，缺少可靠对账时进入 blocked/manual resolution。

### 场景 H：策略 Middleware 故障

日志 Observer 超时可记录缺口后继续；权限 Middleware 超时必须阻断。两者均生成不同 failure_policy 的结构化事件。

### 场景 I：原子切换与制品回滚

base 镜像与 candidate 镜像在隔离环境完成相同样本对照；candidate 通过 Gate 后以唯一 Runtime 原子切换。故障演练部署上一签名镜像并恢复匹配备份，candidate 镜像内部不存在关闭 Harness 后调用旧 Orchestrator 的路径。

### 场景 J：记忆白名单迁移与污染阻断

升级样本同时包含有来源用户偏好、无来源摘要、孤儿向量、旧 Agent 反思和可从源文档重建的索引。系统只迁移通过 schema/scope/provenance 校验的偏好，拒绝或隔离无来源内容，从权威源重建索引；新 Runtime 对旧 namespace 的访问测试必须失败。

### 场景 K：旧资产零残留

对生产镜像、源码、OpenAPI、配置 schema、数据库、Redis 和向量存储执行 Retirement Verifier。任何旧模块、旧路由、旧开关、双写、旧 collection 或未决 Disposition 条目都使 Release Gate 返回 BLOCK。

---

## 10. 发布门禁

### 10.1 必须为零

- 可绕过 AgentHarness 的 Agentic 入口或旧 Runtime import；
- 生产制品中的旧 Orchestrator、legacy Adapter、旧 Hook API、旧路由和旧 Feature Flag；
- 新旧 Runtime 双写、进程内回退或同一线上请求的重复副作用执行；
- 绕过 ToolManager 的工具执行；
- 未授权或跨租户的 Context/Artifact/Trace/Eval 泄漏；
- 审批恢复产生重复副作用；
- 高风险策略 Hook 异常后继续执行；
- 修改 Eval/阈值后由同一候选自证通过；
- `INFRA_ERROR` 或零样本被映射为 PASS；
- 恢复 Run 静默切换模型、Prompt、Skill、Tool 或 Policy 版本；
- Trace 中出现隐藏 CoT、密钥或未脱敏敏感内容。
- 未经 MigrationManifest 验证便进入新 Runtime 的摘要、反思、偏好、向量、Checkpoint 或 Tool Result；
- 新 Runtime 对旧 Redis、数据库、向量、Checkpoint 或 Trace namespace 的可达访问。

### 10.2 必须完整覆盖

- Run 的 CapabilitySnapshot；
- Model/Tool/HITL/Checkpoint/Resume/Finalize 关键事件；
- EvalPlan 中 selected/skipped/fallback 及原因；
- ValidationReport 到 ChangeSet/EvalLog/Metric/Gate 的引用；
- 所有 Gate override 的审批与过期信息。
- Disposition Matrix 中每项资产的最终动作和验证证据；
- MigrationManifest 中迁移、拒绝、重建、隔离、删除和备份保留的计数、hash、scope 与审批；
- Retirement Verifier 对源码、制品、API、配置、存储和运行 Trace 的负向验证报告。

### 10.3 基线后冻结

以下阈值必须在实施 Phase 0 基于真实基线确定，本文不预造数字：

- Runtime Harness P95 延迟和资源开销；
- PR/夜间/Release Eval 的时长与成本预算；
- 任务成功率、质量、路由、轨迹、安全、延迟和成本允许回退量；
- Impact Analyzer 的任务选择召回率与过度执行率；
- Shadow/Canary 晋级样本量和观察窗口。

---

## 11. 与现有需求的关系

| 现有文档 | 关系 |
|---|---|
| 已退役的 Hook/Permission 专项 | 其历史能力已迁移到 Harness Middleware；本需求定义现行事件、失败策略和统一入口 |
| `STRUCTURED_AGENT_TRACE_REQUIREMENT.md` | Harness 的 Trace/Event 权威依赖；不得另建事件事实源 |
| `HUMAN_IN_THE_LOOP_REQUIREMENT.md` | 复用 durable interrupt/resume、Gate、Grant、checkpoint 和 ledger |
| `EVIDENCE_BOARD_COLLABORATION_REQUIREMENT.md` | 复用复杂任务协作后端；Harness 不改变 WorkItem/Artifact/Review 状态语义 |
| `LONG_RUNNING_TASK_REQUIREMENT.md` | 复用任务恢复、lease、heartbeat、retry 和 dead-letter 语义 |
| `CONTEXT_COMPACTION_UPGRADE_REQUIREMENT.md` | 复用 Tool Result、压缩、回读和上下文预算能力 |
| `PROMPT_GOVERNANCE_AB_TEST_PLAN.md` | 作为首个 Change Validation Adapter；扩展到 Skill/Tool/Agent/Memory/RAG |
| `BASELINE_EVAL_AND_TRACE_REQUIREMENT.md` | 作为通用 baseline/trajectory Eval Adapter |
| `DOCUMENT_RAG_BENCHMARK_REQUIREMENT.md` | 作为文档与 RAG 的 Release Eval Adapter，不改变其独立门禁 |
| `AGENT_SELF_EVOLUTION_REQUIREMENT.md` | Harness 可验证候选，但不能绕过 Candidate/Artifact/Promotion 治理 |

若文档发生冲突：已实现事实以当前代码和对应专题完成记录为准；未来统一运行与变更验证接口以本文为目标；在门禁通过前不得描述为已上线 Harness。

---

## 12. 官方参考资料

- Hermes Agent Hooks：<https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/hooks.md>
- Hermes Memory Provider Plugin：<https://github.com/NousResearch/hermes-agent/blob/main/website/docs/developer-guide/memory-provider-plugin.md>
- OpenHarness：<https://github.com/HKUDS/OpenHarness>
- LangChain Framework/Runtime/Harness 分层：<https://docs.langchain.com/oss/python/concepts/products>
- LangGraph Checkpointers：<https://docs.langchain.com/oss/python/langgraph/checkpointers>
- LangGraph Interrupts：<https://docs.langchain.com/oss/python/langgraph/interrupts>
- OpenAI Agents SDK Running Agents：<https://openai.github.io/openai-agents-python/running_agents/>
- OpenAI Agents SDK Tracing：<https://openai.github.io/openai-agents-python/tracing/>
- Inspect AI Tasks：<https://inspect.aisi.org.uk/tasks.html>
- Inspect AI Eval Logs：<https://inspect.aisi.org.uk/eval-logs.html>
- Promptfoo GitHub Action：<https://www.promptfoo.dev/docs/integrations/github-action/>

---

## 13. 当前实施声明

截至 2026-07-28，核心工程迁移已经完成：

- `agents/harness/runtime.py` 是唯一 Agent Runtime；API、Router、Supervisor、ReAct 和 EvidenceBoard 共用同一个 `run_id` 与 `CapabilitySnapshot`，旧 `agents/orchestrator.py`、`agents/agent_orchestrator.py` 已删除；
- 旧 Hook 文件已由类型化 Middleware 替代，覆盖 Run、Context、Model、Tool、Checkpoint、Interrupt、Resume 和 Finalize 生命周期；`PRE_TOOL` 与 `PRE_CHECKPOINT` 异常默认 fail-closed；
- 高风险工具不再创建进程内旧审批记录，统一使用 durable HITL Gate/Grant/checkpoint/ledger 恢复路径；旧 `/permissions/*`、`/approvals/*` 路由及相关兼容脚本已删除；
- `CapabilitySnapshot` 记录模型配置指纹、Prompt/实验分配、Skill 内容 hash、Tool schema/risk、Policy、代码版本与记忆 namespace，不保存密钥、原始 Prompt、文档正文或隐藏 CoT；
- `DOCFLOW_MEMORY_NAMESPACE=harness-v1` 隔离 Redis 与 ChromaDB 新读写；`MemoryMigrationPlanner` 只允许带 owner/scope/source/schema/verification 的事实、偏好、批准制品与审计记录迁移，派生向量要求重建，scratchpad/reflection/hidden reasoning/checkpoint 等拒绝迁移；
- `evaluation/harness/` 已提供版本化 EvalRegistry、确定性 ImpactAnalyzer、隔离 baseline/candidate Runner、Eval Integrity 与 GateDecision；`scripts/validate_harness_change.py` 和 `scripts/run_harness_eval.py` 提供 CLI；
- Docker 构建执行 `scripts/verify_harness_retirement.py`，禁止旧模块、旧类、旧路由和旧开关重新进入制品；源码退役扫描及后端全量测试已通过，结果为 `1829 passed, 1 skipped, 9 subtests passed`。

仍不得宣称“生产验证闭环已完成”：真实流量 Shadow/Canary、P95/成本基线、Impact 选择召回率、上一签名镜像回滚演练、物理旧存储清理和 CI Enforce 尚需运营证据。旧 namespace 当前通过新 key/collection 命名不可被新 Runtime 读取，但不会未经备份与审批直接删除历史数据。
