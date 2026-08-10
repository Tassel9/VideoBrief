# DocFlow Human-in-the-loop（HITL）— 实施计划

日期：2026-07-14
实施状态：Core Phase 0-3 工程链路已落地；production 默认关闭，隔离开发栈以 `enforce` 启用；Phase 4 部分完成；Phase 5 已具备独立 candidate-only Store/Validation/STAGED Wiki，但 HITL feedback 接线与 Promotion Gate 未完成；Phase 6 生产发布门禁待执行

> 2026-07-28 存储更新：HITL Store 已运行于 MySQL 8.4；旧 SQLite migration/WAL/路径步骤仅保留为历史。当前运维按 MySQL 备份与事务边界执行。

> 文档定位：将 `../requirements/HUMAN_IN_THE_LOOP_REQUIREMENT.md` 转化为可分阶段提交、测试和回滚的工程计划。
> 核心原则：复用现有 ReAct、`agent_tasks`、`agent_task_steps`、PreExecutionPipeline、审计和 AgentMemoryStore；不再叠加第三套审批实现。

---

## 0. 实施状态与本轮边界

| Phase | 状态 | 本轮交付 | 未关闭项/开关策略 |
|---|---|---|---|
| Phase 0 | **工程完成** | typed 状态/版本、RiskEngine、低基数 Prometheus 指标、`hitl-risk-v1` 可重复标注集与报告 | 真实流量 Shadow、无效打断/漏拦截人工复核未做；`HITL_RISK_MODE=disabled` |
| Phase 1 | **Core 完成** | namespaced checksum migration、Run/Checkpoint/Gate/Grant/Control/Event/Ledger/Feedback、原子 interruption、加密 codec、artifact、授权与多阶段职责分离 | 生产 key rotation/备份/retention 演练未做；checkpoint 默认关闭 |
| Phase 2 | **Core 完成** | ReAct typed interruption、原 Agent 重启恢复、一次性副作用、multi-gate、nested propagation、pause/cancel、Recovery Gate、heartbeat | DAG 父执行栈的节点级独立恢复归 Phase 4 |
| Phase 3 | **工程完成，未切流** | 统一 API/SSE/signed cursor、legacy 202 adapter、Gate Card、TaskPanel、刷新后最终结果回取、webhook outbox | 旧 pending/调用量排空和真实 UI 演练后才开 adapter/UI flags |
| Phase 4 | **部分完成** | DAG run identity、waiting_human 传播、兄弟分支继续、checkpoint callback | node Store/CAS、受阻子图恢复、增量 replan 未完成；`HITL_DAG_GATE_ENABLED=0` |
| Phase 5 | **H5-1 + candidate-only 依赖已完成** | modify/replan current-run patch、immutable feedback、共享 Experience/Candidate、Wiki Checker、STAGED Wiki 与 paired eval | feedback→Experience consumer、Knowledge Promotion Gate、ACTIVE 投影未完成；H5-2~H5-5 不得整体标完成 |
| Phase 6 | **本地自动化与 Docker 同步完成，发布门禁未完成** | 最终 HEAD 后端全量 `1581 passed, 2 skipped`；前端 `43 passed` + build；风险基线 6/6；持久卷旧 schema 迁移与全服务健康探针通过 | 真实 Provider、Shadow→Canary、性能/备份/密钥轮换演练待完成 |

状态口径：上表的“工程完成”不等于生产放量。production HITL feature flag 继续安全默认关闭；`docker-compose.dev.yml` 只启用 HITL Core（Risk enforce、checkpoint、统一 API 和前端决策面板），DAG Gate、反馈学习、知识晋升和自动晋升仍关闭。不得用开发启用或 Core 测试替代 DAG/Knowledge 发布证据。

---

## 1. 实施总览

```text
Phase 0  事实基线与 Shadow Risk（P0）
  ├─ 统一状态/事件契约
  ├─ 风险信号模型与 Shadow 记录
  └─ 基线指标与回归夹具

Phase 1  Durable Run + Checkpoint + Gate Store（P0）
  ├─ agent_runs / agent_checkpoints / human_gates / agent_run_events
  ├─ approval_grants / agent_run_control_requests / tool_execution_ledger
  ├─ CAS 状态机、lease、TTL、hash、版本兼容
  └─ 统一 HumanDecisionService

Phase 2  ReAct Interrupt / Resume（P0）
  ├─ approval_pending → typed interruption
  ├─ 持久化后退出请求线程
  ├─ approve/reject/modify 后恢复同一 run
  └─ 幂等和 stale-state 再校验

Phase 3  统一 API（P0）+ 兼容迁移/前端决策面板（P1）
  ├─ /human-gates 与 /agent-runs
  ├─ /permissions、/approvals 适配统一服务
  ├─ TaskPanel / Chat Gate Card
  └─ 通知、超时和状态展示

Phase 4  DAG Async Gate + Replan（P1）
  ├─ GateNode / NodeState
  ├─ checkpoint_callback 真正接线
  ├─ 不相关分支继续执行
  └─ plan version 与增量重规划

Phase 5  Feedback → Memory → Knowledge（P1）
  ├─ in-context patch
  ├─ immutable feedback event
  ├─ shared Evolution Experience/Candidate
  └─ governed knowledge promotion gate

Phase 6  评测、Shadow → Canary → Enforce（P0）
  ├─ HITL 指标与 dashboard
  ├─ 故障注入/重启/并发验证
  ├─ 按工具灰度 enforce
  └─ 文档、迁移与回滚演练
```

依赖关系：

```mermaid
flowchart LR
    P0[Phase 0 契约与 Shadow] --> P1[Phase 1 持久化状态]
    P1 --> P2[Phase 2 ReAct 恢复]
    P2 --> P3[Phase 3 API 与前端]
    P2 --> P4[Phase 4 DAG Gate]
    P2 --> P5A[H5-1 当前 Run ResumePatch]
    P5A --> P5B[H5-2~H5-5 受治理反馈学习]
    SE[Agent Self Evolution shared Event/Candidate/Validation/Promotion] --> P5B
    P3 --> P6C[Phase 6 Core HITL 发布门槛]
    P3 --> P6D[Phase 6 DAG 发布门槛]
    P4 --> P6D
    P3 --> P6K[Phase 6 Knowledge Gate 发布门槛]
    P5B --> P6K
```

Phase 6 按能力通道分别验收，不是要求 Core HITL 等待所有 P1 扩展：Core 工具中断/恢复通过 P0-P3 与 Core 门槛后可先灰度；DAG Gate、ResumePatch、Feedback/Knowledge 分别保持 feature flag 关闭，直到各自依赖与专属门槛通过。H5-1 只依赖 Phase 2；H5-2/H5-3 依赖共享 Experience/Candidate，H5-4/H5-5 还依赖 Validation/Promotion 与相应自进化发布门禁。R-SE00 是 governed 在线知识注入的前置门禁，不阻塞仅作用于当前 run 的 ResumePatch，也不阻塞 feedback event 的安全采集。

---

## 2. 实施前固定的代码事实（历史基线）

> 以下 20 条是开工前快照，已完成项不再代表当前缺口；实际状态以第 0 节为准。

