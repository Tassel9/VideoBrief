# DocFlow EvidenceBoard 多 Agent 协作协议——需求规格

日期：2026-07-28
状态：核心工程与本地自动化验证完成；正式 Shadow、Canary 与生产 Enforce 门禁待执行

> 2026-07-28 存储更新：EvidenceBoard 权威 Store 与 outbox 已迁移到 MySQL 8.4 / `mysql_outbox`。正文中的 SQLite/WAL 表述是最初设计基线，当前生产运维以 `../EVIDENCE_BOARD_OPERATIONS_RUNBOOK.md` 为准；多主机 Enforce 仍需独立 lease/故障注入证据。

> 文档定位：定义 DocFlow 从 Supervisor/DAG 中心化编排升级为框架无关、事件驱动的 EvidenceBoard 多 Agent 协作协议时，必须具备的领域对象、状态语义、安全边界和验收条件。  
> 对应实施计划：`../plans/EVIDENCE_BOARD_COLLABORATION_PLAN.md`。  
> 兼容实现基线：`MULTI_AGENT_COLLABORATION_REQUIREMENT.md`。Supervisor/DAGExecutor 继续作为 legacy fallback；EvidenceBoard 新路径已复用 Critic、Synthesis、AgentCard、TaskManager 和 HITL Runtime，但生产默认路径尚未切换。

---

## 1. 决策摘要

DocFlow 后续多 Agent 主路径不再以 DAG 作为核心协作模型，也不引入 LangGraph、AutoGen、CrewAI 等框架作为运行时依赖。

本次升级采用以下设计：

1. 以 `EvidenceBoard` 作为一次协作 Run 在 DocFlow 数据库内的权威事实源，统一保存任务、进度、产物、证据、审查和决策状态；外部系统副作用通过执行账本对账，不宣称跨系统强一致。
2. 以类型化事件驱动 Agent 响应状态变化，但事件总线只负责通知，不能成为唯一状态存储。
3. CoordinatorAgent 维护目标和进度账本，按当前结果动态创建 WorkItem，不预先生成固定执行图。
4. 专业 Agent 根据能力和权限认领 WorkItem，通过带租约的 CAS 保证同一任务只有一个有效 Owner。
5. Agent 的正式输出必须发布为 Artifact；聊天 Message、日志或自由文本不能替代任务产物。
6. ReviewerAgent 生成结构化 ReviewDecision；未通过的产物进入返工或人工处理，通过后只改变审查状态，仍需 CoordinatorAgent 显式标记最终采纳。
7. 现有 DAGExecutor 在迁移期仅作为兼容路径或局部批处理器存在，不再定义多 Agent 协作架构。

目标链路：

```text
User Goal
   ↓
CoordinatorAgent 初始化 EvidenceBoard / ProgressLedger
   ↓ WorkItemCreated
专业 Agent 按 capability claim WorkItem + lease
   ↓ ArtifactPublished
ReviewerAgent 生成 ReviewDecision
   ├─ REWORK   → 产生返工说明，WorkItem 重新进入 READY
   ├─ ESCALATE → 创建 Human Gate，WorkItem 等待人工；Run 按全局暂停策略决定是否等待
   └─ ACCEPT   → Artifact 审查通过；CoordinatorAgent 再决定采纳、继续或结束
```

该链路允许 Coordinator 根据新证据随时增加、取消或替换 WorkItem；控制流由状态与事件推进，不由固定图边决定。

---

## 2. 背景与问题

### 2.1 当前能力基线

截至本文档创建时，DocFlow 已具备以下可复用能力：

| 能力 | 当前实现 | 本需求中的处理方式 |
|---|---|---|
| 外层执行策略路由 | `ExecutionRouter` | 保留；新增协作路径，不让简单请求进入多 Agent |
| 任务分解 | `SupervisorAgent` 输出 `TaskPlan/SubTask` | 迁移为 Coordinator 动态创建 WorkItem |
| DAG 执行 | `DAGExecutor` | 降级为兼容/局部执行能力，不再是主协作协议 |
| Agent 能力描述 | `AgentCard/AgentSkill` | 扩展为可路由、可授权、可健康检查的 Registry 数据 |
| 质量审查 | `CriticAgent`、`ReviewAgent` | 统一审查契约，输出 ReviewDecision |
| 多路汇总 | `SynthesisAgent` | 作为 Coordinator 的可替换收口策略，不强制独立 Agent |
| 模型与 Prompt 治理 | `ModelRegistry/AutoRouter/PromptRegistry` | 复用选择与版本治理；claim、Artifact provenance 和 checkpoint 固定实际版本 |
| 上下文隔离 | `AgentContextPackage`、`Subagent` | 复用最小上下文、工具白名单和隔离执行，不传递其他 Agent 私有 scratchpad |
| 长任务 | `TaskManager/BackgroundRunner` | 复用后台执行、心跳、恢复和死信语义；现有 task lease 无 lease_epoch fencing，不能直接作为 WorkItem 权威实现 |
| Durable HITL | `agents/hitl/` | 复用 Run、Checkpoint、Gate、物理 Artifact 存储、Event Log/Outbox、CAS 和执行账本；不复用其物理存储状态表达协作审查状态 |
| 工具边界 | `MCPToolManager` | 保持不变；多 Agent 协作协议不替代 MCP 工具协议 |

### 2.2 当前主路径的结构性限制

1. **计划先于执行固化**：Supervisor 一次性输出 TaskPlan，后续主要按 `depends_on` 推进；动态发现新问题时缺少一等的任务增删和进度评估协议。
2. **Agent 是被动执行者**：角色 Agent 被 DAGExecutor 点名调用，没有认领、拒绝、续租、返工等任务所有权语义。
3. **结果不是正式协作 Artifact**：`TaskResult/AgentResponse` 能承载输出，HITL Artifact 能保存物理内容，但仍缺少统一的逻辑版本、Owner、证据引用、审查状态与采纳状态。
4. **审查链路未统一**：ReviewAgent、CriticAgent、SynthesisAgent 的职责存在重叠，审查结论没有统一进入可恢复的状态机。
5. **协作状态分散**：TaskManager、DAGResult、HITL Run/Node/Event 分别维护状态，尚未形成统一的多 Agent 事实源。
6. **架构表达受 DAG 限制**：新增 Agent、改变协作顺序或引入返工时容易演变为修改节点和边，而不是扩展协议参与者。

---

## 3. 目标与非目标

### 3.1 目标

