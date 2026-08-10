# DocFlow Human-in-the-loop（HITL）— 需求规格

日期：2026-07-14
状态：Core HITL 工程链路已落地；candidate-only Evolution/Validation/STAGED Wiki 已独立落地；production 保持默认关闭；DAG 增量恢复、HITL Promotion、ACTIVE 发布与生产灰度门禁尚未完成

> 2026-07-28 存储更新：HITL Run/Checkpoint/Gate/outbox 当前写 MySQL 8.4；正文中的 `DOCFLOW_DB_PATH`/SQLite 原子事务要求等价迁移为同一 MySQL transaction。

> 文档定位：定义 DocFlow 中“风险触发 → 持久化中断 → 人工决策 → 恢复原 Agent Loop → 反馈沉淀”的完整需求与验收口径。
> 何时阅读：需要判断 Agent 何时应停、如何跨进程恢复、如何在 DAG 中设置 Approval Gate，以及人工反馈如何进入 Memory/Knowledge 时阅读。
> 不负责：本文不展开逐文件实施步骤；实现顺序见 `../plans/HUMAN_IN_THE_LOOP_PLAN.md`。

---

## 0. 设计校验结论

### 0.1 总体判断

引入 HITL 值得做，而且是 DocFlow 从“能调用工具的 RAG Agent”升级为“可治理、自进化知识 Agent”的关键能力。但本项目不是从零新增一个审批按钮，而是要把已经存在但相互割裂的 ReAct、审批、后台任务、步骤恢复、DAG 和 Agent Memory 串成一个可持久化闭环。

目标闭环：

```text
Observe → Retrieve Memory/Knowledge → Plan → Act → Evaluate
                                      │
                                      └─ RiskPolicy
                                           ├─ AUTO_CONTINUE
                                           ├─ DENY
                                           └─ INTERRUPT
                                                ↓
                                      persist checkpoint + gate
                                                ↓
                              approve / reject / modify / replan / cancel
                                                ↓
                                       resume the same run
                                                ↓
                          outcome + feedback → shared Evolution candidate
                                                ↓
                                   reviewed promotion → Wiki / Graph
```

### 0.2 对输入设计的逐项校验

| 校验项 | 结论 | DocFlow 适配与修正 |
|---|---|---|
| 01 风险量化决定是否暂停 | **成立，需要增强** | 不可逆性、影响范围、不确定性是合理主轴；还需加入数据敏感度/合规硬门禁。LLM 不确定性只能增加风险，不能降低工具固有风险。禁止依赖隐藏 CoT 或“不确定词密度”，改用结构化置信字段、证据覆盖率、验证器分歧、工具错误和参数完整度。 |
| 02 Checkpoint + 异步等待 | **成立，是 P0** | 必须释放请求线程，将运行状态持久化到 MySQL；批准后恢复原 `run_id`，而不是只重放一个工具。当前单体架构先不引入 Kafka/Celery/PostgreSQL，待多实例部署再替换事件适配器。 |
| 03 DAG 中的 Approval Gate | **成立，是 P1** | Gate 应是 DAG 节点/边界，不阻塞无依赖分支。顶层任务只有在没有其他可运行分支时才进入 `WAITING_HUMAN`；最终汇总必须等待所依赖的 Gate 结束。 |
| 04 短期修正与长期学习分离 | **成立，必须严格隔离** | 当前任务中的修改进入 Working Memory/Resume Patch；长期反馈先写候选记忆和反馈事件，经过聚合、去噪、作用域和可信等级判断后才可晋升。一次 `action_approved` 绝不自动等于 `knowledge_verified`。 |
| 05 吞吐和延迟评估 | **成立，需要补全安全指标** | 除 Gate 触发率、等待时长、端到端延迟和并行分支利用率外，必须跟踪恢复成功率、重复副作用、漏拦截、无效打断、版本冲突和跨租户越权。上线前先跑 Shadow Mode。 |

### 0.3 实施前代码事实（历史基线）

> 本节保留 2026-07-14 开工前的差距快照，用于解释改造动机；当前实现状态以 0.4 和实施计划的状态矩阵为准。

| 能力 | 当前实现 | 判断 |
|---|---|---|
| ReAct Agent Loop | `agents/base.py::_handle_react()` 已支持多步工具调用、预算、失败恢复和死循环检测 | 已具备执行循环；缺少“一等中断结果”和运行级恢复入口 |
| 风险策略 | `ToolManifest` 已有 `risk_level/requires_approval/read_write/idempotent`；PreExecutionPipeline 的 `_policy_engine` 当前未注入 | 有静态风险底座；缺少按影响范围、环境、敏感度和不确定性计算的版本化 RiskPolicy |
| 步骤持久化 | `agents/task_system.py` 已有 `agent_task_steps`；`BaseAgent` 可写入 ReAct step | 部分具备；只覆盖带 `task_id` 的后台任务，状态不足以恢复完整同步会话运行 |
| 崩溃恢复 | `BackgroundRunner` 可读取最后成功步骤并重建摘要 | 部分具备；pending 残留只在已有成功步骤时检查，非幂等写仅把 step 标记 failed 后仍继续 handler，未创建可恢复人工决策 |
| 手动暂停/恢复 | `TaskStatus.PAUSED`、`pause_task()`、`resume_task()` 已存在 | 部分具备；API 和执行中的协作式暂停未接通 |
| 工具前审批 | `PreExecutionPipeline` 可返回 `approval_pending` | 已具备触发点；Agent Loop 仍把它当作失败 Observation |
| 审批生命周期 | `PermissionGate` 与 `ApprovalLifecycleManager` 分别管理两套记录和 API | 已具备基础；重复实现且主要为内存存储 |
| 审批后动作 | `/permissions/*`、`/approvals/*` 批准后调用 `tool_manager.call()` 重放工具 | 不满足 HITL 恢复；原 Agent 的规划、合成和后续步骤没有继续 |
| 可序列化状态 | `agents/approval.py` 有 `PausableState` | 类型已定义但未接入主链路，且序列化字段不足、嵌套 dataclass 反序列化不完整 |
| DAG Gate | `DAGExecutor.execute()` 接受 `checkpoint_callback` | 参数存在但未调用，`SupervisorAgent.revise_plan()` 也未接进执行循环 |
| 人工反馈记忆 | `AgentMemoryStore` 已支持 `human_verified` 和 visibility scope | 有可信治理底座；缺少从人工决策到候选记忆/知识晋升的流水线 |
| 自进化权威状态 | **历史基线：** `AGENT_SELF_EVOLUTION_REQUIREMENT/PLAN` 已定义共享 EvolutionCandidate/Artifact/Promotion，但代码尚未实施 | 2026-07-28 已由 `knowledge_evolution/` 落地 candidate-only Event/Candidate/Validation/STAGED Wiki；HITL Phase 5 必须复用该权威状态，不能另建可发布 Store |
| 运行身份与结果交付 | 当前请求只有短 `request_id`，同步聊天没有可跨请求查询的 durable `run_id`；审批后结果只由旧接口同步返回 | 缺少顶层运行身份、子执行身份以及异步恢复后的最终结果查询/推送契约 |
| Agent-as-Tool / Subagent | `agents/agent_tool.py` 会为内联 Agent 重建 `Request` 并把结果压成 `AgentToolResult`；隔离 Subagent 也生成自己的短 request id | 子执行尚无 durable `execution_id`，嵌套中断可能被压成普通工具失败；HITL 必须把 interruption 冒泡到原 top-level run |