1. `agents/base.py::_handle_react()` 是当前真实 Agent Loop；不能只改 API 或 hook。
2. `mcp/tool_manager.py` 在 PreExecutionPipeline 返回 pending 时构造失败 `ToolResult`；这是需要替换的关键边界。
3. `agents/permission.py` 和 `agents/approval_lifecycle.py` 各有内存真相源。
4. `api/main.py` 的两套 approve endpoint 都会直接重放单个工具，不会恢复原 Agent。
5. `agents/approval.py::PausableState` 未接入，不能把“类已存在”视为已实现。
6. `agents/task_system.py` 已有 SQLite task/step、`PAUSED`、resume context 和幂等信息，应复用。
7. `agents/background_runner.py` 只在 `last_succeeded_step_index > 0` 时检查 pending 残留，且对非幂等写只标记 failed 后继续 handler；需覆盖首步残留并改成创建 `RECOVERY_CONFIRMATION` Gate 后立即停止执行。
8. `DAGExecutor.execute()` 的 `checkpoint_callback` 未被调用，Orchestrator 也未传入。
9. `AgentMemoryStore` 已支持 `verified_level=human_verified`、`visibility_scope` 以及 trace/evidence/sources 基础来源信息；不能另造活跃记忆库，长期候选 staging 必须走共享 evolution store，晋升投影时再补 Artifact provenance。
10. 前端聊天只处理 `/permissions/*` 的二元批准/拒绝；`TaskPanel` 只有 cancel/retry，没有 pause/resume/等待人工状态。
11. `Request` 只有短 `request_id`，顶层 Orchestrator、子 Agent 和后台 task 尚无统一 durable `run_id`；run 必须在 API/Orchestrator 入口创建一次，子执行另用 `execution_id`。
12. `TaskManager.pause_task()` 只把 SQLite 状态改为 `paused`；`BackgroundRunner` 和 `_handle_react()` 没有协作式检查，不能把它描述成“运行已经停下”。
13. `AgentMemoryStore.add_record()` 目前只直接接收 `trace_id`、evidence/tool trace、scope 和可信字段，不接收 `run_id/gate_id/decision_id`，也不认识 Artifact release status；shared Promotion adapter 必须补齐并保证只有 ACTIVE 投影可召回。
14. 现有任务、媒体和会话存储共用 `DOCFLOW_DB_PATH=./data/docflow/docflow.sqlite3`；HITL 表必须复用该路径并由同一 Unit of Work 控制跨表事务，不能另建默认数据库文件。
15. `core/encryption.py` 已有 AES-256-GCM，但只读取单个 `DOCFLOW_DATA_ENCRYPTION_KEY`、没有 `key_id`/AAD/轮换接口，且 `requirements.txt` 未显式固定其 `cryptography` 依赖；HITL 应扩展复用而非另写弱加密。
16. `core/security.py::Principal` 能承载任意 roles，但现有审批只做同 user/tenant 或 admin 判断，没有 reviewer role、Gate type/resource scope 的授权策略；统一服务必须补资源级 policy，不能把“有 user token”当成 reviewer 权限。
17. `core/tool_result_store.py` 已有大结果 ref，但 `TOOL_RESULT_PERSIST_ENABLED` 默认关闭，文件 ref 也不是天然的 durable、加密、tenant-authorized run result store；只能在补齐这些约束后复用，不能直接把它当异步最终结果真相源。
18. `AGENT_SELF_EVOLUTION_REQUIREMENT/PLAN` 已明确当前 `knowledge_evolution/store.py` 是 Experience/Candidate/Validation/STAGED Wiki 的唯一权威状态；HITL feedback 只能映射进去，后续 Artifact/Promotion 继续扩展同一领域 Store；本计划不得再新增独立 candidate store 或 release 状态机。
19. 当前 `MemoryScopePolicy` 有 project scope 名称但没有可信 `project_id`/成员授权硬边界；在自进化 R-SE13 落地前，HITL 不能仅凭 visibility string 批准 project Artifact。
20. `agents/agent_tool.py` 的内联路径会重建缺少父运行身份的 `Request` 并把子 Agent 响应压成 `AgentToolResult`；`agents/subagent.py` 也生成短子 request id。两条路径都没有 typed interruption 冒泡契约，必须显式接入 `run_id/execution_id` 和顶层恢复栈。

---

## 3. 目标模块与数据模型

### 3.1 新增模块

```text
agents/hitl/
  __init__.py
  types.py                 # Run/Gate/Decision/Risk/Checkpoint 数据契约
  risk_engine.py           # 硬门禁 + 风险评分 + Shadow/Enforce
  sqlite_store.py          # migration、Run/Checkpoint/Gate/Grant/Control/Event/Ledger/Feedback
  checkpoint_codec.py      # scrub、schema/hash/AAD 与 AES-GCM keyring envelope
  artifact_store.py        # final output 的 durable 加密 opaque ref
  authorization.py         # tenant + reviewer role + Gate/resource scope policy
  service.py               # 授权、CAS 决策、多阶段 Gate 与恢复调度
  runtime.py               # interrupt/resume 与幂等 run-control 编排
  metrics.py               # HITL 专用指标
```

`api/hitl_routes.py` 承载统一 HTTP/SSE surface；`feedback_pipeline.py` 和共享 Evolution adapter 尚未创建，因为对应权威 Store 未实施，当前只由 `HumanDecisionService` 安全写入 immutable feedback event。

不把所有逻辑都塞进 `approval_lifecycle.py`，以免继续扩大历史审批类职责。

### 3.2 SQLite 表

#### `agent_runs`

| 字段 | 说明 |
|---|---|
| `run_id` PK | 同步/后台统一运行 ID |
| `request_id/parent_run_id` | API 请求关联和可选父运行；子 Agent 不新建顶层 run |
| `task_id` nullable | 后台任务关联 |
| `tenant_id/user_id/conv_id/entrypoint/agent_type` | 隔离身份和 top-level Orchestrator/Agent 重建入口 |
| `status` | queued/running/waiting_human/pausing/paused/resuming/cancelling/succeeded/failed/cancelled |
| `run_version` | 所有 Run 状态 CAS 使用的独立乐观锁版本 |
| `root_execution_id/current_step/current_checkpoint_id` | 顶层协调执行与非 DAG 摘要位置；并行 DAG 的活跃 execution/node 只能从 `agent_run_nodes` 查询，Run 行不得伪造单一 `current_node_id` |
| `plan_version/checkpoint_version` | 计划版本与最近 checkpoint 版本；不得替代 `run_version` |
| `lease_owner/lease_expires_at/lease_epoch` | 单 worker 恢复控制；claim 递增 epoch 作为 fencing token |
| `pause_requested_at/cancel_requested_at` | 协作式暂停/取消意图 |
| `next_event_seq` | 在同一事务内分配 per-run SSE/outbox sequence |
| `result_json/result_ref/result_encryption_key_id/error_code/error` | 断线后最终结果或结构化错误回取；敏感 inline result 加密，大结果只存 durable/auth-scoped ref |
| `created_at/updated_at/finished_at` | 生命周期 |

#### `agent_checkpoints`

| 字段 | 说明 |
|---|---|
| `checkpoint_id` PK、`parent_checkpoint_id`、`run_id`、`version` | checkpoint 定位、派生 lineage 与版本 |
| `execution_id/run_version` | 当前子执行定位和生成 checkpoint 时的 Run 版本 |
| `boundary_type` | before_action/after_step/before_synthesis/dag_node |
| `state_json/encryption_key_id` | 经递归脱敏、必要时加密、带 schema version 的运行状态 envelope |
| `state_hash` | 完整性与 stale 校验 |
| `model_version/prompt_version/toolset_version/policy_version` | 长等待后的兼容判断 |
| `size_bytes/expires_at` | payload 上限和生命周期；非终态 run 的 checkpoint 不得清理 |
| `created_at` | 创建时间 |

`UNIQUE(run_id, version)`；默认保留最近 N 个和所有人工决策边界 checkpoint。

#### `agent_run_nodes`（Phase 4 启用）

DAG node 的独立真相源：`run_id/plan_version/node_id` 联合唯一，另含 `execution_id`、`status/version`、`latest_checkpoint_id/result_ref/error`、`dependency_hash` 和时间戳。一个 node/assistant tool-call batch 可同时产生多个 Gate，关联真相只能查询 `human_gates(run_id, dag_node_id, status)`，不得在 node 或 `agent_runs.waiting_gate_id` 中保存会覆盖并行 Gate 的单值 `gate_id`。兄弟分支继续和增量 replan 都基于 node CAS，不能只在整块 checkpoint JSON 中覆盖节点状态。

#### `agent_run_artifacts`

durable ref 元数据：`artifact_id`、`tenant_id/user_id/run_id`、`artifact_type`、相对 `storage_key`、`content_hash/size_bytes/encryption_key_id`、`status=writing|ready|failed|deleted`、`created_at/expires_at`。blob 存在持久化 data volume 的 run 专属目录，路径不能由客户端提供。写入采用 encrypted temp + fsync + atomic rename，再把 metadata 标记 ready；checkpoint/Gate 事务只引用 ready artifact。DB 提交失败留下的文件由 orphan GC 清理，不能假装文件系统与 SQLite 是单一 ACID 事务。

#### `human_gates`

包含 requirements 中 R-HITL04 的完整字段，包括 `subject_type/subject_id/subject_version/subject_hash`、`decision_id/decision_hash/revocation_id/parent_gate_id/lineage_kind/review_stage/reviewer_policy/schema_version`。`lineage_kind` 区分 `review_stage/revision/retry/recovery`，不能仅凭 parent 猜测语义。subject 对 Tool Gate 是 tool call/payload，对 Recovery Gate 是 ledger record，对 Knowledge Gate 是 Candidate/Artifact revision。多阶段审批每阶段一条 Gate，前序 Gate 的 reviewer 与 policy 被后继 Gate 引用；最终阶段前不生成 grant。`original_payload/edited_payload/risk_snapshot` 使用与 checkpoint 相同的 scrub + encryption envelope，并另生成最小脱敏 public view；重点索引：

- `(tenant_id, status, created_at)`：reviewer 待办列表。
- `(run_id, status)`：恢复定位。
- `(checkpoint_id, checkpoint_version)`：CAS 与 stale 校验。
- `(expires_at, status)`：TTL 扫描。
- `UNIQUE(decision_id)`、`UNIQUE(revocation_id)`（nullable）以及同一 Gate 的规范化 decision/revocation hash：请求重试幂等。

#### `approval_grants`

一次性授权的 durable 真相源：`grant_id`、`tenant_id/run_id/gate_id/checkpoint_version/tool_call_id/canonical_payload_hash`、`status=issued|consumed|revoked|expired`、`consumed_by_ledger_id/lease_epoch`、`issued_at/consumed_at/revoked_at`。只在单阶段或最终复核 Gate 完成后与 Gate 决策/outbox 同事务签发。runtime 先原子完成 `grant issued → consumed` 与 ledger `prepared` 创建/绑定；后续同一 ledger 的安全重试依据账本和 provider idempotency key，不重新消费 grant。重复把同一 grant 绑定到另一 ledger 必须失败。Run cancel/terminal、Gate revoke/expire、payload/checkpoint stale 时同事务撤销未消费 grant；禁止把授权压成通用 context boolean。