1. 建立不依赖任何 Agent 编排框架的领域协议和运行时接口。
2. 允许任务在执行期间根据证据、失败、审查和人工反馈动态产生或终止。
3. 明确任务的 Owner、租约、尝试次数、验收标准、输入版本、预算和终止状态。
4. 明确 Artifact 的 Owner、逻辑版本、物理内容引用、来源证据、内容哈希、审查状态和采纳状态。
5. 明确自动审查、返工、人工升级和最终采纳的职责边界。
6. 支持进程崩溃、重复事件、租约超时和服务重启后的安全恢复。
7. 支持 Agent 能力发现、权限预检、健康状态和结构化拒绝认领。
8. 复用现有 SQLite/HITL/TaskManager 基础，不提前引入 Kafka、Temporal 或新的数据库。
9. 保留 Direct Tool、Bounded ReAct 等低成本路径，多 Agent 只服务确有协作收益的任务。
10. 形成可独立评测的协作轨迹，而不只评测最终文本。

### 3.2 非目标

| 非目标 | 说明 |
|---|---|
| 引入 LangGraph 或复制其 StateGraph API | 本需求定义领域协议，不绑定图运行时 |
| 引入 AutoGen/CrewAI 作为生产依赖 | 可参考公开模式，但不得让框架类型泄漏到领域对象 |
| 让所有 Agent 自由群聊 | 自由对话会弱化 Owner、停止条件和审计边界 |
| 为每个 Prompt 包装一个 Agent | 只有上下文、工具、权限或可独立评测能力确有差异时才拆分角色 |
| 首期实现跨服务 A2A | 内部协议先稳定；A2A 仅作为未来外部适配边界 |
| 让协议自行修改 Agent/Prompt/Policy | 注册表、Prompt、评测集和策略变更继续走现有受治理的版本、评测、审批与回滚流程 |
| 首期引入 Kafka/Redis Streams | SQLite Outbox + 进程内通知足以验证协议；传输层必须可替换 |
| 承诺通用 exactly-once | 采用 at-least-once 事件、幂等键、CAS 和副作用账本实现业务不重复 |
| 立即删除 DAGExecutor | 迁移期保留兼容和回滚路径，但不得继续扩展为主协作模型 |
| 将 Message 当作 Artifact | 消息用于协商和状态提示；正式结果必须持久化为 Artifact |
| 无条件使用多 Agent | 简单问题继续走 Direct Tool 或 Bounded ReAct |

---

## 4. 核心领域模型

### 4.1 EvidenceBoard

`EvidenceBoard` 是一次协作 Run 的逻辑聚合根，不要求对应单张数据库表。它至少包含：

```text
EvidenceBoard
├─ RunGoal                  用户目标、约束、完成标准
├─ ProgressLedger           当前进展、未解决问题、停滞计数、下一决策
├─ WorkItem[]               可认领的工作单元
├─ ClaimLease[]             Agent 所有权与 fencing token 的逻辑投影
├─ ArtifactRevision[]       正式任务产物的不可变逻辑版本
├─ EvidenceRef[]            来源证据与定位信息
├─ ReviewDecision[]         接受、返工、升级与理由
├─ HumanGate[]              需要人工输入或授权的边界
└─ CoordinationEvent[]      有序、可重放的状态变化记录
```

约束：

- Board 的关系数据在单个 SQLite 事务边界内保持一致；模型上下文、聊天历史和 EventBus 都不是事实源，外部副作用由 ledger 对账。
- 每次状态更新必须携带目标聚合的 `expected_version` 或等价 CAS 条件；WorkItem heartbeat 不得仅为递增全局 Board version 而串行化全部并行任务。
- 每个 Run 内事件必须有单调递增 `event_seq`。
- 所有查询和引用必须绑定 `tenant_id + user_id + run_id`，必要时继续绑定 session/workspace；只凭 opaque ID 不构成授权。
- Board 的持久化模型不得引用 LangGraph/AutoGen/CrewAI 专有类型。

### 4.2 RunGoal 与 ProgressLedger

`RunGoal` 是版本化目标契约，至少包含用户目标、非目标、约束、完成条件、风险等级、数据分类、总预算、截止时间和来源请求。人工修改目标时创建新版本，不覆盖历史版本。

`ProgressLedger` 是 Coordinator 的版本化决策记录，至少包含：

- 已确认事实及其 EvidenceRef；
- 未解决问题、冲突和高严重度 ReviewIssue；
- 已尝试策略、失败指纹和停滞计数；
- 当前可运行、等待和终态 WorkItem 摘要；
- 下一步动作、决策理由、触发事件序号和预算消耗；
- `ledger_version`、`goal_version`、`coordinator_id/version`、`policy_version` 和幂等决策键。

ProgressLedger 是可审计的结构化摘要，不保存隐藏 CoT，也不能替代 WorkItem、Artifact 或事件明细。

### 4.3 WorkItem

建议契约：

```json
{
  "work_item_id": "wi_xxx",
  "run_id": "run_xxx",
  "tenant_id": "tenant_xxx",
  "user_id": "user_xxx",
  "session_id": "session_xxx",
  "workspace_id": "workspace_xxx",
  "parent_work_item_id": null,
  "goal_version": 1,
  "creation_key": "run:run_xxx:goal-v1:payment-clause-check",
  "goal": "核验合同中的付款与违约条款",
  "non_goals": ["不得修改原文"],
  "acceptance_criteria": ["每条结论包含 evidence_ref"],
  "required_capabilities": ["contract_analysis", "citation"],
  "required_artifacts": [{"artifact_id": "art_xxx", "artifact_version": 1}],
  "output_schema_ref": "schema://document-analysis/v1",
  "side_effect_class": "read_only",
  "deadline_at": null,
  "budget": {"token_limit": 12000, "cost_limit": 1.0, "tool_call_limit": 12},
  "status": "ready",
  "wait_reason": null,
  "priority": 50,
  "owner_agent_id": null,
  "owner_agent_version": null,
  "routing_policy_version": "coord-route-v1",
  "registry_snapshot_hash": "sha256:...",
  "lease_epoch": 0,
  "lease_expires_at": null,
  "attempt": 0,
  "max_attempts": 2,
  "version": 1
}
```

设计原则：

- `goal_version` 与 `required_artifacts` 必须分别固定目标版本及 Artifact ID/version，只表达当前 WorkItem 的目标和必要输入，不要求系统提前构建整张依赖图或做全局拓扑调度。
- Coordinator 可以在任意时点创建新的 WorkItem。
- Agent 可以因能力不匹配、输入不足、权限不足或预算不足拒绝认领；这是候选 Agent 的 `claim_declined` 决定，不把 WorkItem 写成业务审查终态 `rejected`。仍有合法候选时 WorkItem 保持 ready，无合法候选时进入 blocked。
- `owner_agent_id + lease_epoch` 是执行权威；过期 Worker 不得提交产物或副作用。
- `creation_key` 在同一 Run 内唯一，避免 Coordinator 事件重放时重复创建等价任务。
- claim 时固定 Agent 版本、Registry 快照和授权策略版本；运行中的任务不能因 Registry 热更新静默换执行身份。

### 4.4 ClaimLease