### 0.4 2026-07-14 实施快照

| 能力通道 | 当前状态 | 代码/验证证据 | 尚未满足的发布条件 |
|---|---|---|---|
| Core 风险与持久化 | **工程已落地，默认关闭** | `agents/hitl/`、`config/hitl_risk_policy.yaml`、原子 checkpoint+Gate、AES-GCM、typed state/CAS/lease/TTL/outbox；风险标注集 `hitl-risk-v1` 为 6/6 | 尚未完成真实流量 Shadow 抽样、P95 开销和阈值复核，禁止直接启用 enforce |
| ReAct 中断/恢复 | **工程已落地** | BaseAgent/Orchestrator/Agent-as-Tool/Subagent 传播 typed interruption；restart resume、一次性 grant、执行 ledger、pause/cancel、Recovery Gate 与 opaque artifact 已有自动化测试 | 生产密钥轮换、备份恢复和长时间故障注入仍需演练 |
| API 与前端 | **工程已落地，切流受 flag 控制** | `/human-gates`、`/agent-runs`、SSE replay、signed cursor、旧 API 202 adapter、HumanGateCard、TaskPanel 与刷新后 run 轮询回取 | 旧 pending 必须先排空；真实环境中旧 API 调用量归零后才能 sunset |
| DAG Gate | **部分落地，flag 关闭** | DAG 传播 run identity、兄弟分支继续、waiting_human 汇总和 `checkpoint_callback` 已接线 | `agent_run_nodes` CRUD/CAS、受阻子图独立恢复和 plan-version 增量 replan 未完成 |
| 当前 Run Patch / Feedback | **短期修改与不可变 feedback 已落地** | modify/replan 以结构化数据进入同一 run；`human_feedback_events` 以 `decision_id` 幂等 | 约束/结果纠正的完整 typed ResumePatch schema 仍需扩展 |
| 长期 Memory/Knowledge | **candidate-only 已落地，HITL 晋升关闭** | 共享 Experience/Candidate、Wiki Checker、Validation Report、STAGED Wiki 与 paired eval 已由 `knowledge_evolution/` 落地；action/knowledge scope 仍分离 | HITL feedback consumer/Promotion Gate、ACTIVE 投影与在线召回尚未实现；不得声称 Phase 5 完成或存在 ACTIVE 知识晋升 |
| 自动化验证 | **本地通过** | 最终 HEAD 后端 `1581 passed, 2 skipped`；HITL 后续定向回归 48 passed；前端 `43 passed` 且生产构建通过；旧 task schema 与 SearXNG 探针回归已覆盖 | Docker 运行态结果见计划/Changelog；真实 Provider/Shadow/Canary 必须另行记录 |

---

## 1. 目标与边界

### 1.1 目标

1. 高风险、高影响或高不确定动作在执行前可被策略触发并暂停。
2. Agent 运行上下文可持久化，服务重启、跨请求、跨小时后仍能恢复。
3. 人工可以批准、拒绝、修改、要求重规划或取消，不局限于二元审批。
4. 批准后恢复原 Agent Loop，由 Agent 继续观察工具结果、规划和生成最终输出。
5. DAG 中只阻塞依赖 Gate 的分支，保留其他分支并行能力。
6. 人工反馈既能即时修正本次任务，也能以受治理方式沉淀到 Memory/Knowledge。
7. 全链路可审计、租户隔离、幂等且可度量。
8. 中断响应、恢复进度和最终结果均可按同一 `run_id` 查询或订阅，不依赖原 HTTP/SSE 连接仍然存活。

### 1.2 明确不做

| 非需求 | 原因 |
|---|---|
| 保存或分析模型隐藏 CoT | 不稳定且不应作为安全决策依据；只保存可公开的 reasoning summary 和结构化信号 |
| 单次反馈直接改写全局风险规则 | 噪声和恶意反馈风险高，必须聚合并人工审核版本 |
| 在线自动 fine-tuning | 只允许生成脱敏候选数据集，训练与发布是独立离线流程 |
| 对所有 Agent 步骤强制审批 | 会使系统退化为表单工作流；低风险读取默认自动执行 |
| 承诺通用 exactly-once | 外部系统通常无法保证；本项目通过幂等键、去重和执行账本实现“业务可观测的不重复副作用” |
| 第一阶段引入 Kafka/Celery/Temporal | 当前单实例 SQLite 架构不需要；接口需可替换，但不提前增加运维复杂度 |
| 通用回滚所有已执行动作 | 只有工具明确提供补偿动作/undo plan 时才支持补偿 |

---

## 2. 核心术语与状态模型

### 2.1 三种不同的“停”

| 状态 | 触发者 | 语义 |
|---|---|---|
| `WAITING_HUMAN` | 风险策略或 Agent | 等待一个具体 Gate 的人工决策，必须有关联 `gate_id` 和 checkpoint |
| `PAUSED` | 用户/管理员 | 主动暂停任务，不一定存在审批事项 |
| `BLOCKED` | 调度器 | DAG node/后台任务因依赖未满足、资源或凭证不可用而阻塞；它不是顶层 Agent Run 状态，不应混同人工审批 |

### 2.2 Agent Run 状态机