#### `agent_run_control_requests`

Run 控制幂等记录：`control_request_id` PK、`tenant_id/run_id`、`command=pause|resume|cancel`、`request_hash/expected_run_version`、`resulting_run_version/resulting_status`、`requested_by/reason_code/reason_text/created_at`。control id、Run CAS、task projection 与 outbox 在同一 Unit of Work 提交；同 id 同 hash 返回原结果，同 id 不同 hash 或 stale version 返回 409。

#### `agent_run_events`

同时承担 SQLite outbox 和可重放 run event log：opaque `event_id` PK、唯一 `event_key`、`run_id/event_seq`、可选 `gate_id/execution_id`、`event_type`、内部 `payload_json`、脱敏 `public_payload_json`、`created_at/available_at`、`claimed_by/claim_expires_at`、`processed_at`、`retry_count/last_error/dead_letter_at`。append 在同一事务更新 `agent_runs.next_event_seq` 并写 `UNIQUE(run_id, event_seq)`，避免并发乱序和跨租户暴露全局事件量。内部 payload 优先只放 ID/ref，含敏感数据时使用 encryption envelope；public payload 经独立 allowlist 生成。`event_key` 防重复，claim lease 可回收，指数退避有上限。每次 Gate 创建都写 `gate_created`；只有 Run 真正转为 waiting 才写 `run_interrupted`，DAG 分支等待另写 `node_waiting_human`。决策、恢复调度、控制命令和 run 终态也在事务内追加；已处理事件在 stream 保留期内不删除，SSE 通过 `Last-Event-ID=event_seq` 补发。将来可替换为 Kafka/SQS 而不改领域接口。

#### `tool_execution_ledger`

所有 approval-gated tool call 与非幂等写工具的 crash-safe 真相源：`ledger_id/idempotency_key`、`tenant_id/run_id/execution_id/step_id/tool_call_id`、`lease_epoch`、`tool_name/tool_version/canonical_params_hash`、`status=prepared|executing|committed|failed|unknown`、`provider_idempotency_key`、`resource_version`、`result_ref/error`、`created_at/updated_at/committed_at`。`UNIQUE(tenant_id, idempotency_key)`；状态提交校验当前 run fencing token。`prepared` 表示尚未越过外部调用边界，可在 CAS 后安全继续；调用前必须先持久化 `executing`。明确幂等的只读调用可沿用同一 ledger/key 安全重试；非幂等/副作用调用在 worker 崩溃或 lease 丢失后把遗留 `executing` 收敛为 `unknown` 并进入 Recovery Gate，只有 provider 幂等查询或人工证据能将其收敛为 committed/retry/cancel。checkpoint 只保存 ledger ref，不能把账本塞在可被覆盖的 state JSON 内。

#### `human_feedback_events`

不可变记录短期 patch 与长期学习输入：`feedback_event_id/decision_id`、decision、reason、edited payload、`decision_scope=intermediate_review|action_resolution|knowledge_governance`、`outcome=unknown`、作用域、敏感度、创建时间和创建时即可确定的 `experience_event_id`。`decision_id` 唯一，避免恢复重试重复生成反馈；中间复核不得标成 action approved，工具/Run 的后续结果以独立 outcome ExperienceEvent 关联同一 run/gate/decision，不回写源 feedback。Candidate/Validation/STAGED Wiki 状态由 `knowledge_evolution/store.py` 管理；未来 Artifact/Promotion 继续扩展该 Store。

#### 共享 Evolution Store（Phase 5 依赖，不重复建表）

直接复用 `AGENT_SELF_EVOLUTION_PLAN.md` 的 ExperienceEvent、EvolutionCandidate、Validation Report、Artifact Revision、release log/outbox。HITL migration 只增加 source-event mapping/idempotency 索引所需字段；具体 Candidate/Artifact schema、状态和投影修复归共享 evolution migration，本文不定义 `human_feedback_candidates`。

### 3.3 序列化契约

`AgentRunCheckpoint` 建议字段：

```python
@dataclass
class AgentRunCheckpoint:
    schema_version: int
    checkpoint_id: str
    parent_checkpoint_id: str | None
    run_id: str
    run_version: int
    execution_id: str
    task_id: str | None
    tenant_id: str
    user_id: str
    conv_id: str
    trace_id: str
    checkpoint_version: int
    boundary_type: str
    entrypoint: dict
    request_snapshot: dict
    authorization_snapshot: dict  # 仅保存 principal/scope/resource refs；恢复时重新授权
    messages: list[dict]
    reasoning_summaries: list[str]
    scratchpad: dict
    completed_steps: list[dict]
    pending_tool_calls: list[dict]
    plan_snapshot: dict | None
    dag_state: dict | None
    active_skill: str | None
    budgets: dict
    tool_trace_refs: list[str]
    memory_snapshot_refs: list[str]
    execution_ledger_refs: list[str]
    definitions: dict  # model/prompt/toolset/policy versions
```

序列化前运行 schema-aware recursive secret scrubber；不序列化 client、callback、open file、async task、credential value 和隐藏 CoT。含敏感消息/参数/patch 时使用带 `key_id` 的加密 envelope；scrub 或加密失败即 fail closed。AAD 至少绑定 `tenant_id + run_id + object_type + object_id + schema_version`，checkpoint/Gate/artifact 再分别绑定 version 或 subject hash，防止密文跨对象替换。反序列化必须验证 schema、hash、size、tenant/run 绑定和 definitions 兼容策略，不能只做 `dataclass(**json)`。

---

## 4. Phase 0：事实基线与 Shadow Risk

### H0-1：定义类型与状态转换表

**新增**：

- `agents/hitl/types.py`
- `tests/test_hitl_types.py`

类型：`RunStatus`（含 `pausing/cancelling`）、`GateStatus`、`GateType`、`HumanDecisionType`、`RiskAction`、`RiskSnapshot`、`AgentInterruption`（单个中断项）、`AgentInterrupted`（Agent 层非终态执行结果）、`AgentRunResult`（API/Orchestrator 顶层终态或非终态结果）、`ResumePatch`、`RunEvent`。

首版 GateType 至少固定 `TOOL_APPROVAL / RECOVERY_CONFIRMATION / CREDENTIAL_REAUTH / KNOWLEDGE_PROMOTION / KNOWLEDGE_ROLLBACK`，每类绑定独立 payload schema、resolution allowlist、TTL 和 reviewer policy，不能只靠自由文本 `gate_type` 分支。

实现纯函数状态机，禁止非法转换，例如 `APPROVED → REJECTED`、`SUCCEEDED → RUNNING`。Run transition 接收 `expected_run_version`；Gate decision 另接收 `expected_checkpoint_version + decision_id/hash`，测试必须证明两类版本不会混用。

ID helper 为 `run/execution/gate/decision/checkpoint/ledger/event/artifact/feedback_event/trace` 统一生成完整 UUID4 等级 opaque id，并在 JSON 中保留类型前缀；provider tool call id 原样绑定，禁止沿用当前 `str(uuid4())[:8]` request id 充当 durable identity。数据库唯一约束处理理论碰撞，API 授权不依赖不可猜性。

**验收**：

- [ ] 所有合法/非法转换有参数化测试。
- [ ] JSON 字段值固定为 snake_case，避免 Python/TypeScript 漂移。
- [ ] `run_id`/`execution_id`、`run_version`/`checkpoint_version` 的职责有参数化测试。

### H0-2：风险引擎 Shadow Mode

**新增/修改**：

- 新增 `agents/hitl/risk_engine.py`
- 修改 `mcp/tool_manifest.py`
- 修改 `agents/pre_execution_pipeline.py`
- 新增 `config/hitl_risk_policy.yaml`
- 新增 `tests/test_hitl_risk_engine.py`

扩展 ToolManifest（全部可选，保持兼容）：

```text
reversibility, supports_compensation, data_classification,
default_resource_tier, affected_resource_count_param,
target_environment_param, approval_policy_key
```

RiskEngine 先只输出 shadow decision，不改变执行结果。置信输入使用显式信号：参数完整度、证据覆盖、verifier disagreement、tool failure、resource metadata；不得读取 reasoning text 关键词。environment/tenant/resource tier/sensitivity 从服务端权威 context 解析，客户端/模型值只能作为增险信号。`hitl_risk_policy.yaml` 需 JSON Schema 校验、内容 hash 和 last-known-good 原子加载：加载失败时继续使用 last-known-good；从未有有效版本时 shadow 记录 `policy_invalid/unknown` 并禁止升到 enforce，但仍不改变现有执行，enforce 启动或热切换则 fail closed。

评分契约：四个分项先规范化到 `[0,1]`，weights 非负且总和大于 0，最终分数按权重和归一到 `[0,1]`；threshold 同域。hard deny/approval 先于评分，缺失/未知使用 policy 中的保守默认。相同 canonical input + policy hash 必须得到字节级稳定的 decision snapshot。

**验收**：

- [ ] 与现有 requires_approval 工具的 shadow 结果可对照。
- [ ] 记录 score breakdown、rule id 和 policy version。
- [ ] 缺字段 fail conservative，不抛出影响正常调用的异常。
- [ ] 非权威字段不能覆盖服务端环境/租户/敏感度，坏配置不会替换 last-known-good。
- [ ] BaseAgent、后台任务、Scheduler、DAG、Agent-as-Tool/Subagent 和直接管理端点完成入口清单；所有敏感工具路径均经过 Pipeline 或经审计的等价硬门禁，无 silent bypass。