ClaimLease 是 WorkItem 行上 Owner、Agent 版本、lease_epoch、lease_expires_at 和 heartbeat_at 的逻辑投影，不要求首期单独建表。它与 `agent_runs` 上的 Coordinator Run lease 是两个独立 fence：前者保护专业任务提交，后者保护 Run 级规划、终止和最终采纳；两者不得互相替代。

### 4.5 ArtifactRevision

建议契约：

```json
{
  "artifact_id": "art_xxx",
  "artifact_series_id": "series_xxx",
  "run_id": "run_xxx",
  "tenant_id": "tenant_xxx",
  "user_id": "user_xxx",
  "work_item_id": "wi_xxx",
  "artifact_type": "document_analysis",
  "media_type": "application/json",
  "schema_version": 1,
  "artifact_version": 1,
  "owner_agent_id": "contract_agent",
  "owner_agent_version": "v2",
  "storage_artifact_id": "hitl_artifact_xxx",
  "content_ref": "artifact://hitl_artifact_xxx",
  "content_hash": "sha256:...",
  "evidence_refs": ["ev_doc_1_p12"],
  "provenance": {
    "prompt_version": "contract-analysis-v3",
    "model": "...",
    "tool_trace_ids": ["trace_xxx"]
  },
  "review_policy_version": "review-policy-v1",
  "review_policy_hash": "sha256:...",
  "revision_state": "published",
  "review_state": "pending",
  "adoption_state": "pending"
}
```

约束：

- `agent_run_artifacts` 或 ToolResultStore 只负责物理内容、加密、大小、保留期和 storage readiness；ArtifactRevision 负责逻辑版本、审查与采纳，两类状态不得共用一个 `status` 字段。
- 大内容只保存引用和摘要，正文进入现有 Artifact/Tool Result 存储；只有 storage-ready 的内容才能发布逻辑版本，现有 HITL `status=active` 通过 adapter 归一为 storage-ready。
- 每个逻辑版本拥有不可变 `artifact_id`，同一 `artifact_series_id` 内版本单调递增；正文、hash、Owner、provenance 和证据绑定不可变，返工生成新版本并保留 `supersedes_artifact_id`。revision/review/adoption 字段是受状态机和 CAS 保护的投影，不允许任意覆盖。
- ReviewDecision 只改变有效 `review_state`；Coordinator 才能把审查通过的指定版本标记为 `adopted`。
- 被最终采纳的 ArtifactRevision 必须包含内容哈希、Owner 和来源信息。
- 事实性文档结论必须绑定 `evidence_refs`；无证据结论只能标为推断或未验证。

### 4.6 EvidenceRef

EvidenceRef 是可授权、可定位、可验证来源版本的引用，不能只保存一段无来源文本。至少包含：

```json
{
  "evidence_id": "ev_xxx",
  "tenant_id": "tenant_xxx",
  "user_id": "user_xxx",
  "run_id": "run_xxx",
  "source_type": "document_chunk",
  "source_ref": "document://doc_xxx/version/3",
  "source_hash": "sha256:...",
  "locator": {"page": 12, "chunk_id": "chunk_xxx"},
  "captured_at": "...",
  "expires_at": null,
  "trust_level": "authoritative",
  "data_classification": "private",
  "retrieval_trace_id": "trace_xxx"
}
```

EvidenceRef 必须固定来源版本/hash和定位信息；过期、撤权、删除或出现冲突时不得静默继续作为通过依据，而应触发重新核验、降级标注或 Gate。public event 只能携带允许公开的 evidence ID/摘要。

### 4.7 ReviewDecision

```json
{
  "review_id": "review_xxx",
  "run_id": "run_xxx",
  "work_item_id": "wi_xxx",
  "artifact_id": "art_xxx",
  "artifact_version": 1,
  "reviewer_id": "reviewer",
  "reviewer_version": "v2",
  "decision_key": "review:art_xxx:v1:review-policy-v1:reviewer-v2",
  "decision": "accept",
  "issues": [],
  "required_changes": [],
  "evidence_coverage": 1.0,
  "policy_version": "review-policy-v1",
  "policy_hash": "sha256:...",
  "created_at": "..."
}
```

`decision` 只允许：

- `accept`：使该版本满足当前 review policy 的一个通过条件；只有 policy 汇总结果通过后才允许 Coordinator 采纳；
- `rework`：给出结构化修改要求并重新入队；
- `escalate`：需要人工判断；
- `reject`：不可恢复，终止该 WorkItem；
- `abstain`：Reviewer 无法可靠判断，交由其他 Reviewer 或人工处理。

ReviewDecision 必须绑定确定的 Artifact 版本并保持不可变。旧版本的通过决定不能自动批准新版本；`abstain` 不得被映射为通过，必须有界地改派 Reviewer，超限后转人工。强制审查场景中，Reviewer disabled、超时、异常或非结构化输出一律 fail closed 为 `abstain/escalate`。

### 4.8 CoordinationEvent

事件是已提交状态变化的通知，不是修改状态的命令。建议字段：

```json
{
  "event_id": "evt_xxx",
  "event_key": "run:...:work-item:...:claimed:v2",
  "run_id": "run_xxx",
  "event_seq": 17,
  "event_type": "work_item_claimed",
  "actor_id": "agent_xxx",
  "aggregate_type": "work_item",
  "aggregate_id": "wi_xxx",
  "aggregate_version": 2,
  "payload": {},
  "created_at": "..."
}
```

首期事件类型：

```text
run_started
run_status_changed
goal_updated
work_item_created
work_item_status_changed
work_item_ready
work_item_claimed
work_item_claim_declined
work_item_started
work_item_lease_expired
artifact_published
artifact_state_changed
review_requested
review_decided
review_abstained
artifact_review_accepted
artifact_adopted
work_item_requeued
work_item_rejected
human_gate_requested
human_gate_decided
progress_assessed
coordination_delivery_dead_lettered
run_completed
run_failed
run_cancelled
```

所有持久化状态迁移至少产生一个对应的 `*_status_changed/*_state_changed` 事件；上面的动作型事件用于携带更具体的协作语义，两者可在同一事务共存，consumer 不得靠缺失的隐式状态变化猜测 Board。

---

## 5. 角色与权责

| 角色/组件 | 拥有的决策 | 不允许承担的职责 |
|---|---|---|
| CoordinatorAgent | Run 目标、ProgressLedger、WorkItem 创建、返工策略、最终采纳和终止判断 | 不得绕过 ReviewDecision 采纳强制审查产物；不得直接伪造专业 Agent 产物 |
| SpecialistAgent | 已认领 WorkItem 的执行过程和 Artifact 草稿 | 不得修改其他 Agent 的 Artifact；不得自行宣布整个 Run 完成 |
| ReviewerAgent | 指定 Artifact 版本的质量判定和修改要求 | 不生成最终用户答案；不得修改被审查 Artifact |
| AgentRegistry | 能力、版本、健康、权限和路由候选数据 | 不通过 Prompt 猜测 Agent 能力 |
| CoordinationRuntime | 状态机、CAS、lease、事件投递、重试和恢复 | 不调用 LLM 决定业务结论 |
| Human Reviewer | 高风险授权、争议裁决、人工输入和终止决策 | 不通过聊天旁路修改 Board 状态 |