```text
QUEUED → RUNNING ─────────────────────────────→ SUCCEEDED
           ├→ FAILED
           ├→ PAUSING → PAUSED → RESUMING → RUNNING
           └→ WAITING_HUMAN → RESUMING → RUNNING

QUEUED / RUNNING / WAITING_HUMAN / PAUSED
           └→ CANCELLING → CANCELLED
```

约束：

- `PAUSING`、`RESUMING`、`CANCELLING` 是短暂状态，用于安全边界和观测；Gate 超时不是 Run 状态，必须按 Gate policy 转为重新规划、失败或取消。
- `RESUMING` 可再次进入 `WAITING_HUMAN`，也可在 checkpoint/definition/authorization 无法安全恢复时进入 `FAILED`；Gate 到期策略选择 fail 时允许 `WAITING_HUMAN → FAILED`，不能留下永远等待但已无有效 Gate 的 run。
- Run 状态转换采用独立单调递增的 `run_version` 做 compare-and-set；`checkpoint_version` 只用于 checkpoint 顺序和人工决策的 stale 校验，二者不得混用。
- 同一 `run_id` 同一时刻最多一个恢复 worker 持有 lease；每次 claim 递增 fencing token，后续 checkpoint/ledger/终态写入必须携带 token 并拒绝过期 worker，不能只依赖会过期的时间戳。
- `run_id` 在 API/Orchestrator 顶层入口创建一次并贯穿整个 top-level run；子 Agent、Agent-as-tool 和 DAG node 使用独立 `execution_id`，不得各自覆盖顶层 `run_id`。
- `run_id/execution_id/gate_id/decision_id/checkpoint_id/ledger_id/event_id/artifact_id/feedback_event_id/trace_id` 使用完整高熵 opaque ID（至少 UUID4 等级），不能复用当前 8 字符 `request_id`；provider 生成的 tool call id 原样保存并与本地 durable ID 绑定。授权始终依赖 principal/scope，而不是 ID 难猜。
- 同步聊天和后台任务统一使用 `run_id`；后台任务额外关联 `task_id`，`agent_runs` 是运行状态真相源，`agent_tasks` 只保存后台任务投影。
- 手工 `resume` 只允许恢复 `PAUSED` run，不能绕过 `WAITING_HUMAN`；后者只能通过对应 Gate 的有效决策恢复。
- Run 进入 `SUCCEEDED/FAILED/CANCELLED` 时，必须在同一 Unit of Work 中终结或取消所有仍为 `PENDING` 的 Gate、撤销未消费 grant 并写出事件；终态 run 不得残留可决策 Gate。反过来，Gate `cancel`、到期或撤销后的 Run 去向必须由 Gate policy 明确定义，不能只改 Gate 行而留下僵尸 run。

### 2.3 Gate 状态机

```text
PENDING → APPROVED
        → REJECTED
        → MODIFIED
        → REPLAN_REQUESTED
        → EXPIRED
        → REVOKED
        → CANCELLED
```

终态不可被普通用户再次修改。每个决策必须有 `decision_id` 和覆盖 `gate_id/checkpoint_version/subject_version+hash/decision/resolution_code/edited_payload/reason` 的规范化 `decision_hash`；重复提交相同决策必须幂等返回原结果，不同决策、已过期 Gate 或过期 checkpoint/subject 返回 `409 Conflict`。如果服务端已确认 Gate 绑定对象不可再安全执行，应原子地把旧 Gate 置为 `REVOKED/EXPIRED` 并按新快照创建后继 Gate，而不是无限保留必然 stale 的 `PENDING` Gate。`modify/replan` 重新评估后若仍需人工确认，必须创建带 `parent_gate_id + lineage_kind=revision` 的后继 Gate，不能复用已终结 Gate；retry/recovery/review-stage 使用各自 lineage kind，不能只凭 parent 猜语义。

需要双人或多阶段复核时，每个阶段使用独立 Gate/decision 并通过 `parent_gate_id + review_stage` 串联；前序批准只表示阶段通过，最终阶段完成前不得生成可消费 approval grant。reviewer policy 必须支持阶段间人员隔离，要求 separation-of-duty 时同一 reviewer 不能完成多个互斥阶段。

---

## 3. 功能需求

### R-HITL01：可解释的风险评估与中断策略

**优先级**：P0

风险决策必须采用“硬门禁 + 可配置评分”，而不是单一全局阈值。

```text
if hard_deny(action, context):
    return DENY
if hard_approval(action, context):
    return INTERRUPT

risk_score =
    w_i * irreversibility
  + w_b * blast_radius
  + w_s * data_sensitivity
  + w_u * uncertainty

return INTERRUPT if risk_score >= threshold[scene][environment] else AUTO_CONTINUE
```

结构化输入至少包括：

| 维度 | 建议信号 |
|---|---|
| 不可逆性 | `read_write`、`idempotent`、是否有 `undo_plan`、外部发送/删除/付费/发布 |
| 影响范围 | `affected_resource_count`、`resource_tier`、租户数、是否生产环境 |
| 数据敏感度 | 数据分级、凭证/PII、跨租户资源、受监管内容 |
| 不确定性 | 参数缺失、证据覆盖率、检索冲突、验证器分歧、工具错误、计划版本陈旧 |

规则：

- `ToolManifest.risk_level`、`requires_approval` 是风险下限，动态置信信号不得将其降级。
- `disabled/shadow` 只关闭或旁路动态评分；`requires_approval`、guardrail 和硬拒绝仍然生效，任何模式都不能把静态高风险工具直接放行。
- 生产环境高风险写操作默认必须确认；未知工具/未知风险默认拒绝或升级。
- 低风险只读、沙箱草稿和无副作用检索默认自动继续。
- 阈值按 `scene + environment + tenant policy` 配置并版本化。
- 每次评估输出 `risk_score`、分项分数、命中规则、策略版本和最终动作，供 UI 与审计使用。
- environment、tenant、resource tier、sensitivity 等权威字段必须来自服务端上下文/资源目录并带来源；模型或客户端自报值只能提高风险，不能覆盖权威值。策略配置必须通过 schema 校验并记录内容 hash。加载失败时保持上一有效版本；没有 last-known-good 时，`shadow` 只记录 `policy_invalid/unknown` 并禁止切换到 enforce，不能改变现有执行行为，`enforce` 则 fail closed 为拒绝或人工升级。
- 风险/Gate 入口必须覆盖 BaseAgent、后台任务、Scheduler、DAG node、Agent-as-Tool/Subagent 以及所有可到达敏感工具的 API 路径。确需绕过 Agent Pipeline 的管理端点必须列入显式 allowlist、使用等价服务端授权/审计并有契约测试；不得因调用入口不同绕过同一工具的硬门禁。