### H0-3：建立基线指标

**修改/新增**：

- 新增 `agents/hitl/metrics.py`
- 修改 `monitor/performance_monitor.py` 或沿用当前 Prometheus 注册方式
- 新增 `evaluation/hitl/` 评测样例

记录当前工具调用量、审批触发率、旧工具重放成功率、任务延迟、DAG 并行利用率，并建立断线后结果回取、outbox backlog 和重复副作用的零值基线。建立按 tool/scene/environment/data sensitivity 分层的人工标注 shadow case set，固定“应拦截/不应拦截/不确定”的口径和无效打断率、漏拦截率分母；不确定样本不偷算成通过。没有基线时不设置拍脑袋的生产阈值，enforce 前把选定阈值和复核记录归档到 `evaluation/hitl/`。

Prometheus labels 仅使用有界的 tool/category/scene/environment/status/reason_code；`run_id/gate_id/user_id` 只进 trace/log，不作为指标 label，避免基数爆炸。为 backlog、oldest-event age、dead-letter、lease fencing reject 和 duplicate-side-effect 建告警阈值。

**Phase 0 退出条件**：状态/版本类型测试通过；RiskEngine shadow 对线上执行零行为改变；坏策略与非权威字段测试通过；基线定义、标注集版本和阈值复核流程可重复运行。

---

## 5. Phase 1：持久化 Run、Checkpoint 与 Gate

### H1-1：SQLite migration 与 Store

**新增/修改**：

- 新增 `agents/hitl/sqlite_store.py`
- 新增 `agents/hitl/checkpoint_store.py`
- 新增 `agents/hitl/gate_store.py`
- 新增 `agents/hitl/execution_ledger.py`
- 修改 `agents/task_system.py`，接入 `sqlite_store.py` 的连接配置和可传 transaction 的 task projection adapter
- 新增 `tests/test_hitl_checkpoint_store.py`
- 新增 `tests/test_hitl_gate_store.py`
- 新增 `tests/test_hitl_execution_ledger.py`
- 新增 `tests/test_hitl_run_control.py`

要求：

- 复用 `DOCFLOW_DB_PATH`；migration 使用 namespaced `schema_migrations(component, version, checksum, applied_at)`，以 `(component, version)` 为主键，不独占可能被其他模块使用的全局 `PRAGMA user_version`。每步有 checksum、幂等且旧数据库启动不丢数据，checksum 漂移 fail closed。
- connection helper 统一启用 `foreign_keys=ON`、WAL、busy timeout；async 路径不跨协程共享同一个裸 sqlite connection。
- `create_interruption()` Unit of Work 在一个事务中完成适用的 run/node CAS + checkpoint + gate + outbox；任一步失败全部回滚。有其他 runnable DAG 分支时 node 进入 waiting、run 保持 running。
- Run CAS：`UPDATE agent_runs ... WHERE run_version = expected`；Gate stale 校验使用 checkpoint version，禁止混用。
- pending Gate 启动恢复、TTL 扫描、outbox claim lease 回收和 dead-letter；同一 event_key 只产生一次领域动作。run claim 递增 `lease_epoch`，checkpoint/ledger/终态写入带 epoch 条件，过期 worker 即使继续运行也不能提交状态。
- 最终阶段 decision Unit of Work 同时签发精确绑定的一次性 grant；terminal/cancel/expire Unit of Work 必须同时收敛 Run、所有 pending Gate、未消费 grant、task projection 和 outbox。并发 reviewer decision、control command、TTL worker 只允许一个 CAS 路径成功，终态 Run 不得残留可决策 Gate。
- payload 大字段设上限；ToolResult/文档正文保存 ref，不直接复制。
- `agent_runs` 是运行状态真相源；当 `task_id` 非空时，Unit of Work 在同一 SQLite 事务调用 task projection adapter 更新 `agent_tasks`。切流后 pause/resume/waiting/terminal 状态禁止绕过 service 独立写 task 表，避免短暂 lag 被 BackgroundRunner 误拾取。

### H1-2：CheckpointCodec 与安全 scrubber

**新增**：

- `agents/hitl/checkpoint_codec.py`
- `agents/hitl/run_artifact_store.py`
- `tests/test_hitl_checkpoint_codec.py`
- `tests/test_hitl_run_artifact_store.py`

**修改**：`core/encryption.py`、`requirements.txt`、`.env.example`、`docker-compose.yml`。在现有 AES-GCM 上增加 `key_id → key` keyring、active key 和按对象生成的 AAD（至少绑定 tenant/run/object type/object id/schema，按对象再绑定 version/subject hash）；keyring value 必须是可校验的 base64 32-byte key，不能继续把任意短口令静默 SHA-256 成生产 key。旧单 key 只作有时限迁移兼容；显式固定可用的 `cryptography` 版本。

测试 API key、Authorization、Cookie、OAuth token、credential 对象不会进入 `state_json`；敏感 payload 加密 round-trip、错误 key、key rotation 和 size limit 均有覆盖。schema version/definition 不支持时返回结构化 `CHECKPOINT_VERSION_UNSUPPORTED` / `CHECKPOINT_DEFINITION_INCOMPATIBLE`，不静默降级执行旧动作。

### H1-3：HumanDecisionService

**新增**：

- `agents/hitl/decision_service.py`
- `agents/hitl/authorization.py`
- `tests/test_human_decision_service.py`

**复用/修改**：`core/security.py`、`mcp/audit_service.py`、`agents/decision_record.py`、`mcp/action_audit.py`。Principal 继续作为身份来源，新增 Gate type/resource scope 授权映射；把 `run_id/execution_id/gate_id/decision_id/checkpoint_version` 接入现有 DecisionRecord/ActionAudit 链路，不新建无法关联的第三套审计日志。

职责：

1. 创建 Gate。
2. 按 principal 查询可见 Gate。
3. approve/reject/modify/replan/cancel。
4. 检查 checkpoint version、TTL、tenant、reviewer role，以及 Gate schema 要求的 subject version/hash。
5. 以 `decision_id/hash` 幂等写 Gate 终态、审计和 outbox event。
6. 不直接执行工具；只调度恢复 worker。
7. modify/replan 再评估仍需确认时创建带 `parent_gate_id + lineage_kind=revision` 的新 Gate，旧 Gate 保持终态。
8. 多阶段 reviewer policy 通过带 `lineage_kind=review_stage` 的 parent Gate chain 执行；前序批准后创建下一阶段 Gate 并返回 `awaiting_next_review`，separation-of-duty 要求下拒绝复用同一 reviewer，最终阶段前不得签发 grant 或调度 action resume。
9. cancel/expire/revoke 与 Run control 共享 Unit of Work，原子终结关联 pending Gate、撤销 grant 并按 Gate policy 选择 replan/fail/cancel，不能只更新 Gate 状态。
10. 单阶段或最终复核批准时签发 `approval_grants` 行；消费由 runtime 在工具执行边界做 fencing-token CAS，decision service 不把 grant 展开成可复用布尔值。

### H1-4：进程重启与迁移测试

关闭 Store/重建 service 后继续读取 pending Gate；模拟旧 schema、hash 损坏、事务中途异常、重复/并发 decision、stuck outbox claim、lease 过期后的旧 worker fencing、错误 encryption key 和清理任务。

**Phase 1 退出条件**：只做持久化和决策状态，不接管生产 Agent；所有 Store/State 测试通过。

---

## 6. Phase 2：ReAct 中断与恢复

### H2-1：PreExecutionPipeline 返回 typed interruption

**修改**：

- `agents/pre_execution_pipeline.py`
- `mcp/tool_manager.py`
- `mcp/structured_error.py`
- `agents/react_executor.py`（若抽象边界适合承载）
- `agents/agent_tool.py`
- `agents/subagent.py`
- `tests/test_hook_and_permission_alignment.py`
- `tests/test_mcp_approval.py`
- 新增 `tests/test_hitl_nested_agent.py`

短期兼容：ToolResult 可保留 `APPROVAL_REQUIRED`，但必须携带结构化 `AgentInterruption`，且 BaseAgent 检测后不能当普通失败继续 Loop、自动恢复或触发 direct-LLM fallback。内部结果采用判别联合 `AgentStepOutcome = AgentResponse | AgentInterrupted`；`AgentResponse` 继续只表达终态回答，避免把非终态塞入 `success/termination_reason`。一个 assistant tool-call batch 可收集多个 interruption，每个绑定自己的 `tool_call_id/gate_id`。Agent-as-Tool/handoff/Subagent 适配器必须保留这一判别联合并冒泡 interruption，禁止转换成 `AgentToolResult(success=False)` 后被父 Agent 当普通 Observation 吞掉。

目标返回：

```text
AgentInterrupted(
  status="waiting_human",
  run_id=...,
  interruptions=[...],
  checkpoint_id=...,
)
```

### H2-2：BaseAgent 保存 checkpoint 并退出

**修改**：