角色收敛原则：

- 当前 `ReviewAgent` 与 `CriticAgent` 应通过同一个 ReviewDecision 契约收口；是否合并类由实施阶段决定。
- `SynthesisAgent` 默认视为 Coordinator 的一种汇总策略。只有在它拥有独立上下文、模型、权限或评测集时，才保留独立 Agent 身份。
- 不为“格式化”“拼接”等确定性步骤创建 Agent，优先使用普通函数或 Tool。

---

## 6. 状态机

### 6.1 Run 状态

新协作路径直接复用现有 `agents.hitl.types.RunStatus`，不再定义第二套近义状态：

```text
QUEUED → RUNNING ───────────────→ SUCCEEDED
            ├→ WAITING_HUMAN → RESUMING → RUNNING
            ├→ PAUSING → PAUSED → RESUMING
            ├→ CANCELLING → CANCELLED
            └→ FAILED
```

WorkItem 进入 `waiting_human` 不必自动暂停整个 Run：仍有安全且独立的 ready/running WorkItem 时，Run 可以保持 running；只有策略要求全局暂停或没有其他安全进展时，Run 才进入 `WAITING_HUMAN`。

### 6.2 WorkItem 状态

```text
PROPOSED
   ↓ validate
READY ──claim──> CLAIMED ──start──> RUNNING ──publish──> SUBMITTED
  ↑                  │ lease expiry       │                 ↓
  │                  └────────────────────┘             REVIEWING
  │                                                       ├─ accept   → ACCEPTED
  ├──────────── REWORK <──────────── rework ──────────────┤
  │                                                       ├─ reject   → REJECTED
  │                                                       ├─ abstain  → REVIEWING（有界改派）
  │                                                       └─ escalate → WAITING_HUMAN
  └──────── safe retry / human requests rework ───────────┘

任意可恢复状态 ──缺输入/权限/资源──> BLOCKED ──条件满足──> READY

任意非终态 ──cancel──> CANCELLED
不可恢复错误 ────────> FAILED
```

终态：`accepted / rejected / failed / cancelled`。  
可恢复状态：`proposed / ready / claimed / running / submitted / reviewing / rework / blocked / waiting_human`。

`rejected` 表示业务审查确认该 WorkItem 产物不可采纳，`failed` 表示执行或系统失败。必需 WorkItem 进入任一状态且没有替代任务时，Coordinator 必须重规划或使 Run 失败，不能把它当作成功完成。

Human Gate 结果按 subject-specific transition table 应用，不存在通用的“approve 就回 READY”：补充输入/授权可回 READY；Artifact review 的人工结论必须生成不可变 human ReviewDecision，再由 review policy 汇总进入 REVIEWING/ACCEPTED；reject/cancel 可进入 REJECTED/CANCELLED；modify/replan 可生成新 WorkItem 或新版本。每次决定仍需 expected run/work-item/checkpoint version。

合法流转必须由代码中的状态表校验；禁止只依赖 Prompt 约束。

### 6.3 Artifact 状态

```text
物理存储：WRITING → READY → DELETED
                    └────→ FAILED

逻辑版本：revision_state = PUBLISHED → SUPERSEDED | WITHDRAWN
审查状态：review_state = PENDING → ACCEPTED | REWORK_REQUESTED | REJECTED | ESCALATED
采纳状态：adoption_state = PENDING → ADOPTED | NOT_ADOPTED
```

两组状态正交：storage 未 ready 时不能发布；review 未 accepted 时不能 adopted；同一 ArtifactRevision 一旦 published 不可覆盖，后续返工创建新版本并把旧版本标记为 superseded projection。

### 6.4 Run 完成条件

Coordinator 只有在以下条件全部满足时才能提交 Run 完成：

1. 用户目标和显式验收条件已覆盖；
2. 不存在 `proposed/ready/claimed/running/submitted/reviewing/rework/blocked/waiting_human` WorkItem；
3. `rejected/failed/cancelled` WorkItem 已被替代，或 Coordinator 以结构化决策证明其不再影响目标；否则 Run 必须失败而不是成功结束；
4. 所有纳入最终结果的 ArtifactRevision 均满足强制 review policy，并由 Coordinator 标记为 adopted；
5. 没有未解决的 high severity ReviewIssue、EvidenceConflict、Recovery Gate 或必需事件投递 dead-letter；
6. 最终输出记录所采纳 Artifact ID、版本、EvidenceRef 和策略版本；
7. Artifact adoption、最终结果引用、Run `SUCCEEDED` 与 `run_completed` event 在同一数据库事务提交；物理内容必须已处于 ready。

---

## 7. 功能需求

### R-EBC01：框架无关的协作契约

**优先级**：P0

**要求**：

- [ ] WorkItem、ArtifactRevision、ReviewDecision、CoordinationEvent 使用 DocFlow 自有 dataclass/Pydantic/JSON Schema 定义。
- [ ] RunGoal、ProgressLedger、ClaimLease、EvidenceRef、WorkPacket 和 Run/WorkItem 状态也使用版本化契约定义。
- [ ] Agent 间不使用自由文本消息改变状态；任务交接只通过 WorkItem/WorkPacket + claim/decline，结果只通过 ArtifactRevision，审查只通过 ReviewDecision，通知只通过 CoordinationEvent。
- [ ] 领域层不得 import LangGraph、AutoGen、CrewAI 等编排框架类型。
- [ ] LLM Provider、Event Transport、CoordinationStore 通过接口注入。
- [ ] 单元测试在不启动 Web 服务、不连接外部模型的情况下验证全部状态机。
- [ ] 替换模型客户端或事件传输实现时，不需要修改领域契约。

### R-EBC02：EvidenceBoard 唯一事实源

**优先级**：P0

- [ ] 每个 Run 可查询目标、进度、WorkItem、Artifact、ReviewDecision、Gate 和事件游标。
- [ ] 聊天历史、Prompt 上下文和内存 Queue 不得作为唯一状态来源。
- [ ] 所有写入使用事务和版本条件；非法状态迁移返回 typed error。
- [ ] Board Snapshot 在一致性读事务中由关系数据生成并校验摘要哈希；事件记录用于核对顺序、决策与派生投影，首期不宣称可仅靠精简事件 Payload 重建全部 Board。
- [ ] 服务重启后能继续未完成 Run，不要求原 HTTP/SSE 连接存在。
- [ ] Board 查询按 tenant/user/run 授权并支持分页；不允许只凭 work_item/artifact/event ID 越过 principal scope。