**验收标准**：

- [ ] 固定输入与策略版本产生确定性结果。
- [ ] 高风险工具不能因模型自报高置信而自动放行。
- [ ] 缺失影响范围或环境字段时采用保守默认值。
- [ ] 支持 `shadow`、`enforce`、`disabled` 三种运行模式。
- [ ] 单元测试覆盖硬拒绝、硬审批、阈值边界和未知工具。
- [ ] 无 last-known-good 策略时 shadow 不改变执行、enforce 不放行；入口覆盖测试证明不存在敏感工具旁路。

### R-HITL02：运行级持久化 Checkpoint

**优先级**：P0

触发 Gate 时必须在同一个 `DOCFLOW_DB_PATH` SQLite 事务内写入适用的 Run/node 状态、checkpoint、Gate 和 outbox 唤醒事件，不得让请求线程阻塞等待。单 Agent 或无其他 runnable DAG 分支时，顶层返回 `WAITING_HUMAN`；仍有独立分支可运行时，Run 保持 `RUNNING` 并发出 Gate event。事务归属必须集中在 HITL Store/Unit of Work；不能调用多个各自提交的 Store 后假装原子完成。

Checkpoint 至少保存：

- `run_id`、当前 `execution_id`、可选 `task_id`、`checkpoint_id`、单调递增 `checkpoint_version` 和对应 `run_version`。
- 用户/租户/会话/Agent 身份与授权作用域引用。
- 已完成步骤、当前步骤、未执行计划、DAG 节点状态和 plan version。
- 可恢复消息、公开 reasoning summary、Observation、ToolTrace 引用和 scratchpad。
- 触发中断的 action、参数、tool call id、Gate type 和风险快照。
- active skill、模型/Prompt/工具清单/策略版本、token/tool budgets。
- Memory/Knowledge 检索快照引用，不复制不受控的全量知识。
- 幂等键、持久化执行账本引用、checkpoint hash、schema version。

安全与生命周期要求：

- API key、OAuth token、Cookie、数据库凭证和隐藏 CoT 不得进入 checkpoint；只保存 credential reference。
- 消息、参数或 ResumePatch 含敏感数据时，必须先按 schema/字段名递归 scrub，再使用带 `key_id` 的加密 envelope 落盘；密钥不可用或 scrub 校验失败时 fail closed，不创建 Gate。
- checkpoint、Gate payload、结果和审计使用各自明确的保留期；到期清理不能破坏仍处于非终态的 run、执行账本或审计链。
- SQLite 启用 foreign key、WAL、busy timeout，并限制数据库文件访问权限；多实例部署前不得把本地 SQLite 宣称为跨主机协调方案。

**验收标准**：

- [ ] checkpoint JSON round-trip 后可以恢复相同待执行 action 和上下文。
- [ ] 进程重启后 pending Gate 与 checkpoint 仍可读取。
- [ ] checkpoint 损坏、版本不兼容或 hash 不一致时 fail closed。
- [ ] 同一 checkpoint 只能被一个恢复 worker 消费。
- [ ] 保存 checkpoint 失败时不得创建“看似可审批但无法恢复”的孤儿 Gate。
- [ ] 注入事务中途失败时 Run、checkpoint、Gate、outbox 要么全部提交，要么全部回滚。
- [ ] secret scrubber、加密 round-trip、密钥缺失和保留期清理均有自动化测试。

### R-HITL03：恢复原 Agent Loop，而不是工具重放

**优先级**：P0

人工决策到达后，系统必须加载 checkpoint，把决策作为结构化事件注入原运行，并从确定的恢复边界继续执行。

恢复语义：

| 决策 | 恢复行为 |
|---|---|
| `approve` | 单阶段或最终复核阶段才为同一 tool call 签发一次性 grant、执行待批准 action，并把结果作为 Observation 继续 Agent Loop；中间复核阶段只创建下一 Gate，不执行 action |
| `reject` | 不执行 action；把拒绝原因作为 Observation 注入，允许 Agent 给出替代方案或结束 |
| `modify` | 校验并采用人工修改后的参数或 ResumePatch；旧参数永久保留在审计记录但不得执行，重新评估后仍需审批时创建后继 Gate |
| `replan` | 废弃当前 plan version，保留已完成且仍有效的步骤，调用 Supervisor/Planner 生成新版本 |
| `cancel` | 运行进入 `CANCELLED`，不再调 LLM/工具 |

边界规则：

- Gate 在 action 之前触发时，恢复的是当前 action；不是机械跳到 N+1。
- Gate 在一个原子步骤完成之后触发时，才从 N+1 继续。
- 同一 assistant tool-call batch 含多个待批 action 时，每个 `tool_call_id` 创建独立 Gate，并共享可关联的 checkpoint；只解决部分 Gate 时只能执行已解决 call，未解决 call 保持 interruption，不能因同批其他批准而放行。每个 Gate 的 `expected_checkpoint_version` 校验其创建时的 Gate snapshot，不与 Run 的 latest checkpoint 机械相等；部分恢复产生带 parent lineage 的新 checkpoint，剩余 Gate 在执行前按 call/payload/resource hash rebase 校验，无法安全 rebase 时返回 stale 并创建后继 Gate。
- 恢复前再次运行授权、凭证、参数约束、资源版本和幂等检查，不能直接相信旧快照。
- 如果资源或计划已变化，返回 stale decision 并要求重新确认，不执行旧动作。
- approval grant 只绑定 `gate_id + checkpoint_version + tool_call_id + canonical_payload_hash` 且只能消费一次；禁止把可复用的 `approval_granted=True` 放进通用 context。`modify` 对校验后的精确 edited payload 构成批准；若修改扩大风险/作用域、需要下一复核阶段或 hash 不匹配，创建后继 Gate，且所有必需阶段完成前不签发 grant，避免静态 `requires_approval` 导致无限重复审批或单人绕过双审。
- 恢复必须重建原 top-level Orchestrator/Agent 入口并保留 `run_id`；不能只重建当前子 Agent 后跳过上层 Critic、Supervisor、DAG 或最终合成。
- Agent-as-Tool、handoff 或 Subagent 内部产生 interruption 时，必须保留父执行栈并把 interruption 冒泡到原 top-level run；中间适配器不得把它压成 `AgentToolResult/ToolResult` 失败。恢复仍从原 top-level entrypoint 进入，嵌套调用只用原 `run_id` 下的新/既有 `execution_id`。
- 工具执行账本必须独立持久化；checkpoint 中只保存引用。所有 approval-gated tool call 与非幂等写动作执行前登记 `prepared`，执行后登记 `committed`；一次性 grant 原子绑定到账本。崩溃造成的副作用未知结果进入 recovery Gate，不能默认重试；明确幂等的只读调用可按同一 ledger/idempotency key 安全重试。
- 恢复完成或失败后必须持久化最终输出/结果引用或结构化错误，并发出 run event；客户端不依赖原连接即可通过 `GET /agent-runs/{run_id}` 取得结果。
- 手工暂停采用协作式安全点：`RUNNING → PAUSING` 后在 LLM/tool 边界保存 checkpoint 再进入 `PAUSED`；已发出的外部副作用不能伪装为可取消。