- `agents/base.py`
- `agents/types.py`
- `agents/orchestrator.py`
- `api/main.py` 的 chat/stream 响应映射
- 新增 `tests/test_hitl_react_interrupt.py`

关键改造：

1. API/Orchestrator top-level 入口创建并持久化一次 `run_id`，写入 `Request`、`ToolContext` 后向所有 Agent/DAG node 透传；每个子执行只生成 `execution_id`。后台 handler 绑定已有 `task_id/run_id`，Agent-as-Tool/Subagent 不再把短子 request id 当运行身份。
2. pending approval 时完成当前 step 的 `waiting_human` 记录，不计为 tool failure，不触发自动恢复或连续失败升级。
3. 从当前 messages、全部 pending tool calls、已完成 sibling call 结果、active skill、budget、trace ref 构建 checkpoint。
4. 一个事务可为同一 checkpoint 创建多个 Gate；只解决部分 Gate 时，恢复已解决 call 后写 parent-linked 新 checkpoint，再返回 remaining interruptions，不能放行未解决 call。剩余 Gate 的 expected version 仍校验自身创建 snapshot，下一次执行前按 call/payload/resource hash rebase；无法 rebase 时终结为 stale 并创建后继 Gate。
5. 原子创建 Gate 后返回 waiting result，释放 SSE/HTTP 和执行协程。
6. Orchestrator 识别本层或嵌套 Agent 冒泡的 `AgentInterrupted` 后保存完整父执行栈，跳过 Critic、fallback、DAG 最终合成和终态 Memory 写入，向顶层返回 `AgentRunResult(status=waiting_human, ...)`；恢复始终从原 top-level entrypoint 进入。
7. 每个 Gate 创建先发送 `gate_created`；单 ReAct/no-runnable 场景在 Run 进入 waiting 后再发送 `run_interrupted` 并终结本次 SSE。非流式路径返回包含 `run_id/gate_ids/checkpoint_version` 的非终态响应。两者都不承诺原连接承担后续输出；Phase 4 有兄弟分支继续时改发 `node_waiting_human`，不得误终结整个 run。

### H2-3：Resume Worker

**新增/修改**：

- 新增 `agents/hitl/runtime.py`
- 复用 `agents/hitl/run_artifact_store.py`（可复用 `core/tool_result_store.py` 的格式化/TTL 思路，不复用其默认关闭和弱授权假设）
- 修改 `agents/background_runner.py`
- 修改 `agents/task_system.py`
- 修改 API lifespan，启动 typed run-event/outbox consumer
- 新增 `tests/test_hitl_resume_runtime.py`
- 更新 `tests/test_hitl_run_artifact_store.py`

Resume 顺序：

```text
claim event/run lease
  → load + verify checkpoint
  → re-auth principal/resource/credential
  → apply decision patch
  → check idempotency/execution ledger
  → CAS set RESUMING + renew run lease
  → reconstruct original top-level entrypoint
  → continue Agent/Orchestrator from checkpoint
  → persist next gate or final result + run event
  → ack event
```

单阶段或最终复核 approve 才对待执行 tool call 生效；中间复核 approve 只产生下一 Gate。工具结果回写 messages 后必须继续 LLM loop。runtime 从 `approval_grants` 读取 `gate_id + checkpoint_version + tool_call_id + canonical_payload_hash` 绑定的 grant，并以 fencing token 在同一事务创建/绑定 `prepared` ledger 后完成一次性消费；后续重试只沿用该 ledger/provider idempotency key，替代旧的通用 `approval_granted=True`。reject 产生结构化 Observation。modify 对精确 edited payload 在最终阶段形成一次性 grant；只有风险/作用域扩大、下一复核阶段或 hash 不匹配时才生成后继 Gate，避免静态 `requires_approval` 无限循环。恢复 Supervisor/DAG 时保留上层 plan/quality/synthesis 边界，不能只恢复当前 BaseAgent。

`replan` 在 Phase 2 先覆盖非 DAG/top-level Planner：把当前 plan version 标记 superseded，保留已完成且仍有效的 Observation，生成新 plan version 后回到原 Agent/Orchestrator；不得把 replan 降级成 reject 文本。Phase 4 再扩展为 node 级 reuse/invalidate/supersede。`cancel` 走 Run control Unit of Work，不再调用 LLM/工具，并原子取消关联 pending Gate/grant。

worker 处理完成后写 `run_completed/run_failed/run_interrupted` event，并把 `result_json/result_ref/error` 保存到 `agent_runs`。`run_artifact_store` 的 ref 绑定 tenant/user/run、artifact type、加密 key、content hash、size、TTL，并只经授权 API 解引用；不能返回本地绝对路径。checkpoint 中的 ToolResult/大消息 ref 也必须落到该 durable store，不能引用默认关闭的临时文件。Phase 2 先用 RunStore/service integration test 证明原连接断开后结果仍在；Phase 3 再通过 `GET /agent-runs/{run_id}` 和 run event stream 对外提供唯一终态结果。

### H2-4：崩溃残留写操作接 Gate

把 pending-step 检查移出 `last_succeeded_step_index > 0` 条件，确保首步崩溃也处理；将“写工具残留直接标记 failed 后继续”的分支改为创建 `RECOVERY_CONFIRMATION` Gate 并立即退出当前 handler。其 `decision` 仍使用通用动作，恢复分支由 gate-specific `resolution_code` 选择：

| `resolution_code` | 通用 `decision` | 行为 |
|---|---|---|
| `confirm_not_executed_and_retry` | `approve` | 有证据确认未执行后，以原 idempotency key 重试 |
| `confirm_executed_and_skip` | `approve` | 绑定外部 receipt/人工证据，账本收敛为 committed 并注入 Observation |
| `cancel_and_investigate` | `cancel` | 不再自动执行，Run 取消并保留调查材料 |

未知执行结果不得默认重试。

### H2-5：幂等账本与并发测试

幂等键建议：

```text
sha256(canonical_json({
  version, tenant_id, run_id, execution_id, step_id,
  tool_call_id, tool_name, tool_version, canonical_params
}))
```

禁止无分隔字符串拼接，canonical JSON 必须固定 key 顺序、Unicode 和数字格式。批准动作先在同一事务把一次性 grant 绑定/消费到新建或已匹配的 `prepared` ledger；越过外部调用边界前以当前 fencing token CAS 为 `executing`，执行后写 `committed`。遗留 `prepared` 证明尚未调用，可沿用同一已授权 ledger 安全重新 claim；遗留 `executing` 必须先变为 `unknown` 并进入 Recovery Gate，不得自动重试。对支持原生 idempotency key 的外部 API 透传该键，并保存 provider receipt/resource version 作为判定证据。

### H2-6：协作式 Pause / Cancel

**修改**：

- `agents/task_system.py`
- `agents/background_runner.py`
- `agents/base.py`
- `agents/hitl/runtime.py`
- 更新 `tests/test_long_running_task.py`
- 新增 `tests/test_hitl_pause_cancel.py`

`POST pause` 以 `control_request_id + expected_run_version` 幂等 CAS 写 `PAUSING`，BaseAgent/BackgroundRunner 在 LLM 调用前后、tool 调用前后和 DAG node 边界检查控制意图；到安全点保存 checkpoint 后才写 `PAUSED`。`POST resume` 只接受 `PAUSED`，同样经 CAS 写 `RESUMING` 后调度 worker；`WAITING_HUMAN` 必须拒绝普通 resume。Cancel 对未开始动作立即生效；已发出的外部调用只能等待结果或进入 unknown/recovery，不能宣称已回滚。Run 进入 terminal 时在同一事务取消所有 pending Gate、撤销未消费 grant、更新 task projection 并写 event；Gate decision/TTL 与 cancel 并发时只允许一个状态转换胜出。

`TaskStatus` 增加 `WAITING_HUMAN/PAUSING/RESUMING/CANCELLING` 作为 `agent_tasks` 投影状态，现有 `pause_task()/resume_task()` 改为调用 run control service，不再独立改表形成第二真相源。

同时修改 `acquire_task()` / `recover_after_restart()`：过期的普通 `RUNNING` lease 可重新排队，但关联 run 为 waiting/pausing/paused/cancelling 时不得被批量 SQL 重置成 queued；恢复必须由对应 Gate/control event 驱动。

**Phase 2 退出条件**：approve、reject、modify、非 DAG replan、同批多 Gate 部分解决、nested Agent interruption、restart resume、double approve no duplicate side effect、disconnect 后结果持久化（service 层）、cooperative pause/resume、cancel/decision/TTL race、unknown side-effect recovery 集成场景全部通过；HTTP 重连回取在 Phase 3 验收。

---

## 7. Phase 3：统一 API、兼容迁移和前端

### H3-1：新增统一 API

**修改**：`api/main.py`；建议随后从主文件拆出 `api/routes/hitl.py`。

端点：

```text
GET  /human-gates?status=pending&run_id=&task_id=&cursor=&limit=
GET  /human-gates/{gate_id}
POST /human-gates/{gate_id}/decide
POST /human-gates/{gate_id}/revoke
GET  /agent-runs/{run_id}
GET  /agent-runs/{run_id}/events
POST /agent-runs/{run_id}/pause
POST /agent-runs/{run_id}/resume
POST /agent-runs/{run_id}/cancel
```