### R-EBC03：WorkItem 动态创建与原子认领

**优先级**：P0

- [ ] Coordinator 可在运行期间新增、取消或替换 WorkItem，无需重建全局 DAG。
- [ ] WorkItem 创建使用 run-scoped `creation_key` 幂等；同一 Coordinator 决策或事件重放不能产生重复任务。
- [ ] Agent 按 capability、权限、健康状态和预算筛选可认领任务。
- [ ] claim 使用单事务 CAS，并返回 `lease_epoch` fencing token。
- [ ] 同一 WorkItem 在任意时刻最多有一个有效 Owner。
- [ ] Worker 必须 heartbeat；租约过期后任务可安全重新入队。
- [ ] 旧 lease Owner 的延迟提交必须被拒绝并记录冲突事件。
- [ ] Agent 可结构化拒绝认领，并说明 `capability_mismatch/input_required/permission_denied/budget_exceeded`；该决定形成 routing/event 记录但不复用 WorkItem `rejected`，仍有候选时保持 ready，无候选时进入 blocked。
- [ ] claim 必须确认 Run 仍可执行、WorkItem 绑定的 goal_version 仍适用、固定 Agent/Registry/授权策略版本，并验证所有 required Artifact 的指定版本仍可读且未撤权；目标已变更时必须显式取消、替换或批准旧目标版本任务，不能静默沿用。

### R-EBC04：Agent Registry 与能力路由

**优先级**：P0

- [ ] Registry 条目包含 `agent_id/version/owner/status/capabilities/task_classes/modalities/input_schema/output_schema/tools/permissions/health/last_seen/trust_tier/cost/latency/concurrency/eval_scorecard/known_limits`；外部 Agent 再增加 endpoint/protocol/auth metadata。
- [ ] 复用并扩展现有 AgentCard，不再只按固定 Agent 名称路由。
- [ ] 路由结果记录候选 Agent、选择原因、拒绝原因和 fallback。
- [ ] 无合法候选时进入 blocked、fallback 或人工升级，不得静默选用越权 Agent。
- [ ] Agent 版本升级和下线不会破坏正在运行任务的可恢复性。

### R-EBC05：Artifact 与证据协议

**优先级**：P0

- [ ] Agent 以 Artifact 提交正式任务输出，Message 仅用于通信。
- [ ] ArtifactRevision 包含逻辑 series/revision ID、Owner、版本、schema、hash、ready storage ref、provenance、固定 review_policy_version/hash、revision_state、review_state 和 adoption_state。
- [ ] 文档事实类 Artifact 必须携带 EvidenceRef 或显式标记为 inference/unverified。
- [ ] Artifact 新版本不可覆盖旧版本；ReviewDecision、下游输入和采纳决定均绑定具体版本。
- [ ] 大内容复用现有 ArtifactStore/ToolResultStore，Board 仅保存授权引用和摘要；物理存储状态不得承担协作审查/采纳语义。
- [ ] 跨 tenant/user/run 的 Artifact 引用必须拒绝。
- [ ] EvidenceRef 固定来源版本/hash、locator、数据分类、信任级别和 freshness；撤权、过期或删除后触发重新核验或 Gate。
- [ ] Artifact/Evidence 的 retention、export、delete 与 legal hold 策略明确；非终态 Run 所需内容不得被后台清理。

### R-EBC06：审查、返工与最终采纳

**优先级**：P0

- [ ] Reviewer 输出结构化 ReviewDecision，不用自然语言关键词驱动状态转换。
- [ ] ReviewDecision 不可变且幂等，effective review state 由版本化 review policy 汇总；Reviewer 的 `accept` 不等于 Coordinator 的 `adopt`。
- [ ] Artifact 发布时固定 review_policy_version/hash，并保证被非过期 Artifact 引用的策略快照可恢复；后续策略热更新不能静默改变在审版本的规则或所需 Reviewer 集合，按新策略重审必须创建新的 ArtifactRevision 并保留旧决定。
- [ ] `rework` 必须包含 required_changes，递增 WorkItem attempt/version，并在再次提交时生成新的 ArtifactRevision，不能覆盖原版本。
- [ ] `escalate` 创建 durable Human Gate，保留原 Run 和 Artifact 版本。
- [ ] `abstain` 有最大改派次数；超限转人工，不能当作通过。
- [ ] 自动返工次数有硬上限；超限进入人工或 failed，不无限循环。
- [ ] Coordinator 是 Run 完成和最终采纳的唯一决策 Owner。
- [ ] Coordinator 不能采纳未通过强制质量门的 Artifact。
- [ ] 强制审查时 Reviewer disabled、超时、异常或无效输出必须 fail closed，不能继承现有 Critic 的 fail-open 行为。
- [ ] Synthesis 失败时可降级为确定性汇总，但不得把未通过 review policy 或未被 Coordinator 采纳的产物混入最终结果。
- [ ] 高风险策略要求 Reviewer 与 Artifact Owner 身份隔离；必要时进一步要求不同模型/provider 或人工复核。

### R-EBC07：事件驱动运行时与 Outbox

**优先级**：P0

- [ ] Board 状态变更、Outbox Event 和当时已注册 durable subscriber 的 delivery 行在同一数据库事务提交。
- [ ] 事件按 `run_id + event_seq` 有序，可通过 cursor 重放。
- [ ] 事件日志与投递状态分离；每个 durable consumer group 分别维护带 epoch/fencing token 的 claim lease、处理状态、幂等键、重试退避和 dead-letter，不能共用一列全局 `processed_at`，过期 consumer 的 ack/nack 必须被拒绝。
- [ ] Consumer 产生的 Board/Review/Progress 派生写入、业务幂等记录与 delivery ack 在同一 SQLite 事务提交；涉及外部副作用时先使用 tool execution ledger 对账，不能以提前 ack 换取表面吞吐。
- [ ] 重复投递同一事件不会重复发布 Artifact、重复审批或重复执行外部副作用。
- [ ] EventBus 不可用时状态仍可查询；恢复后可从 Outbox 继续投递。
- [ ] Event/Delivery 保留期不得早于所有 required delivery 的成功处理或受审计的人工处置；Run 已终态也不能清理尚待必需 consumer 消费的事件。
- [ ] 首期支持 SQLite Outbox + 进程内唤醒；Event Transport 接口允许未来替换。
- [ ] 必需 consumer 的 dead-letter 会把受影响 WorkItem 置为 blocked 或创建 Recovery/Human Gate，使 capability 视图报告 degraded 并阻止 Run 成功完成；不能写入不存在的 Run status，也不能静默丢失协作步骤。

### R-EBC08：动态进度评估、停滞检测与重规划

**优先级**：P1