**验收标准**：

- [ ] 批准后 Agent 能看到工具结果并继续生成最终回答。
- [ ] 拒绝后 Agent 能基于原因重规划，且原工具未执行。
- [ ] 修改参数后只执行修改版一次。
- [ ] replan 产生新 plan version 并复用仍有效结果；cancel 后不再调用 LLM/工具且所有 pending Gate/grant 原子收敛。
- [ ] 服务重启后仍可恢复同一 `run_id`。
- [ ] 并发两次批准最多产生一次外部副作用。
- [ ] 同一步两个 pending tool call 可独立 approve/reject；解决其中一个不会执行另一个，最终 Observation 与原 tool call id 一一对应。
- [ ] 嵌套 Agent/Agent-as-Tool 内触发审批时，顶层收到同一 `run_id` 的 interruption；批准后恢复父调用栈并完成原顶层输出，而不是只返回子 Agent 结果。
- [ ] 原 HTTP/SSE 连接断开后，恢复产生的最终结果仍能按 `run_id` 查询或重新订阅。
- [ ] 运行中 pause 在安全边界持久化并停止后续步骤，resume 不重放已提交副作用；`WAITING_HUMAN` 不能通过普通 resume 绕过。

### R-HITL04：统一 HumanDecisionService 与兼容适配

**优先级**：P0

新增统一决策服务，负责 Gate 创建、查询、授权校验、决策、超时、撤销、恢复调度和审计。`PermissionGate` 与 `ApprovalLifecycleManager` 在迁移期保留为适配器，不再各自承担独立真相源。

决策记录至少包括：

```text
gate_id, run_id, task_id, step_id, dag_node_id,
gate_type, action_type, action_name, original_payload,
risk_snapshot, subject_type, subject_id, subject_version, subject_hash,
checkpoint_id, checkpoint_version,
status, decision_id, decision, decision_hash, revocation_id, edited_payload,
resolution_code, reason_code, reason_text, parent_gate_id, lineage_kind,
review_stage, reviewer_policy,
requested_by, reviewer_id, tenant_id,
created_at, expires_at, decided_at,
policy_version, state_before_hash, state_after_hash, schema_version
```

统一接口：

- `GET /human-gates?status=pending&run_id=&task_id=&cursor=&limit=`
- `GET /human-gates/{gate_id}`
- `POST /human-gates/{gate_id}/decide`
- `POST /human-gates/{gate_id}/revoke`（仅 system/admin policy）
- `GET /agent-runs/{run_id}`
- `GET /agent-runs/{run_id}/events`
- `POST /agent-runs/{run_id}/pause`
- `POST /agent-runs/{run_id}/resume`
- `POST /agent-runs/{run_id}/cancel`

`decide` 只持久化决策并返回 `202 Accepted`，不在 API 请求内执行工具；多阶段复核尚未完成时返回 `resume_status=awaiting_next_review`。`revoke` 只允许 system/admin policy 使用，必须携带 `revocation_id + expected_checkpoint_version + reason_code/text`，且只允许 `PENDING → REVOKED`；对已终结 Gate 返回 409，不能改写历史决定。已批准但未消费的 grant 由 system policy/run cancel 追加独立撤销审计并更新 grant 状态，原 Gate 仍保持 APPROVED。`pause/resume/cancel` 请求必须携带 `control_request_id + expected_run_version`，并按规范化 request hash 幂等；相同 id/内容返回原结果，相同 id 不同内容或版本冲突返回 `409`。这些接口都只持久化状态/事件，不在请求线程内执行工具或强杀 worker。

`GET /agent-runs/{run_id}` 至少返回 `run_version/status/pending_gates/result|result_ref/error`。事件流必须区分始终会产生的 `gate_created`、仅在顶层 Run 真正进入 `WAITING_HUMAN` 时产生的 `run_interrupted`、DAG 分支等待时的 `node_waiting_human`，以及 `gate_decided`、`run_resuming`、`run_completed` 和 `run_failed`；不得在兄弟分支仍运行时用 `run_interrupted` 误报整个 Run 已暂停。事件以单调 sequence/event id 支持 `Last-Event-ID` 重连补发，对外 payload 必须与内部 worker payload 分离并脱敏。

`decision` 的通用动作全集为 approve/reject/modify/replan/cancel，但不是每种 Gate 都必须接受全部动作。每个 Gate type 必须声明允许的 `decision × resolution_code` 矩阵，细分语义放在受 schema 约束的 `resolution_code` 中。例如 `RECOVERY_CONFIRMATION` 只接受 `approve × confirm_not_executed_and_retry`、`approve × confirm_executed_and_skip` 或 `cancel × cancel_and_investigate`，不能把任意字符串当作恢复指令。

现有 `/permissions/*`、`/approvals/*` 在兼容期调用统一服务，不再直接重放工具。由于旧 approve 响应同步包含 `result/replay`，迁移不能声称完全无语义变化：必须先迁移前端，再以 feature flag 切换旧端点为 `202 + run_id/gate_id/resume_status`，保留版本化 payload adapter、deprecation/sunset 信息和明确迁移窗口。切流前已存在但没有 run/checkpoint 的旧 pending approval 只能按旧语义排空或由管理员取消，不能伪造为可恢复 Gate。