`decide` body：

```json
{
  "decision_id": "client-generated-uuid",
  "decision": "approve|reject|modify|replan|cancel",
  "resolution_code": "gate-type-specific-code",
  "expected_checkpoint_version": 3,
  "expected_subject_version": 7,
  "expected_subject_hash": "sha256:...",
  "reason_code": "...",
  "reason_text": "...",
  "edited_payload": {}
}
```

`pause/resume/cancel` body：

```json
{
  "control_request_id": "client-generated-uuid",
  "expected_run_version": 12,
  "reason_code": "...",
  "reason_text": "..."
}
```

`revoke` 只开放给 system/admin policy，body 使用 `revocation_id + expected_checkpoint_version + reason_code + reason_text`；幂等/冲突规则与 decide 相同，只允许 `PENDING → REVOKED`，不能伪装成 reviewer reject 或重写已终结 Gate。已 APPROVED 但未消费的 grant 若因 policy/run cancel 被撤销，只更新 grant + 追加审计/outbox，Gate 仍保留原批准历史。

请求校验：`reject/modify/replan` 要求 `reason_code + reason_text`，`modify` 还要求符合 Gate schema 的 `edited_payload`；服务端按 Gate type 校验完整的 `decision × resolution_code` 矩阵，而不是只校验 resolution 字符串，普通 Gate 不接受细分码。Knowledge/Recovery 等外部 subject Gate 强制 `expected_subject_version/hash`，Tool Gate 可由 server-bound call hash 填充。其他 decision 不接受静默夹带的 edited payload。所有文本/JSON 有大小上限，未知字段按版本化 schema 拒绝。

返回 `202 Accepted` 表示决策已持久化；单阶段/最终阶段等待恢复时 `resume_status=scheduled`，中间复核阶段为 `awaiting_next_review`，不得同步调用工具。控制请求也只落控制意图/outbox，相同 `control_request_id + request hash` 幂等返回，相同 id 不同内容或 stale run version 返回 409。`GET /agent-runs/{run_id}` 返回 `run_version/status/pending_gates/result|result_ref/error`，`/events` 从 `agent_run_events.public_payload_json` 发送 `gate_created/node_waiting_human/run_interrupted/gate_decided/run_resuming/run_completed/run_failed`，支持 `Last-Event-ID`/sequence 补发。`resume` 只处理 `PAUSED`；对 `WAITING_HUMAN` 返回 `409` 并指向待决 Gate。

list 以 `(created_at, gate_id)` 稳定 cursor 排序，`limit` 有服务端上限；cursor 为不透明、签名且绑定 tenant/filter/sort 的服务端 token，不能接受客户端直接拼接的跨租户游标。授权行为：list/detail/decide/run 查询都绑定 `principal.tenant_id + user/resource/reviewer scope`；对无权访问的跨租户 ID 使用不泄露资源存在性的统一 404，只有已确认资源可见但角色不足时返回 403。

### H3-2：兼容两套旧 API

**修改**：

- `agents/permission.py`
- `agents/approval_lifecycle.py`
- `api/main.py`
- `agents/permission_hooks.py`

迁移步骤（按此顺序，避免旧前端期待同步 `result/replay` 时被破坏）：

1. 先发布统一 API、run 查询/events 和新版前端，旧端点行为保持不变但记录调用量。
2. 新请求改由 `HumanDecisionService` 创建 Gate。旧 pending record 没有 durable run/checkpoint，不能导入后冒充可恢复 Gate；切流前按旧语义排空，无法安全完成的由管理员 cancel/export 并审计。
3. 调用方迁移完成后，以 `HITL_LEGACY_APPROVAL_ADAPTER_ENABLED` 切换旧接口为统一服务 adapter，禁止直接 `_tool_manager.call()`。
4. 旧 approve 返回版本化 `202` payload：保留 `approval` 外壳，`result/replay=null`，新增 `run_id/gate_id/resume_status`；同时发送 `Deprecation`、`Sunset`、`Link` headers 和调用指标。文档明确这是异步语义迁移，不声称完全兼容。
5. 调用量归零且无旧 pending 后，删除内存 `_pending` 真相源和 replay callback；回滚 adapter 不能重新启用单工具 replay。

adapter 明确映射旧词汇：legacy `deny/denied` ↔ unified `reject/rejected`，并保留 legacy response 的 `status=denied` 直到 sunset；`expired/revoked/cancelled` 不压成 denied。两套旧 list 的字段名、404 行为和 `result` vs `replay` 外壳分别做契约测试，不能只测其中一套。

### H3-3：前端 Gate Card

**修改/新增**：

- `frontend/src/api/docflow.ts`
- `frontend/src/App.tsx`
- `frontend/src/components/TaskPanel.tsx`
- 新增 `frontend/src/components/HumanGateCard.tsx`
- 对应 CSS 与测试

功能：

- 风险分项和命中规则。
- 当前计划/步骤、参数原值与修改值。
- 按服务端 Gate schema/decision matrix 渲染 approve/reject/modify/replan/cancel 中允许的动作，禁止前端自行推断全量按钮。
- 多阶段 Gate 展示当前/总阶段、已完成阶段、下一 reviewer policy 和 separation-of-duty 约束；中间阶段批准后不得显示“工具即将执行”。
- 按 Gate schema 渲染 Recovery 的 ledger/receipt/resolution，以及 Knowledge 的 Candidate/Artifact revision、evidence/conflict/validation/scope/rollback；未知 Gate type fail closed，不降级成通用“允许”按钮。
- pending → decided → resuming → completed 分阶段展示。
- TaskPanel 增加 waiting_human/paused/resuming 状态、pause/resume 按钮和步骤时间线。
- 页面刷新或原 SSE 断开后按 `run_id` 重连 events/查询 run，能够补回最终结果，不制造第二条重复 assistant message。

### H3-4：通知与超时

第一阶段使用 durable run event SSE，网络受限时以带 ETag/run_version 的 `GET /agent-runs/{run_id}` 轮询兜底；断线重连从 Last-Event-ID 补发并由客户端按 event id 去重。若 cursor 早于保留窗口，服务显式发送 `event_reset` + 当前 run snapshot（或返回版本化 410），客户端转 GET 重建，不能静默漏事件。不在 Agent 协程内等待。TTL worker 通过与 decide/cancel 相同的 Unit of Work 和 CAS 将 Gate 标记 expired，同时按策略原子触发 replan/fail/escalate、收敛 Run/grant/task projection；不能只更新 Gate 后留下 waiting run。通知事件与 resume event 使用不同 event type/idempotency key，重复通知不能重复恢复。

**Phase 3 退出条件**：用户能从聊天卡片和任务面板完成完整决策，不需要调用旧 API 或查看日志；刷新/断线重连可恢复 pending 状态和唯一最终结果，旧 adapter 的异步迁移测试通过。

---

## 8. Phase 4：DAG 异步 Gate 与 Replan

### H4-1：DAG NodeState 与 GateNode

**修改**：

- `agents/supervisor_agent.py`
- `agents/orchestrator.py`
- `agents/hitl/types.py`
- `agents/hitl/checkpoint_store.py`（新增 `agent_run_nodes` migration/CRUD/CAS）
- `tests/test_supervisor_agent.py`
- 新增 `tests/test_hitl_dag_gate.py`

为 SubTask 增加可选：`gate_policy`、`requires_human_review`、`review_payload_template`。运行时风险策略也可动态把普通节点转为 waiting gate。

### H4-2：接通 checkpoint_callback

在每层调度前后、每节点完成和 Gate 产生时调用 callback，持久化：

- 已完成节点结果引用。
- waiting 节点和 Gate id。
- runnable/blocked 节点集合。
- plan version 和 dependency hash。
- 每个 pending Gate 的 interrupt id 与 dag node id 映射；不得用单一 `waiting_gate_id` 覆盖并行 Gate。

Orchestrator 调 `DAGExecutor.execute()` 时必须传入 runtime callback。

### H4-3：分支级继续与恢复

调度规则：

- waiting node 不加入当前 gather。
- 其后代标记 blocked_by_gate。
- 不依赖该 Gate 的节点继续。
- 没有 runnable/running node 且存在 pending gate 时，run 才整体进入 waiting_human 并写 `run_interrupted`；仍有兄弟分支运行时 run 保持 running，只写 `gate_created/node_waiting_human`，节点和 Gate 可独立查询，原流式连接可继续接收兄弟分支事件。

### H4-4：增量 Replan

接入 `SupervisorAgent.revise_plan()`：人工 `modify/replan` 或关键证据变化时生成新 plan version。对旧节点逐个分类：reuse / invalidate / supersede / new。

**Phase 4 退出条件**：并行分支测试、Gate 恢复测试、plan version 测试和无重复节点执行测试全部通过。

---

## 9. Phase 5：人工反馈进入 Memory / Knowledge

### H5-1：当前运行 ResumePatch

H5-1 只依赖 Phase 2 durable resume，不依赖共享 Evolution Store，可作为当前 run 修正能力独立交付；它不得写入长期可召回记忆。

**新增/修改**：

- `agents/hitl/feedback_pipeline.py`
- `agents/hitl/runtime.py`
- `tests/test_hitl_feedback_pipeline.py`