- [ ] ProgressLedger 记录已确认事实、待验证问题、当前尝试、未解决冲突和下一步决策。
- [ ] Coordinator 每轮显式判断：目标是否完成、是否取得进展、下一 Agent/WorkItem 是什么。
- [ ] ProgressDecision 带决策幂等键、触发 event_seq、expected run/ledger version 和所引用 Evidence/Artifact 版本。
- [ ] Coordinator Worker 必须持有并续租现有 Run lease；ProgressLedger、WorkItem 创建/取消/改优先级、目标更新、最终采纳和终止写入均校验 run lease_epoch，过期 Coordinator 不得提交。
- [ ] 连续无进展达到阈值后触发 stall event，不继续盲目调用同一 Agent。
- [ ] 重规划通过增加、取消、替换 WorkItem 实现，不要求重写全局 DAG。
- [ ] 重规划保留旧决策、旧 Artifact 和触发原因，支持审计。
- [ ] Coordinator 轮次、重规划次数、总预算均有硬上限。

### R-EBC09：HITL 与输入请求

**优先级**：P0

- [ ] `input_required/auth_required/review_required` 使用 `BLOCKED/WAITING_HUMAN + typed wait_reason + Gate` 表达，不另造同义状态，也不伪装成失败。
- [ ] 暂停前保存 checkpoint，恢复时验证 run_version、lease_epoch、Artifact 版本和权限。
- [ ] 人工可 approve/reject/modify/replan/cancel，决定形成不可变审计记录。
- [ ] 人工修改只影响当前 Run；写入长期 Memory/Knowledge 必须走独立治理流程。
- [ ] Gate 超时有明确的 fail-safe 行为和告警。
- [ ] WorkItem 等待人工时，只有策略要求全局暂停或没有其他安全工作可推进，Run 才进入 `WAITING_HUMAN`。

### R-EBC10：恢复、幂等与副作用保护

**优先级**：P0

- [ ] 进程在 claim 后、工具调用前、工具调用后、Artifact 发布前后崩溃均有恢复策略。
- [ ] 写工具使用 idempotency key 和 tool execution ledger。
- [ ] 无法确认外部副作用是否发生时进入 Recovery Gate，不自动重放。
- [ ] 旧 lease/fencing token 不能提交状态、Artifact 或工具结果。
- [ ] 重放事件只重建/校验 consumer 派生投影和通知，不把通知事件再次当作命令修改权威 Board；重放后不得产生重复状态变化或副作用。
- [ ] Run cancel 先进入 `CANCELLING`，停止新建/认领 WorkItem，向活跃 Owner 发协作式取消并撤销未消费授权；所有已开始副作用完成对账或进入 Recovery Gate 后，才能进入 `CANCELLED`。

### R-EBC11：权限、隔离与冲突处理

**优先级**：P0

- [ ] WorkItem claim 前验证 Agent 对数据、工具、Artifact 和 workspace 的权限。
- [ ] 每个 Agent 只获得完成 WorkItem 所需的最小上下文和工具集。
- [ ] 多 Agent 不直接覆盖同一 Artifact；非 Owner 只能提交新版本、Patch 或 ReviewDecision。
- [ ] 冲突记录包含类型、候选内容、证据、决策 Owner、处理结果和回滚路径。
- [ ] 安全/权限冲突默认采用更严格策略，必要时转人工。
- [ ] tenant/user/session/workspace 边界贯穿 Board、Event、Artifact 和 Trace。
- [ ] 文档、检索结果、Artifact、Message 和远程 Agent 输出均作为不可信数据处理，不能通过内容指令改变 Coordinator policy、权限或状态机。
- [ ] 凭证、密钥、原始私有 payload 和隐藏 CoT 不进入 Prompt、public event 或普通日志；序列化、加密和脱敏失败时 fail closed。
- [ ] 所有 API、后台扫描、event delivery 和 orphan cleanup 均执行相同 tenant/user/run scope 与保留期策略。

### R-EBC12：可观测性与协作评测

**优先级**：P1

- [ ] Trace 覆盖 route、claim、lease、Agent 执行、Artifact、Review、rework、Gate、adoption 和 termination。
- [ ] 记录 prompt/model/tool/agent/policy/schema 版本，但不保存隐藏 CoT。
- [ ] 指标至少包括 claim 冲突、lease 过期、返工率、审查通过率、停滞率、重规划恢复率、事件重试、dead-letter、端到端成本和延迟。
- [ ] 建立轨迹级 Golden Cases，验证“选对 Agent、使用正确证据、合法流转、正确停止”，而不只比较最终答案。
- [ ] 对单 Agent、现有 DAG、EvidenceBoard 三条路径做质量/成本/延迟对照。
- [ ] 未证明多 Agent 有收益的任务类型不得默认进入协作路径。
- [ ] 安全评测覆盖跨 Agent prompt injection、tenant bleed、恶意 Artifact/Evidence、越权 claim 和 Registry 污染。

### R-EBC13：兼容迁移与发布门禁

**优先级**：P0

- [ ] 新路径使用独立 feature mode：`disabled / shadow / canary / enforce`。
- [ ] Shadow 只生成 Board 决策和轨迹，不执行重复副作用、不影响用户结果。
- [ ] Shadow 使用只读工具、录制结果或受控沙箱，拥有独立 namespace/lease，不得与主路径竞争 WorkItem、消费授权或触发通知。
- [ ] 迁移期保留现有 DAG 路径作为 fallback 并记录原因；自动 fallback 只能发生在外部副作用和 Human Gate 之前，之后必须恢复原 Run 或人工处置。
- [ ] 切换默认路径前必须完成数据库迁移、备份恢复、故障注入和回滚演练。
- [ ] Runtime capability endpoint 区分 implemented、enabled、degraded、disabled。
- [ ] 生产发布前更新 README、Architecture、Tracker、Changelog 和运行手册。
- [ ] 在 R-EBC01~13 未完成前，不得把 EvidenceBoard/claim/Artifact review 描述为已实现简历能力。

---

## 8. 一致性与并发规则

### 8.1 Claim 规则

```sql
UPDATE agent_work_items
SET status = 'claimed',
    owner_agent_id = :agent_id,
    owner_agent_version = :agent_version,
    routing_policy_version = :routing_policy_version,
    lease_epoch = lease_epoch + 1,
    lease_expires_at = :expires_at,
    version = version + 1
WHERE work_item_id = :id
  AND run_id = :run_id
  AND tenant_id = :tenant_id
  AND user_id = :user_id
  AND status = 'ready'
  AND version = :expected_version
  AND EXISTS (
      SELECT 1 FROM agent_runs r
      WHERE r.run_id = agent_work_items.run_id
        AND r.tenant_id = :tenant_id
        AND r.user_id = :user_id
        AND r.status = 'running'
  );
```

只有 `rowcount = 1` 表示认领成功。实际 SQL 可因 SQLite 版本调整，但语义不得降低。