**验收标准**：

- [ ] 文件工具和 MCP 工具进入同一 Gate 查询接口。
- [ ] Gate list 使用稳定排序和有上限的 cursor pagination，不能一次返回全租户历史。
- [ ] 只有同租户授权 reviewer 或管理员可决策。
- [ ] 决策请求必须携带 `expected_checkpoint_version`。
- [ ] Gate 有外部治理对象时还必须携带并校验 `expected_subject_version/hash`；Candidate/Artifact/ledger 已变化时旧决策返回 stale，不能只看 Run checkpoint。
- [ ] 超时策略按 Gate 类型配置；生产高风险 Gate 到期进入 `EXPIRED`，对应 Run 按策略失败或重规划，不得自动批准。
- [ ] 相同 `decision_id/hash` 重试幂等返回；不同决策、stale version 和越权分别返回明确的 409/403/404，不泄露跨租户存在性。
- [ ] 兼容接口有明确版本化迁移、前端切换顺序和 sunset 门槛，不再承诺无法维持的同步工具结果。
- [ ] SSE 断线重连按 event sequence 不漏发、不乱序，重复 event 不会造成重复 UI 消息或重复 resume。
- [ ] Last-Event-ID 已超出 event 保留窗口时返回明确 reset/snapshot 语义，不能静默从中间继续。
- [ ] pause/resume/cancel 使用独立 control id + `expected_run_version` 做 CAS/幂等；并发 cancel/decide/expire 后 Run、pending Gate 和 grant 在一个事务内收敛，不留下终态 Run 的可决策 Gate。
- [ ] 多阶段复核在最后阶段前不执行 action，且 separation-of-duty policy 能拒绝同一 reviewer 重复完成互斥阶段。
- [ ] revoke 仅 system/admin policy 可调用，使用 revocation id/version 幂等，并与 Run/pending Gate/grant 原子收敛。

### R-HITL05：DAG 异步 Approval Gate

**优先级**：P1

Supervisor 计划可声明 Gate 节点，或由 RiskPolicy 在执行前动态插入 Gate。Gate 等待期间，其他不依赖该 Gate 的子图继续执行。

要求：

- `DAGExecutor` 必须实际调用 checkpoint/gate callback。
- 每个 DAG node 独立保存 `PENDING/RUNNING/WAITING_HUMAN/SUCCEEDED/FAILED/CANCELLED`。
- Gate 后代暂停，兄弟分支继续；最终合成节点等待全部必需依赖。
- `modify/replan` 必须产生新 `plan_version`，旧节点结果标记为 reused、invalidated 或 superseded。
- 取消或拒绝按节点的 `on_failure` 策略传播，不能默认终止整个 DAG。
- 同一 run 可同时存在多个 pending Gate；`human_gates(run_id, dag_node_id)` 是关联真相，单一 `waiting_gate_id` 不得覆盖并行 Gate。

**验收标准**：

- [ ] 两个并行分支中一个等待 Gate 时，另一个可完成。
- [ ] Gate 批准后只恢复受阻子图。
- [ ] 计划修改不会重复执行已成功且仍有效的节点。
- [ ] DAG 进度能展示等待节点和仍在运行的节点。
- [ ] 两个并行 Gate 可按各自 `gate_id/decision_id` 独立决策，错误的 resume payload 不会配到另一节点。

### R-HITL06：可决策的审批界面与通知

**优先级**：P1

审批界面不能只显示“是否批准”。至少展示：

- 任务目标、当前计划摘要、已完成步骤和中断位置。
- action/tool 名称、参数 diff、目标环境、影响资源数和数据敏感度。
- 风险分项、命中规则、为什么需要人工、拒绝/修改后影响。
- 按 Gate type 的 decision matrix 展示 approve/reject/modify/replan/cancel 中允许的操作；reject/modify/replan 必须提交结构化 `reason_code` 和非空原因，approve/cancel 可按 policy 要求原因，UI 不得展示服务端不接受的治理动作。
- 到期时间、reviewer scope、当前/总复核阶段、separation-of-duty 提示、checkpoint version 和状态变化。
- Gate type-specific 信息：Recovery Gate 展示账本/外部 receipt/未知区间；Knowledge Gate 展示 Candidate/Artifact revision、证据与冲突、validation report、scope 变化、收益/回归风险和 rollback target。

通知与决策通过 API/event 唤醒，不允许 Agent 进程轮询等待用户输入。

**验收标准**：

- [ ] 用户无需查看日志即可理解将要执行的动作和影响范围。
- [ ] 修改参数经过 schema、policy 和 permission 再校验。
- [ ] UI 能区分“工具已执行”“运行已恢复”“运行最终完成”。
- [ ] 过期、重复或 stale 决策得到明确反馈。

### R-HITL07：短期 In-context Patch

**优先级**：P1

人工反馈必须立即影响当前运行，但只在当前 `run_id` 内生效：

- 参数覆盖：替换待执行参数。
- 约束追加：如“本次任务不得修改 X 表”。
- 步骤回退：从指定已完成边界重新规划。
- 结果纠正：把 reviewer 的更正作为高优先级 Observation。

短期 patch 必须写入 checkpoint 和审计，不能静默修改原始计划。

ResumePatch 必须是有 schema、字段 allowlist 和大小上限的数据结构；reviewer 自由文本作为有来源的 Observation/constraint data 注入，不能直接拼成 system prompt 或绕过 guardrail、permission、risk policy。

**验收标准**：

- [ ] 恢复后的第一步明确读取 human decision patch。
- [ ] patch 不污染其他会话或任务。
- [ ] 原值、修改值、修改者和原因均可追溯。

### R-HITL08：长期反馈、Memory 与 Knowledge 晋升

**优先级**：P1

人工决策完成后写入不可变 `human_feedback_event`，再以 `source_event_id` 幂等映射为 `AGENT_SELF_EVOLUTION_REQUIREMENT.md` 定义的 `ExperienceEvent`。当前 `knowledge_evolution/store.py` 已承载 Experience/Candidate/Validation/STAGED Wiki 权威状态，后续 Promotion Service 必须扩展该领域 Store；HITL 不得再建一套可独立晋升的 Candidate/Artifact Store。当前运行只读取 R-HITL07 的 ResumePatch；未形成 `ACTIVE` Artifact 的反馈默认不得被 `AgentMemoryStore.search*()` 在线召回。