把 edited params、constraints、replan instruction、corrected result 以 typed ResumePatch 注入当前 checkpoint。字段使用 allowlist/schema/size limit，reviewer 自由文本作为带来源的 Observation data，禁止直接拼接为 system prompt。其优先级高于模型计划，但仍受 guardrail/policy/permission 约束；测试覆盖 prompt injection、超长 payload、未知字段和跨 run 污染。

### H5-2：Feedback Event 与候选记忆

**复用/修改**：

- `agents/hitl/feedback_pipeline.py`
- `agents/hitl/sqlite_store.py`（只增加 `human_feedback_events` 和 source mapping migration）
- `knowledge_evolution/store.py`（当前共享 Experience/Candidate/Validation/STAGED Wiki 权威 Store）

决策提交事务立即追加 `human_feedback_event` 和 `feedback_ready` outbox event；`decision_scope` 在提交时区分中间复核、最终 action resolution 与 knowledge governance，初始 outcome 只记 unknown，不等待异步工具结果。`experience_event_id` 由固定 namespace + `feedback_event_id` 确定性生成并在源事件创建时写入，因此源事件无需事后更新；consumer 以 `source_event_id=feedback_event_id` / event id 唯一约束幂等 upsert 共享 ExperienceEvent，失败重试或 dead-letter，未映射成功时禁止派生 Candidate。恢复完成后由共享 Experience pipeline 追加独立 tool/task outcome event，Consolidator 按 run/gate/decision 相关联；不得回写旧 feedback 伪造当时已知结果。Candidate 由共享 extractor/consolidator 生成，不直接写可召回的 `agent_memory` collection。映射至少包含：

```text
source_type=human_feedback
trace_id/run_id/execution_id/gate_id/decision_id
verification_subject=action|knowledge|preference|procedure
tenant_id/user_id/project_id + visibility_scope
outcome + confidence_kind + verified_level
evidence/tool_trace_ids
```

反馈语义按 requirement 映射到共享 `constraint/procedure/fact|claim/failure_lesson/risk_signal`，用户偏好用 constraint subtype/confidence_kind 表达。`decision_id` 只保证 source event 幂等，Candidate 自身仍按共享 canonical identity/revision/CAS 去重。action approve 不生成事实型 human_verified；只有 `verification_subject=knowledge`、绑定 Candidate revision/hash 和证据的明确确认才可成为验证输入。MVP 保持 `auto_promotion_enabled=false`；`KNOWLEDGE_PROMOTION` Gate 的决策只推进既有 Candidate/Artifact，不再次进入普通 extractor，独立 correction 才创建新 source event。

### H5-3：去重、冲突与策略建议

**复用/修改**：

- `memory/agent_memory.py`
- `memory/scope_policy.py`
- `mcp/conflict_detector.py`（复用现有知识冲突检测）
- `knowledge_evolution/store.py`、`knowledge_evolution/checker.py` 与共享 Validation/Promotion Service
- 新增 `memory/knowledge_promotion.py`（仅作 Promotion Service 适配，不持有 Candidate/Artifact/release 真相）

为 `ConflictDetector.detect(chunks, query)` 复用共享 candidate→chunk adapter，不改其检测器职责，且 timeout/error/indeterminate 不得解释为 clear。Promotion adapter 只在 Artifact Revision 已 `ACTIVE` 时把 `candidate_id/artifact_id/artifact_version/release_status/provenance_json` 投影到 AgentMemoryStore；`search/search_by_policy` 存储层过滤非 Active。tenant/user/scope/type 语义去重修复由共享 evolution Phase 3/4 一次完成，HITL 不再实现第二份 merge 逻辑。相似风险反馈只生成共享 `policy_proposal`，不直接修改 `hitl_risk_policy.yaml`。

### H5-4：Knowledge Promotion Gate

Candidate 进入发布流程时创建 `KNOWLEDGE_PROMOTION` Gate；已发布 Artifact 的停用/回滚使用独立 `KNOWLEDGE_ROLLBACK` Gate。payload 包含 Candidate/Artifact revision/hash、validation report、claim/evidence/conflict、scope/sensitivity/TTL、离线收益/回归风险、目标 diff 和 rollback target。Gate-specific allowlist 分开定义：Promotion 只接受 `approve_candidate/reject_candidate/modify_candidate/promote_scope`，Rollback 只接受 `deprecate_artifact/rollback_version`；两类 Gate 均可按 schema 支持通用 cancel，但不能互用治理动作。modify 后生成新 Candidate revision并使旧 validation/Gate 失效。

通用 decision 映射固定为：`approve_candidate/deprecate_artifact/rollback_version → approve`，`reject_candidate → reject`，`modify_candidate/promote_scope → modify`；服务端以 Gate type + resolution allowlist 校验，不允许客户端自定义任意治理动作。

批准只调用共享 Promotion Service。当前 `knowledge_evolution` 的显式 stage 仅生成 `STAGED` Wiki Revision，进入 `ACTIVE` 仍服从后续自进化发布/Canary 门槛。MySQL 与 Chroma/Wiki/Graph 的 outbox/saga、唯一 promotion id 和投影 receipt 由该 Service 统一管理；HITL 不复制 saga。project 或任何扩大可见范围的发布要求授权 reviewer、可信 project identity/membership 和 evidence 再分发权；这些边界未落地时只允许 user/document candidate-only。`global_template` promotion 在 R-SE13 门禁前直接拒绝。

### H5-5：可撤销与反学习

如果后续发现反馈错误：先通过共享 release state 把 Active Artifact 置为 `DEPRECATED/ROLLED_BACK` 并停止所有投影召回，再追加 correction ExperienceEvent/新 Candidate revision；不能物理覆盖 provenance，也不能发明 Candidate `revoked` 状态。对 Wiki/Graph/Memory/Skill/Policy 使用同一 rollback/deprecation Gate 和 Promotion Service。

**Phase 5 退出条件**：H5-1 与独立 candidate-only Store/Validation 可按切片标记完成；整个 Phase 5 只有在 action approval 与 knowledge verification 隔离、feedback→Experience 一次映射、HITL 无第二 Candidate/Artifact 真相源、非 ACTIVE 默认不可召回、revision 使旧审批失效，以及作用域、冲突、幂等 promotion、deprecate/rollback 和投影收敛测试全部通过后才完成。当前 candidate-only 已可用于 Git diff 离线闭环，但 feedback consumer、Knowledge Gate 与 ACTIVE Promotion 仍未落地，因此整个 Phase 5 继续保持未完成。

---

## 10. Phase 6：评测与发布

### H6-1：测试矩阵

| 层级 | 测试文件/范围 | 重点 |
|---|---|---|
| 单元 | `tests/test_hitl_types.py`、`tests/test_hitl_risk_engine.py`、checkpoint/gate/grant/control/ledger tests | 状态机、双版本 CAS、风险、TTL、一次性 grant、control 幂等、outbox lease、序列化/加密 |
| Loop 集成 | `tests/test_hitl_react_interrupt.py`、`tests/test_hitl_resume_runtime.py`、`tests/test_hitl_pause_cancel.py`、`tests/test_hitl_nested_agent.py` | approve/reject/modify/replan/restart/断线回取/协作暂停/嵌套中断冒泡 |
| API/兼容 | 新增 `tests/test_hitl_api.py`，更新 `tests/test_mcp_approval.py` | 202/GET/events、授权、旧 payload adapter/sunset、无直接 replay |
| 工具安全 | 更新 `tests/test_hook_and_permission_alignment.py`、`tests/test_mcp_approval.py` | Pipeline 唯一触发、grant 精确绑定、参数重校验 |
| 长任务 | 更新 `tests/test_long_running_task.py` | pause/resume、崩溃残留 Gate、lease |
| DAG | `tests/test_hitl_dag_gate.py` | 分支不阻塞、多 Gate 映射、node CAS、增量 replan |
| Evolution/Memory | `tests/test_hitl_feedback_pipeline.py` + evolution/memory tests | source-event 幂等映射、共享 Candidate/Artifact、ACTIVE-only、scope/provenance、promotion/rollback |
| Frontend | `App`/`HumanGateCard`/`TaskPanel` Vitest | 状态展示、参数编辑、断线重连、冲突错误 |
| 安全 | 新增 `tests/test_hitl_security.py` | 跨租户、越权、存在性泄露、敏感字段、key rotation/缺失 |

建议验证命令（实施时以当时基线为准，不在计划中写死 passed 数）：

```powershell
$hitlTests = @(Get-ChildItem -LiteralPath tests -Filter 'test_hitl_*.py' | ForEach-Object { $_.FullName })
.venv\Scripts\python.exe -m pytest @hitlTests tests/test_human_decision_service.py tests/test_mcp_approval.py tests/test_hook_and_permission_alignment.py tests/test_long_running_task.py tests/test_supervisor_agent.py -q
.venv\Scripts\python.exe -m pytest -q
Set-Location frontend
npm test
npm run build
```

### H6-2：故障注入

必须模拟：