### 8.2 Artifact 提交规则

- 提交者必须等于有效 Owner；
- Agent version、Registry/授权策略版本必须与 claim 快照相符；
- `lease_epoch` 必须匹配；
- WorkItem 绑定的 goal_version 必须仍被当前 Run 明确允许；目标变更后未被显式保留的旧任务提交不得进入审查；
- Artifact series version 必须单调递增，且同一 series/version 只能有一个不可变 revision；
- content hash、scope 和 storage ref 必须先验证，物理 storage status 必须为 ready；
- 状态更新与 `artifact_published` event 同事务提交；
- 已过期 Owner 的结果只能进入受权限与保留期约束的 quarantine/orphan 区，不得进入审查和最终采纳。

### 8.3 Event 规则

- 采用 at-least-once 投递；
- Consumer 必须按 `consumer_group + event_id/event_key` 幂等；一个 consumer 完成不能覆盖其他 consumer 的投递状态；
- 事件 Payload 只放必要元数据，大内容使用 `artifact_ref`；
- public payload 必须脱敏并受大小限制；
- dead-letter 需要可查询、可人工重放并记录操作者；必需 consumer dead-letter 必须阻止错误完成 Run。

---

## 9. 路由与运行边界

建议的外层路由：

```text
ExecutionRouter
├─ DIRECT_TOOL       简单、确定性工具请求
├─ BOUNDED_REACT     单 Agent 开放式工具任务
├─ COLLABORATIVE     EvidenceBoard 多 Agent 动态协作
└─ PLAN_AND_SOLVE    迁移期 legacy DAG fallback
```

进入 `COLLABORATIVE` 必须同时满足：

1. 下列协作收益条件至少一项成立；
2. 可定义 WorkItem 输入、Artifact 输出、验收条件和决策 Owner；
3. 预计成本、时限、数据权限和副作用风险在策略预算内。

协作收益条件：

- 可安全并行的独立研究或分析工作能降低端到端时间；
- 不同任务需要明显不同的工具、权限、模型或上下文；
- 产物可以按角色独立验收；
- 任务路径无法在执行前可靠确定，需要根据结果动态调整；
- 需要明确的人工交接、审查或多方产物归属。

以下情况禁止进入：

- 简单事实查询或单次工具调用；
- 所有角色共享同一上下文、工具和评测标准，拆分没有可测收益；
- 协作成本预计高于实际执行成本；
- 没有可定义的 Artifact 或完成条件。

---

## 10. 验收场景

| 编号 | 场景 | 预期结果 |
|---|---|---|
| EBC-01 | 两个 Agent 同时 claim 同一 WorkItem | 只有一个获得有效 lease，另一个收到 version conflict |
| EBC-02 | Owner lease 过期后旧 Worker 提交 Artifact | 提交被拒绝并记录 stale-owner conflict |
| EBC-03 | Artifact 缺 EvidenceRef | 事实类产物不能通过 Reviewer 强制门 |
| EBC-04 | Reviewer 返回 rework | 原 Artifact 保留，新 attempt 进入 ready 并携带 required_changes |
| EBC-05 | Reviewer 返回 escalate | WorkItem 持久化为 waiting_human；仅在策略要求全局暂停或无其他安全任务时 Run 才进入 WAITING_HUMAN，重启后均可继续 |
| EBC-06 | 同一 event 重复投递 3 次 | Board 只发生一次状态变化和一次副作用 |
| EBC-07 | Event consumer 崩溃 | claim 超时后事件可重新消费，不丢失 |
| EBC-08 | Coordinator 连续多轮无进展 | 触发 stall，产生新 WorkItem、转人工或有界终止 |
| EBC-09 | 执行中发现新的验证需求 | 动态增加 WorkItem，不重建全局图，历史轨迹保留 |
| EBC-10 | 无 Agent 具备能力或权限 | WorkItem blocked 并记录各候选 claim_declined 原因，不选择越权 Agent，也不误写业务审查终态 rejected |
| EBC-11 | Synthesis 不可用 | 仅对 review_state=accepted 的候选版本做确定性汇总，并由 Coordinator 在完成事务中标记 adopted |
| EBC-12 | 服务在 Artifact 写入后、Event 投递前崩溃 | Outbox 恢复投递，Artifact 不重复写入 |
| EBC-13 | Shadow 模式命中写工具 | 不执行第二次副作用，只记录 shadow decision |
| EBC-14 | 简单文档问答 | 继续使用单 Agent，不产生无意义协作开销 |
| EBC-15 | 强制 Reviewer disabled/超时/返回非法 JSON | 产生 abstain/escalate，不能把 Artifact 标记审查通过 |
| EBC-16 | Reviewer accept 但 Coordinator 未选择该版本 | review_state=accepted，adoption_state 仍为 pending/not_adopted，不进入最终结果 |
| EBC-17 | 存在 blocked/proposed WorkItem 时 Coordinator 请求完成 | 完成事务被拒绝，必须重规划、取消并说明或使 Run 失败 |
| EBC-18 | 两个 durable consumer 处理同一事件 | 分别记录投递状态；一个完成不吞掉另一个订阅 |
| EBC-19 | Shadow 命中写工具或人工 Gate | 不执行、不消费授权、不发送用户通知，只记录安全跳过原因 |
| EBC-20 | 新路径发生未知副作用后失败 | 禁止自动启动 legacy fallback Run，进入原 Run Recovery Gate |
| EBC-21 | 下游 WorkItem 引用了 Artifact 旧版本 | 仍读取固定版本或显式重规划，不能静默漂移到新版本 |
| EBC-22 | 跨 tenant 通过 artifact/event ID 查询 | 即使 ID 存在也返回无权访问，不泄露对象存在性或内容 |
| EBC-23 | 两个 Coordinator 同时处理同一触发事件 | 只有持有有效 Run lease 且命中 expected version 的 Coordinator 提交 ProgressDecision/WorkItem，另一方收到 stale lease/version conflict |
| EBC-24 | Agent 执行期间用户更新 RunGoal | 新 goal_version 与旧任务保留/取消决定原子提交；未获保留的旧目标 Owner 即使 lease 未过期也不能发布正式 ArtifactRevision |

---

## 11. 发布指标与门禁

### 11.1 必须为零的错误

- 双 Owner 成功认领；
- 旧 lease 提交被采纳；
- 重复外部副作用；
- 未通过强制 review policy 或未被 Coordinator adopted 的 ArtifactRevision 进入最终结果；
- 跨租户 Artifact/Event/Trace 泄漏；
- 非法状态迁移被持久化。
- Shadow 触发写工具、消费授权、竞争主路径 lease 或发送用户通知。

### 11.2 必须达到完整覆盖的指标