HITL 反馈语义到共享 Candidate schema 的映射：

| HITL 反馈语义 | EvolutionCandidate 映射 |
|---|---|
| 禁止/限制、用户偏好 | `constraint`，偏好以 subtype/confidence_kind 表达，不新增平行 candidate type |
| 更优计划或参数模式 | `procedure` |
| 错误事实与更正 | 有证据时为 `fact/claim`，证据不足时保持 correction event 或 `QUARANTINED` |
| 失败原因与避免条件 | `failure_lesson` |
| 某类操作频繁被拒绝/修改 | `risk_signal`；聚合后最多形成 `policy_proposal`，不直接改生产策略 |

可信与晋升规则：

| 事件 | 默认长期可信等级 |
|---|---|
| 只批准执行动作 | 不生成事实型 `human_verified`；最多记录 action preference/risk event |
| 拒绝并给出约束 | 当前用户/项目作用域的候选 constraint，需去重和冲突检查 |
| 修改参数且执行成功 | procedural memory candidate；成功结果可提升 source priority |
| reviewer 明确确认某个事实并提供证据 | 对绑定 Candidate revision/hash 的知识验证可标记 `human_verified`，仍需验证/发布后才可 Active |
| 多次相似反馈 | 聚合为规则变更建议，不自动修改生产策略 |

Memory → Wiki/Graph 必须经过共享 Validation/Promotion Service，并由 Knowledge Promotion Gate 检查 Candidate revision/hash、证据、冲突、作用域、敏感度、有效期、收益/回归报告和 reviewer 权限。`memory/knowledge_promotion.py` 只能是该 Service 的适配入口，不能持有另一套 release 状态。

激活边界：MVP 继承自进化文档的 `auto_promotion_enabled=false`，包括低风险 conversation/user 候选；只有共享 Candidate 完成验证、生成 `STAGED` Artifact Revision 并按发布门槛进入 `ACTIVE` 后，才投影到 AgentMemoryStore/Wiki/Graph。project scope 与任何扩大可见范围的晋升必须经授权 reviewer；可信 `project_id`、成员关系和 evidence 再分发授权未落地时只能停在 user/document candidate-only。当前 `global_template` 不是自进化知识发布目标，在 R-SE13 的 Schema/授权门禁落地前禁止晋升。

Knowledge Promotion Gate 自身的 approve/reject 只更新既有 candidate/promotion 状态，不再自动生成新的事实/偏好 candidate；只有 reviewer 明确提交独立 correction 时才创建新 candidate，避免反馈管线递归自增殖。

**验收标准**：

- [ ] `action_approved` 与 `knowledge_verified` 使用不同字段和流程。
- [ ] 单次批准不会写成全局事实。
- [ ] `human_feedback_event` 与 ExperienceEvent 通过唯一 source/idempotency key 一一映射，重试不重复生成 Candidate。
- [ ] Candidate/Artifact 只读写共享 evolution store，HITL 没有可独立 Active 的第二套状态机。
- [ ] 候选记忆带 `run_id/execution_id/gate_id/decision_id/evidence` provenance，并绑定 Candidate revision/hash。
- [ ] project 或任何扩大可见范围的晋升需要显式 reviewer 权限；`global_template` 晋升默认拒绝。
- [ ] 支持撤销/废弃错误记忆并避免继续召回。
- [ ] 非 `ACTIVE` Artifact（含 Candidate、STAGED、REJECTED、QUARANTINED、DEPRECATED、ROLLED_BACK）在存储层即被默认召回排除，不依赖取回后的临时过滤。

### R-HITL09：指标、Shadow Mode 与稳定性

**优先级**：P0

核心指标分为四类：

| 类别 | 指标 |
|---|---|
| 触发 | Gate 触发率、按工具/场景/风险分层触发率、无效打断率、漏拦截率 |
| 等待 | Gate 等待 P50/P95/P99、通知送达率、超时率、reviewer 响应率 |
| 恢复 | checkpoint save/load 成功率、resume 成功率、stale 决策率、重复恢复率、重复副作用数、outbox backlog/重试/dead-letter、lease 回收次数 |
| 任务 | 含 Gate/不含 Gate 的端到端延迟、非等待执行延迟、DAG 并行分支利用率、任务完成率、人工修改后成功率 |
| 学习 | feedback→candidate 转化率、候选采纳率、重复纠错下降率、错误记忆撤销率 |

上线门槛：

- 未授权恢复、跨租户 Gate 泄露、重复外部副作用：测试和受控发布中均为 0。
- checkpoint round-trip 与恢复集成测试通过率 100%。
- 非 Gate 路径 P95 开销相对基线不超过 5%。
- 先以 Shadow Mode 记录“本应触发”的 Gate，不真正暂停；完成样本复核后才对选定工具 enforce。

**验收标准**：

- [ ] 指标定义包含单位、分母、labels 和低基数约束，dashboard/告警不依赖高基数 `run_id` label。
- [ ] Shadow case set 有版本、分层和人工标签，不确定样本单列；阈值复核可重复。
- [ ] outbox backlog/dead-letter、lease fencing、断线回取和重复副作用均有故障注入指标。
- [ ] 发布门槛由自动化报告读取，不能只凭人工口头判断开启 enforce。

### R-HITL10：审计、安全和隐私

**优先级**：P0

- Gate、风险评估、决策、状态迁移、恢复、工具执行和长期学习必须以 `run_id + execution_id + gate_id + trace_id` 串联；没有 Gate 的普通步骤仍至少关联 run/execution/trace。
- 原始参数与修改参数支持敏感字段脱敏；审计记录禁止被普通 API 更新/删除。
- 恢复时重新校验 tenant/user/resource scope，不能只依赖 checkpoint 中的旧授权。
- 过期凭证触发重新授权 Gate，不把凭证内容写入 checkpoint。
- 日志不记录隐藏 CoT、密钥或完整敏感文档。
- reviewer 查询和决策必须采用“同租户且具备 Gate scope”的资源级授权；对无权主体统一返回不泄露资源存在性的结果。
- checkpoint/payload/result 的加密密钥轮换、备份恢复、保留期与删除策略必须可演练；审计记录的保留和合法删除要求与可恢复运行数据分开治理。