1. checkpoint 写入前/后崩溃。
2. 工具执行成功但 commit 账本前崩溃。
3. 决策提交后 worker 启动前崩溃。
4. Resume worker 执行中 lease 过期。
5. checkpoint schema/prompt/tool definition 已升级。
6. 两 reviewer 并发给出不同决策。
7. 等待期间权限撤销、凭证过期、资源版本变化。
8. outbox worker claim 后崩溃、lease 回收并重复投递。
9. 原 SSE/HTTP 断开后恢复成功，客户端重连取得同一最终结果。
10. pause 到达时外部写调用正在执行，结果进入 committed 或 unknown/recovery，不能丢账。
11. shared Promotion Service 在目标投影写成功前后崩溃，不能提前进入 ACTIVE recall、重复晋升或造成 HITL/evolution 状态分叉。
12. reviewer decide、TTL expire 与 run cancel 同时到达，Run/Gate/grant/task projection 只有一个合法收敛结果。
13. Agent-as-Tool/Subagent 内产生 Gate 后进程重启，恢复仍回到原 top-level run 和父调用栈。

### H6-3：灰度顺序

```text
disabled
  → shadow（全部工具，只记录建议）
  → enforce（开发环境高风险写工具）
  → canary（少量租户/用户）
  → production（write_document/edit_document/export_document）
  → MCP management / agent-as-tool / DAG gates
  → knowledge promotion gates
```

每一步至少观察 Gate 触发率、无效打断、等待时长、恢复成功率、任务完成率和重复副作用。灰度按能力通道独立放行：Core HITL 只依赖 P0-P3/Core 门槛；DAG、Agent-as-Tool、Feedback/Knowledge 未分别通过测试和故障注入时保持各自 flag 关闭，不能用 Core 通过结果替代扩展能力证据。

### H6-4：发布门槛

以下门槛对准备开启的能力通道分别取证；Core 通过不自动证明 DAG/Agent-as-Tool/Knowledge 已通过，未取证能力保持关闭。

- [ ] 重复外部副作用、跨租户访问、未授权恢复为 0。
- [ ] 所有 requirement 端到端场景自动化通过。
- [ ] 服务重启和迁移演练通过。
- [ ] 非 Gate 路径 P95 开销不超过基线 5%。
- [ ] 旧 API 调用量降至 0 或已明确保留兼容期。
- [ ] Shadow 抽样复核证明阈值可接受后才开启 enforce。
- [ ] outbox 无未处置的长期 backlog/dead-letter，断线结果回取和多 Gate 映射演练通过。
- [ ] 数据保留、加密 key rotation/丢失、备份恢复和 pending run 清理演练通过。

---

## 11. Feature Flags 与回滚

建议配置（运行模式使用单一枚举，避免 `ENABLED=0` 与 `SHADOW_MODE=1` 的组合歧义）：

```text
HITL_RISK_MODE=disabled         # disabled|shadow|enforce；只控制动态 RiskPolicy
HITL_CHECKPOINT_ENABLED=0
HITL_UNIFIED_API_ENABLED=0
HITL_DAG_GATE_ENABLED=0
HITL_FEEDBACK_LEARNING_ENABLED=0
HITL_KNOWLEDGE_PROMOTION_ENABLED=0
HITL_LEGACY_APPROVAL_ADAPTER_ENABLED=0
HITL_ARTIFACT_DIR=./data/hitl_artifacts
HITL_CHECKPOINT_MAX_BYTES=1048576
HITL_PUBLIC_EVENT_MAX_BYTES=65536
HITL_RUN_LEASE_SECONDS=60
HITL_RUN_HEARTBEAT_SECONDS=20
HITL_GATE_DEFAULT_TTL_SECONDS=86400
HITL_EVENT_RETENTION_DAYS=30
DOCFLOW_ENCRYPTION_ENABLED=1
DOCFLOW_DATA_ENCRYPTION_ACTIVE_KEY_ID=hitl-v1
DOCFLOW_DATA_ENCRYPTION_KEYS_PATH=/run/secrets/docflow-data-keys.json
```

这些默认值是首版安全上限/运维起点，需经 Shadow 基线调整；Gate type 可覆盖 TTL。`heartbeat < lease/2`、正数 size/TTL 和 artifact dir 必须在 data volume 内均由启动校验强制。`disabled/shadow` 不得关闭 ToolManifest `requires_approval`、guardrail 或硬拒绝。`enforce` 必须同时启用 checkpoint 与 unified API；未通过 nested interruption 测试时 Agent-as-Tool/Handoff 能力必须关闭或对会触发 Gate 的工具 fail closed，不能退化为普通失败继续。`HITL_FEEDBACK_LEARNING_ENABLED=1` 要求共享 evolution event collection/Candidate Store 可用，`HITL_KNOWLEDGE_PROMOTION_ENABLED=1` 还要求 Validation/Promotion Service 可用且自进化配置至少为 `candidate_only`，MVP `auto_promotion_enabled` 仍必须为 false。生产/敏感数据环境禁止关闭现有 `DOCFLOW_ENCRYPTION_ENABLED`，active key 必须出现在 keyring 中。非法组合直接拒绝启动而不是静默降级；真实 key 通过 secret/file 注入，`.env.example` 只给格式说明，不把 key JSON 明文提交进仓库。

回滚原则：

- `HITL_RISK_MODE: enforce → shadow` 只影响动态评分是否新触发 Gate；静态审批仍生效，已存在的 pending run 仍由 durable runtime 恢复或由管理员显式 cancel/export，不能退回旧单工具 replay。
- 不删除新表、不降级 schema；旧代码忽略新表。
- 对已经 `WAITING_HUMAN` 的 run 提供管理员 cancel/export，不可静默丢弃。
- 切回旧二进制前必须先停止创建新 Gate、排空/处置所有非终态 run、验证旧 schema 可忽略新表并备份；一旦统一 adapter 切流，普通配置回滚不得重新启用工具 replay。
- encryption key 不得随应用回滚删除；旧 key 至少保留到对应 checkpoint 保留期结束或完成重加密。

---

## 12. Requirement → Phase → Test 映射

| Requirement | 实施步骤 | 必须提供的主要证据 |
|---|---|---|
| R-HITL01 风险策略 | H0-2、H6-3 | `test_hitl_risk_engine.py` + shadow 数据集/阈值复核记录 |
| R-HITL02 Durable Checkpoint | H1-1、H1-2、H2-2 | store/codec 原子回滚、重启、加密、schema/hash 测试 |
| R-HITL03 原 Run 恢复 | H2-1~H2-6、H3-1/H3-4、H4-4 | approve/reject/modify、非 DAG/DAG replan、restart、nested Agent 冒泡、一次性 grant/ledger、结果持久化与 HTTP 断线回取、pause/cancel race、unknown side effect E2E |
| R-HITL04 统一决策服务/API | H1-3、H3-1、H3-2 | 授权、decision/control/revoke 幂等与 CAS、多阶段 reviewer policy、202 异步契约、旧 API 迁移测试 |
| R-HITL05 DAG Gate | H4-1~H4-4 | 并行分支、多 Gate 映射、node CAS、增量 replan 测试 |
| R-HITL06 UI/通知 | H3-3、H3-4 | 前端交互、刷新重连、TTL/stale/冲突反馈测试 |
| R-HITL07 ResumePatch | H5-1 | 当前 run 隔离、原值/修改值审计、恢复首步读取测试 |
| R-HITL08 Feedback/晋升 | H5-2~H5-5 | feedback→Experience 幂等、共享 Candidate/Artifact、ACTIVE-only、provenance/scope、冲突、promotion/rollback 测试 |
| R-HITL09 指标/稳定性 | H0-3、H6-1~H6-4 | 基线、dashboard/指标快照、故障注入、Shadow/Canary 门槛记录 |
| R-HITL10 审计/安全 | H1-1~H1-3、H3-1、H6-2/H6-4 | tenant/reviewer 授权、存在性泄露、secret/encryption/retention/审计链测试 |

任何 requirement 未能指向实现步骤和自动化/演练证据时，不得把对应 Phase 或本文状态标为完成。测试名存在但未覆盖表中行为，也不能作为验收证据。

---

## 13. 文档同步与完成定义

每个 Phase 完成时同步：

- 本需求文档的实施状态与验收 checkbox。
- `LONG_RUNNING_TASK_*`：事件唤醒、pause/resume 和崩溃残留状态。
- `SENSITIVE_TOOL_CONTROL_*`：两套审批存储迁移状态。
- `AGENT_LOOP_UPGRADE_*`：LoopState/AgentRunState 边界。
- `DECISION_AUDIT_*`：Gate 与恢复事件审计字段。
- `AGENT_MEMORY_RAG_*`、Memory/Knowledge 文档：feedback candidate 和 promotion gate。
- `AGENT_SELF_EVOLUTION_REQUIREMENT/PLAN`：Experience source mapping、共享 Candidate/Artifact/Validation/Promotion 依赖与完成状态。
- `doc/README.md`、`doc/IMPLEMENTATION_TRACKER.md`、`doc/PROJECT_CHANGELOG.md`。
- `.env.example`、`docker-compose.yml` 和 API/OpenAPI 示例：`HITL_RISK_MODE`、数据库/加密/TTL/outbox 配置与异步响应契约。

完成定义：代码、迁移、单元/集成/前端测试、故障注入、Shadow 评测、配置模板、文档和回滚说明全部到位，且 requirement→plan→test 双向映射无缺口，才可把 Phase 标记为完成。