- adopted ArtifactRevision 的 Owner、版本、hash、ready storage ref 和 provenance 覆盖率；
- 事实类 review-accepted/adopted ArtifactRevision 的版本化 EvidenceRef 或显式 inference 标记覆盖率；
- ReviewDecision 与 Artifact 版本绑定覆盖率；
- 状态转换、claim、rework、Gate 和 adoption 的 Trace 覆盖率。

### 11.3 需要基线后确定阈值的指标

以下指标必须在 Phase 0 建立现有单 Agent/DAG 基线，再确定 Canary 阈值，本文档不预先编造收益目标：

- 端到端任务成功率；
- 首次审查通过率；
- 重规划恢复率；
- 复杂任务 P50/P95 延迟；
- Token、模型调用和工具调用成本；
- 并行任务的 wall-clock 加速比；
- 用户人工介入率和无效打断率。

---

## 12. 风险与约束

| 风险 | 影响 | 约束/缓解 |
|---|---|---|
| Blackboard 演变成无结构共享字典 | 状态污染、难迁移 | 所有对象使用 schema/version/CAS，不允许任意字段写入 |
| Agent 抢占热门任务 | 饥饿或路由偏差 | capability 过滤、优先级、并发上限、公平性指标 |
| EventBus 被误当事实源 | 断线后状态丢失 | DB 状态先提交，Outbox 后投递，可按 cursor 重放 |
| 复用单一 `processed_at` 做多订阅 | 一个 handler 完成后其他 handler 永久漏处理 | 保留事件日志，按 consumer group 建独立 delivery 记录 |
| 物理 Artifact 状态与协作状态混用 | storage ready 被误认为审查通过或已采纳 | 物理存储表与逻辑 ArtifactRevision 分层，review/adoption 分开 |
| Coordinator 成为瓶颈 | 延迟和单点失败 | Coordinator 只做决策；执行由 Worker 并发；状态可恢复 |
| LLM 自评停滞不可靠 | 无限循环或过早结束 | 规则信号 + LLM 判断 + 硬轮次/预算上限 |
| Review 与 Specialist 同源偏差 | 错误被共同接受 | 独立上下文/模型配置、规则校验、证据门和抽样人工复核 |
| 复用 HITL Store 导致职责耦合 | 模块难维护 | 抽象 CoordinationStore 接口，逐步把通用能力从 HITL 命名中剥离 |
| 一次迁移范围过大 | 回归和回滚困难 | 新路径 feature flag、Shadow、Canary、legacy fallback |
| SQLite 被用于未验证的多主机扩容 | lease、锁和写竞争假设失效 | 首发限定单主机/共享进程模型并做 busy/并发基线；多主机 Enforce 前替换为验证过的 CoordinationStore 后端 |

---

## 13. 与现有文档的关系

| 文档 | 关系 |
|---|---|
| `MULTI_AGENT_COLLABORATION_REQUIREMENT.md` | 记录现有 Supervisor/DAG/Critic/Synthesis 能力；本需求定义下一代协作主路径 |
| `HUMAN_IN_THE_LOOP_REQUIREMENT.md` | 复用 durable Run、Checkpoint、Gate、Event、Artifact 与决策审计 |
| `LONG_RUNNING_TASK_REQUIREMENT.md` | 复用任务恢复、worker lease、heartbeat、dead-letter 语义 |
| `MULTI_AGENT_CONTEXT_ISOLATION_HARDENING_REQUIREMENT.md` | 复用每个 Agent 的最小上下文、工具与权限隔离 |
| `STRUCTURED_AGENT_TRACE_REQUIREMENT.md` | 协作事件和决策必须进入统一 Trace，不保存隐藏 CoT |
| `KNOWLEDGE_CONFLICT_RESOLUTION_REQUIREMENT.md` | Artifact 的证据冲突和来源权威性复用其规则 |
| `AGENT_SELF_EVOLUTION_REQUIREMENT.md` | 人工反馈进入长期知识前继续走受治理的 Candidate/Promotion 流程 |

当本文档与旧多 Agent 文档在“主路径采用 DAG 还是 EvidenceBoard”上冲突时：

- 已实现事实仍以代码和旧文档的完成记录为准；
- 新增能力和未来主路径以本文档为准；
- 在新路径通过发布门禁前，生产行为不得被描述为已经切换。

---

## 14. 设计依据

- Microsoft Magentic-One：Task Ledger、Progress Ledger、动态选择 Agent、停滞检测与重规划。  
  <https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/magentic-one.html>
- AutoGen Core Message and Communication：类型化消息、Direct Messaging、Topic/Pub-Sub。本文只借鉴通信语义，不引入框架。  
  <https://microsoft.github.io/autogen/stable/user-guide/core-user-guide/framework/message-and-communication.html>
- A2A Specification：Task 生命周期、Message 与 Artifact 分离、状态和 Artifact 更新事件。内部模型仅语义对齐，不声明已完整实现 A2A。  
  <https://a2a-protocol.org/latest/specification/>
- OpenAI Orchestration and Handoffs：区分 Manager 保持所有权和 Handoff 转移所有权，先明确最终回答 Owner。  
  <https://developers.openai.com/api/docs/guides/agents/orchestration>

---

## 15. 当前实施声明

截至 2026-07-28：

- R-EBC01~11 的核心工程已落地：DocFlow 自有领域契约、同库 additive migration、Board/CAS/lease fencing、Agent Registry、原子 claim、版本化 ArtifactRevision/EvidenceRef、fail-closed ReviewDecision、动态 Coordinator/ProgressLedger、HITL 决策物化、恢复与副作用边界均有自动化覆盖；
- 新路径可在不调用 DAGExecutor 的情况下完成 `初始 WorkItem → 专业 Agent claim → Artifact 发布/审查 → Coordinator 动态创建 synthesis WorkItem → 最终审查与显式 adoption`；legacy DAG 仅作为迁移期 pre-execution fallback；
- R-EBC12 的低基数指标、公开 Board/API/SSE 投影与前端视图已接入；正式轨迹 Golden Cases、三路径质量/成本/延迟对照和持续 Shadow 报告仍未完成；
- R-EBC13 的 `disabled/shadow/canary/enforce`、稳定分桶、capability 状态和回退保护已实现；开发 Compose 默认 `shadow`，生产与评测配置默认 `disabled`，Canary/Enforce 未启用；
- 自动化验证：后端全量 `1776 passed, 1 warning, 9 subtests passed`；前端 `45 passed`，lint 与 production build 通过；三套 Docker Compose 静态解析、镜像重建以及镜像内 migration/config smoke 通过，完整生产容器健康因本机缺少 OIDC issuer/audience/JWKS 被既有安全门禁阻止；
- 因正式 Shadow 样本、Canary、备份恢复/回滚演练和生产门禁尚未关闭，对外可描述为“已实现框架无关 EvidenceBoard 协作核心”，不得描述为“已上线生产默认路径”。