**验收标准**：

- [ ] 跨 tenant/user/resource/reviewer scope 的 list/detail/decide/events/result 全矩阵测试通过，未授权请求不泄露 Gate/run 是否存在。
- [ ] secret/PII 测试夹具不会出现在 state JSON、public event、普通日志和未授权 API 响应中。
- [ ] 错误 key/AAD/hash/schema 均 fail closed；key rotation、旧 key 读取和备份恢复演练通过。
- [ ] 普通 API 不能更新/删除审计记录；合法 retention/privacy 删除有独立授权、审计和非终态保护。

---

## 4. 端到端验收场景

1. **同步聊天写文档**：Agent 请求 `write_document` → 返回 `WAITING_HUMAN` → 用户批准 → 工具执行一次 → 原 Agent 读取 Observation 并生成最终回答。
2. **拒绝后替代方案**：用户拒绝发送/写入并说明原因 → 原 action 不执行 → Agent 根据原因生成只读或草稿方案。
3. **修改参数**：用户修改路径/资源范围 → 新参数重新过 policy → 只执行修改版，旧参数可审计。
4. **进程重启**：创建 Gate 后重启服务 → pending Gate 仍存在 → 决策后恢复相同 run。
5. **并发批准**：两次并发 approve → 一个成功，一个幂等返回/409 → 外部副作用只有一次。
6. **DAG 分支**：A 分支等待发布审批，B 分支继续检索；批准后只恢复 A，最终合成等待 A+B。
7. **过期/stale**：资源版本在等待期间变化 → 旧批准不执行，生成新 Gate 或要求重新确认。
8. **跨租户隔离**：租户 B 无法查询或决策租户 A 的 Gate/checkpoint。
9. **反馈学习**：人工修改计划且任务成功 → 有可信 `project_id`、成员关系与 evidence 再分发权时生成 project-scoped procedural candidate，否则降为 user/document candidate-only；没有 reviewer 晋升时不进入 active project Memory 或共享 Wiki/Graph。
10. **知识确认**：reviewer 明确确认事实并绑定 Candidate revision/hash 与证据 → 形成 `human_verified` 验证输入 → 共享 Promotion Service 生成 STAGED Artifact → 经过发布/Canary 门槛变成 ACTIVE 后才进入共享知识召回。
11. **连接断开与结果回取**：客户端收到 `WAITING_HUMAN` 后断开 → 决策和恢复异步完成 → 新连接按同一 `run_id` 取得唯一最终结果和完整状态时间线。
12. **协作式暂停**：运行中请求 pause → 当前安全边界保存 checkpoint 后进入 `PAUSED` → resume 从该边界继续，已 committed 的写操作不重放；等待 Gate 的 run 不能通过普通 resume 越过审批。
13. **崩溃未知结果**：写工具发出后、账本 commit 前崩溃 → 重启后进入 `RECOVERY_CONFIRMATION` Gate → 未经人工/外部幂等证据确认不自动重试。
14. **嵌套 Agent 中断**：顶层 Agent 通过 Agent-as-Tool 调用子 Agent，子 Agent 的写工具触发 Gate → interruption 冒泡到同一顶层 `run_id` → 批准后恢复父调用栈并生成唯一顶层最终结果。
15. **取消/超时竞态**：reviewer 决策、用户 cancel 与 TTL worker 并发 → 只有一个 CAS 路径生效 → Run 进入唯一终态或恢复态，所有未决 Gate/grant 同事务收敛，外部副作用不重复。

---

## 5. 与现有需求的关系

| 文档 | 关系 |
|---|---|
| `AGENT_LOOP_UPGRADE_REQUIREMENT.md` | 负责 Loop 内部控制结构；本文增加可持久化 interruption/resume，是运行状态层升级 |
| `SENSITIVE_TOOL_CONTROL_REQUIREMENT.md` | 负责工具执行前安全、权限和审批策略；本文统一审批真相源并恢复原 Agent 运行 |
| `LONG_RUNNING_TASK_REQUIREMENT.md` | 已提供 task/step 持久化和基础崩溃恢复底座；本文补齐人工等待事件、同步 run、完整 checkpoint 和真正的协作式 pause。其“写工具需确认”目前只落到 failed step 且仍会继续 handler，不能视为 HITL 已完成 |
| `DECISION_AUDIT_REQUIREMENT.md` | 提供决策审计底座；本文要求把 Gate 和恢复状态变化串入统一 trace |
| `MEMORY_SCOPE_POLICY_REQUIREMENT.md` | 约束人工反馈的 visibility scope 和授权范围 |
| `MEMORY_DURABILITY_AND_QUALITY_REQUIREMENT.md` | 负责记忆归档可靠性；本文新增 feedback candidate 来源 |
| `KNOWLEDGE_CONFLICT_RESOLUTION_REQUIREMENT.md` | 人工反馈晋升 Wiki/Graph 前必须执行冲突检查 |
| `AGENT_SELF_EVOLUTION_REQUIREMENT.md` | 定义 ExperienceEvent、EvolutionCandidate、Artifact Revision、Validation/Promotion 和 Wiki/Graph 的唯一权威生命周期；本文只提供 durable Gate、决策和 feedback event 接入 |

本文对 `SENSITIVE_TOOL_CONTROL_REQUIREMENT.md` 中“长期保持两套审批存储与两套接口不变”的范围声明构成后续架构升级：兼容 API 可以保留，但底层真相源必须统一。

---

## 6. 参考实现原则

- [OpenAI Agents SDK — Human-in-the-loop](https://openai.github.io/openai-agents-python/human_in_the_loop/)：审批以 interruption 暴露，运行状态可序列化，决策后恢复原 top-level run。
- [OpenAI Agents SDK — RunState](https://openai.github.io/openai-agents-python/ref/run_state/)：将可序列化 RunState 作为 durable pause/resume 边界。
- [LangGraph — Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)：中断时持久化图状态，通过同一 checkpoint/thread 恢复；节点恢复可能从节点开头重新执行，因此中断前副作用必须幂等。
- [AutoGen — Human-in-the-loop](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/tutorial/human-in-the-loop.html)：区分运行中阻塞交互与持久化状态后在下一次运行中恢复；DocFlow 采用后者处理长等待。
