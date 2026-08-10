# DocFlow EvidenceBoard 多 Agent 协作协议——执行计划

日期：2026-07-28
实施状态：核心运行时与本地自动化验证完成；正式 Shadow/Canary/Enforce 发布阶段待执行

> 2026-07-28 存储更新：现行 Compose 和 `CoordinationStore` 使用 MySQL 8.4，事件传输名为 `mysql_outbox`；旧 SQLite migration/WAL 内容仅保留为实施历史，不得用于当前部署命令。

> 对应需求：`../requirements/EVIDENCE_BOARD_COLLABORATION_REQUIREMENT.md`。  
> 计划目标：在不引入 LangGraph、AutoGen、CrewAI 等运行时依赖的前提下，将现有 Supervisor/DAG 主路径逐步迁移为 EvidenceBoard 状态机 + 事件通知驱动的动态协作路径。  
> 迁移原则：复用已有能力、先契约后运行时、先 Shadow 后切流、保留 legacy DAG 回滚路径，不把文档提案计为已实现。

> 当前边界：Phase 1~5 核心工程完成；Phase 0 的契约/角色/安全边界完成但三路径评测基线未冻结；Phase 6 的 Router/API/UI/配置接入完成但尚无正式 Shadow 样本报告；Phase 7 未开始。开发 Compose 默认 `shadow`，生产与评测默认 `disabled`。

---

## 1. 实施结论

### 1.1 目标架构

```text
                         ┌──────────────────────┐
User Request ─Router────>│  CoordinatorAgent    │
                         │ goal/progress/finish │
                         └──────────┬───────────┘
                                    │ command + aggregate CAS
                                    v
                         ┌─────────────────────────┐
                         │ EvidenceBoard           │
                         │ Run / WorkItem / Lease  │
                         │ Artifact / Review/Gate  │
                         └──────────┬──────────────┘
                                    │ committed event log
                                    v
                         ┌─────────────────────────┐
                         │ CoordinationRuntime     │
                         │ per-consumer delivery  │
                         └───────┬─────────┬───────┘
                                 │         │
              ┌──────────────────v──┐  ┌───v──────────┐
AgentRegistry─> capability router   │  │Reviewer/HITL │
health/auth    │ → Specialist claim │  │/Coordinator  │
               └────────────────────┘  └──────────────┘
```

核心控制原则：

- `EvidenceBoard` 是事实源；EventBus 是通知机制。
- Coordinator 决定“下一步需要什么结果”，不生成整张固定图。
- Specialist Agent 认领 WorkItem，发布 ArtifactRevision，不直接写最终答案。
- Reviewer 对确定版本的 ArtifactRevision 生成 ReviewDecision。
- Reviewer 只形成 review state；Coordinator 只采纳 review policy 已通过的 ArtifactRevision，并拥有 Run 的最终完成权。

### 1.2 与 LangGraph 式架构的差异

| 维度 | 图运行时 | EvidenceBoard 方案 |
|---|---|---|
| 控制中心 | 节点、边和 reducer | WorkItem、ArtifactRevision、ReviewDecision 状态 |
| 下一步 | 由预定义/动态边选择 | Coordinator 根据 ProgressLedger 和事件创建下一 WorkItem |
| 扩展 Agent | 修改图或子图 | 注册 capability + 订阅事件 |
| 依赖 | 图结构 | 固定 Artifact ID+version 的局部输入约束，不做全局拓扑调度 |
| 恢复 | 图 checkpoint | Board 状态、事件游标、lease、checkpoint |
| 框架绑定 | 通常依赖 runtime 类型 | DocFlow 自有接口和 schema |

---

## 2. 当前代码事实与复用决策

### 2.1 必须复用的能力

| 现有实现 | 已有能力 | 复用方式 |
|---|---|---|
| `agents/hitl/sqlite_store.py` | `agent_runs`、run_version、Run lease、checkpoint、物理 artifact、event log/outbox、dead-letter、tool ledger | 抽取通用 repository/CoordinationStore 接口；保留物理存储与协作领域状态的边界 |
| `agents/hitl/runtime.py` / `service.py` | 中断、恢复、Gate 和 Worker 运行语义 | 复用恢复与人工决策边界 |
| `agents/task_system.py` | TaskStatus、worker lease、heartbeat、retry、blocked/paused/dead-letter | 仅复用语义和后台执行设施；其 acquire/heartbeat 当前没有 lease_epoch fencing，不能直接充当 WorkItem 真相源 |
| `agents/agent_card.py` | AgentCard、AgentSkill、输入输出 schema、工具信息 | 扩展 capability、health、trust、permissions 和版本路由 |
| `agents/prompt_registry.py` / `core/model_registry.py` / `core/auto_router.py` | Prompt 版本、模型可用性、选择与 fallback trace | 复用治理与观测；执行时固定实际 prompt/model/policy 版本，不把热更新静默带入恢复 Run |
| `agents/context_package.py` | 授权上下文分区与来源标记 | 组装最小 WorkPacket，不传递其他 Agent 私有 scratchpad |
| `agents/orchestrator.py` | Router 接入、Agent 生命周期、Critic/Synthesis 开关和输出组装 | 新增 Collaborative 路径；保留 legacy fallback |
| `agents/critic_agent.py` | 结构化质量检查，但 disabled/异常路径当前存在 fail-open | 通过 ReviewerAdapter 输出 ReviewDecision；强制审查场景必须把 disabled/异常映射为 abstain/escalate |
| `agents/synthesis_agent.py` | 多路结果汇总 | 作为 Coordinator 的可替换 FinalizationStrategy |
| `agents/subagent.py` | 隔离执行、工具白名单、超时与 trace | 作为 SpecialistAgentExecutor 的一种执行方式 |
| `core/tool_result_store.py` / HITL ArtifactStore | 大结果引用与物理持久化内容 | 作为 ArtifactRevision 的 content_ref/storage backend，不承载 review/adoption 状态 |
| `mcp/tool_manager.py` | 工具 schema、权限、重试、熔断和审计 | Agent 工具边界保持不变 |

### 2.2 不直接复用的设计

| 当前设计 | 原因 | 处理 |
|---|---|---|
| `TaskPlan/SubTask/depends_on` 作为协作核心 | 会继续把新协议拉回 DAG | 仅用于 legacy adapter，不进入新领域模型 |
| `DAGResult/TaskResult` 作为正式产物 | 缺逻辑版本、Owner、EvidenceRef、审查/采纳状态 | 转换为 WorkItemExecution + ArtifactRevision |
| 关键词 `_collaboration_targets()` | 难做能力、健康和权限路由 | 迁移为 Registry + RoutingPolicy，保留降级路径 |
| ReviewAgent/CriticAgent 两套模糊审查语义 | 职责和结果格式重叠 | 用 ReviewDecision 统一，类是否合并后置决定 |
| SynthesisAgent 必然作为独立 Agent | 汇总不一定需要独立自治角色 | 改成可替换 FinalizationStrategy |
| Event 直接携带完整内容 | 大 Payload、隐私和重放成本高 | Event 只携带 metadata + artifact_ref |

### 2.3 存储收敛决策

不新增独立 SQLite 文件。继续使用 `DOCFLOW_DB_PATH` 指向的同一数据库，并采用以下迁移策略：

1. 复用 `agent_runs`、`agent_checkpoints`、`human_gates`、`agent_run_events`、`tool_execution_ledger`；`agent_runs.run_version/lease_epoch` 继续保护 Run 级 Coordinator 决策。
2. `agent_run_artifacts` 继续只表示物理 blob/ref 的可用性和保留期（当前代码使用 `status=active`，由 adapter 归一为 storage-ready）。新增 `agent_artifact_revisions` 表达逻辑 series/version、revision_state、review_state 和 adoption_state，并通过 `storage_artifact_id` 引用可用物理内容；这不是重复 Artifact 表，而是存储层与领域层分层。
3. 新增 `agent_run_goal_versions`、`agent_work_items`、`agent_artifact_revisions`、`agent_evidence_refs`、`agent_artifact_evidence_refs`、`agent_review_decisions`、`agent_progress_ledger` 和 `agent_event_deliveries`。
4. `agent_run_events` 继续保存 per-run 有序事件；现有全局 `processed_at/claimed_by` 保留给 legacy HITL 通知投递，新协作的多个 durable consumer group 使用 `agent_event_deliveries`，不得争抢同一个 processed 标记。
5. `agent_run_nodes` 只服务 legacy DAG；新路径不写入 node 表。
6. `agent_tasks` 与新 WorkItem 在 Phase 1 做归属决策：短期使用 Adapter，最终只能保留一个协作工作项真相源，不能长期双写状态。
7. Board snapshot 在一致性读事务中由上述关系表生成；精简事件用于通知、审计和派生投影，不宣称事件单独可重建全部 Board。

---

## 3. 状态与开关口径

### 3.1 Phase 状态

| 标记 | 含义 |
|---|---|
| ⚪ 未开始 | 只有文档或待办，代码未实施 |
| 🟡 进行中 | 已有代码，但未完成本 Phase 验收 |
| 🟢 工程完成 | 代码、测试和文档均完成，不代表生产启用 |
| 🔵 Shadow | 真实请求旁路观测，不影响用户结果或重复副作用 |
| 🟣 Canary | 小流量受控执行，可快速回滚 |
| ✅ Enforce | 发布门禁通过并成为目标范围内的默认路径 |
| ⏸️ 暂缓 | 主动推迟，不视为阻塞 |

### 3.2 初始 Feature Flags

建议新增：

```dotenv
EVIDENCE_BOARD_MODE=disabled        # disabled|shadow|canary|enforce
EVIDENCE_BOARD_CANARY_PERCENT=0
EVIDENCE_BOARD_EVENT_TRANSPORT=sqlite_outbox
EVIDENCE_BOARD_MAX_ROUNDS=12
EVIDENCE_BOARD_MAX_REPLANS=2
EVIDENCE_BOARD_WORK_ITEM_LEASE_SECONDS=120
EVIDENCE_BOARD_MAX_REWORKS=2
EVIDENCE_BOARD_FALLBACK_POLICY=pre_execution_only  # disabled|pre_execution_only|manual
EVIDENCE_BOARD_REVIEW_POLICY_PATH=config/review_policies.yaml
EVIDENCE_BOARD_RETENTION_POLICY_PATH=config/coordination_retention.yaml
```

启动校验：

- `canary` 必须配置 1~100 的比例；
- `enforce` 必须确认 schema、worker、unified run API、checkpoint 和事件 outbox 就绪；
- Shadow/Canary/Enforce 启动时 review policy 必须存在、版本化且通过 schema 校验；mandatory policy 不允许空配置或 fail-open；
- retention policy 必须区分 Event、Delivery、Evidence、逻辑 revision 和物理 blob；非终态 Run 的必要内容，以及终态 Run 中仍有 required delivery 待处理的事件均不可过期或清理；
- `pre_execution_only` 只允许在创建协作 Run 后、任何外部副作用/Human Gate 前切换；发生副作用、未知账本状态或人工等待后只能恢复原 Run 或人工处置；
- `canary` 按稳定 hash 的 tenant/user/task class 白名单分桶，不对同一请求随机切换路径；
- production 默认值保持 `disabled`，开发环境可在专项测试完成后启用 `shadow`。

---

## 4. Phase 总览

```text
Phase 0  契约、基线与决策冻结
Phase 1  CoordinationStore 与数据库迁移
Phase 2  Event Runtime、Registry 与原子 Claim
Phase 3  Specialist 执行与 Artifact 发布
Phase 4  Reviewer + Coordinator 动态协作循环
Phase 5  HITL、冲突仲裁与恢复闭环
Phase 6  Router/API/UI/Trace 集成与 Shadow
Phase 7  Canary、默认切换与 DAG 主路径退场
```

依赖关系：

```mermaid
flowchart LR
    P0[Phase 0 契约与基线] --> P1[Phase 1 Store]
    P1 --> P2[Phase 2 Event/Registry/Claim]
    P2 --> P3[Phase 3 Worker/Artifact]
    P3 --> P4[Phase 4 Review/Coordinator]
    P4 --> P5[Phase 5 HITL/Conflict/Recovery]
    P4 --> P6[Phase 6 Integration/Shadow]
    P5 --> P6
    P6 --> P7[Phase 7 Canary/Cutover]
```

该图只表达实施阶段的先后依赖，不是运行时任务 DAG；EvidenceBoard 运行时不执行拓扑排序。

### 4.1 2026-07-28 实施快照

| Phase | 工程状态 | 已验证边界 | 未关闭项 |
|---|---|---|---|
| Phase 0 | 🟡 部分完成 | 自有类型/状态机、角色注册、安全与数据边界已落地 | 三路径基线 case、评分器与正式对照报告 |
| Phase 1 | 🟢 工程完成 | 同库 additive/checksum migration、CAS、scope、事务事件、Board 查询 | 生产备份恢复演练 |
| Phase 2 | 🟢 工程完成 | per-consumer delivery、claim/ack/nack/replay/dead-letter、Registry、原子 claim 与 lease fencing | 多主机后端不在首发范围 |
| Phase 3 | 🟢 工程完成 | General/Technical Specialist、最小 WorkPacket、加密物理内容、不可变 ArtifactRevision/EvidenceRef | 正式 Shadow 数据下的权限抽样 |
| Phase 4 | 🟢 工程完成 | fail-closed ReviewDecision、固定 policy、动态创建 synthesis WorkItem、显式 adoption 与完成门禁 | 真实 Provider 质量/成本对照 |
| Phase 5 | 🟢 工程完成 | Collaboration Gate、决策物化、原 Run 恢复、取消/重试/停滞边界 | 生产密钥轮换与灾备演练 |
| Phase 6 | 🟡 集成完成 | Collaborative 路由、四级 mode、统一 API/SSE、公开前端 Board、低基数指标；Shadow 不 claim/不执行工具/不创建 Gate | 连续 Shadow 样本量、轨迹评测与签字报告 |
| Phase 7 | ⚪ 未开始 | Canary/Enforce 校验逻辑已具备 | Canary、默认切换、DAG 退场决策 |

本轮验证基线：后端全量 `1776 passed, 1 warning, 9 subtests passed`；前端 `45 passed`，lint/build 通过。三套 Compose 静态解析通过，`docflow-docflow:latest` 已重建且镜像内 migration/config smoke 通过；生产容器因本机缺少 OIDC issuer/audience/JWKS 被安全门禁阻止，未完成完整健康验收。

---

## 5. Phase 0：契约、基线与决策冻结（P0）

**目标**：先把协议、边界和评测样本固定，避免边写运行时边改变语义。

### EBC0-1：建立类型契约

建议新增：

- `agents/coordination/__init__.py`
- `agents/coordination/types.py`
- `agents/coordination/state_machine.py`
- `agents/coordination/errors.py`
- `tests/test_coordination_contracts.py`
- `tests/test_coordination_state_machine.py`

类型至少包括：

- `EvidenceBoardSnapshot`
- `RunGoal`
- `ProgressLedger`
- `WorkItem` / `WorkItemStatus`
- `ClaimLease`
- `ArtifactRevision` / `ArtifactReviewState` / `ArtifactAdoptionState` / `StorageArtifactRef`
- `EvidenceRef`
- `ReviewDecision` / `ReviewDecisionType`
- `CoordinationEvent`
- `WorkPacket`、`ProgressDecision`、`EventDeliveryStatus`
- `CoordinationError`、`StaleLeaseError`、`InvalidTransitionError`、`AuthorizationError`、`ReviewUnavailableError`

验收：

- [ ] 全部对象可稳定 JSON 序列化和反序列化。
- [ ] schema_version 和向后兼容策略明确。
- [ ] WorkItem、ArtifactRevision 和 Run 合法状态转换有参数化测试。
- [ ] WorkItem `rejected/blocked`、ReviewDecision `abstain`、Artifact review/adoption 双状态和 Run 完成条件有独立反例测试。
- [ ] 类型文件不依赖具体 LLM、数据库和 Agent 框架。

### EBC0-2：冻结当前基线

建立相同输入的对照基线，并冻结第三组 Candidate 的评测契约：

1. 单 Agent / Bounded ReAct；
2. 现有 Supervisor + DAG；
3. EvidenceBoard Shadow Candidate（Phase 0 只冻结 case、schema 和评分器，真实结果在 Phase 6 产生）。

样本至少覆盖：

- 跨文档事实核验；
- 多来源冲突分析；
- 文档生成前研究与审查；
- 信息不足需要新增调查任务；
- 审查返工；
- 需要人工授权的写操作；
- Agent 无能力或不可用；
- 简单问题不应进入多 Agent。

产出建议：

- `evaluation/multi_agent_collaboration_cases.jsonl`
- `evaluation/coordination_trajectory_metrics.py`
- `doc/analysis/EVIDENCE_BOARD_BASELINE.md`

验收：

- [ ] 每个 case 有用户目标、期望角色/能力、Artifact 类型、完成条件和禁止行为。
- [ ] Phase 0 对现有两条路径记录质量、延迟、成本、工具次数、错误和人工介入；Candidate 列保持 `not_run`，不能填模拟分数。
- [ ] 不使用计划文档中的期望值冒充运行结果。

### EBC0-3：角色矩阵

在配置中定义首批角色，不在 Prompt 中隐式约定：

| 角色 | 决策/产物 Owner | Non-goals | 最小权限 | 升级/验收 |
|---|---|---|---|---|
| Coordinator | RunGoal、ProgressDecision、FinalAdoption | 不伪造专业产物、不绕过 review policy | Board 规划/采纳写权限，无专业写工具默认权限 | stall/预算/冲突转 Gate；终止条件测试 |
| Evidence Specialist | EvidenceBundle / EvidenceRef | 不做最终业务结论 | 授权检索与只读来源 | 来源不可达/冲突时升级；引用定位与权限 eval |
| Analysis Specialist | AnalysisArtifact | 不改来源证据、不宣布 Run 完成 | 只读已授权 EvidenceRef，按任务开放工具 | 输入不足时拒绝；事实性/结构化输出 eval |
| Reviewer | ReviewDecision | 不修改被审查产物、不直接最终采纳 | 只读指定 Artifact/Evidence + review policy | abstain/escalate；规则、语义与独立性 eval |

每个 Registry entry 还必须声明 owner、版本、健康、数据范围、cost/latency/concurrency、已知限制和独立 eval scorecard。Draft/Synthesis 是否独立为 Agent 必须由上下文、权限和评测差异证明；否则作为 Coordinator 策略。

### EBC0-4：安全、数据和运行边界

在写运行时前冻结：

- tenant/user/session/workspace 绑定和 API/后台任务统一授权规则；
- public/private/secret/regulated 数据分类、Artifact/Evidence/Event/Trace retention 与删除规则；
- 不可信文档、工具结果、Artifact 和远程 Agent 输出的 prompt-injection 边界；
- read/write/destructive/unknown side-effect 分类与 approval/recovery policy；
- Run、WorkItem、模型、工具、Token、成本、时限和并发预算；
- mandatory review fail-closed、Reviewer 独立性和人工升级规则；
- 首发部署拓扑：SQLite/WAL 只承诺当前单主机、有限 worker 模型；多主机/共享文件系统不得进入 Enforce，除非 CoordinationStore 换成经分布式 lease/事务测试的后端。

Phase 0 退出条件：契约测试通过、基线 case 固定、角色矩阵和威胁/数据边界评审通过。

---

## 6. Phase 1：CoordinationStore 与数据库迁移（P0）

**目标**：在同一 SQLite 中形成可查询、可 CAS、可恢复的 EvidenceBoard 事实源。

### EBC1-1：抽象通用 Store

建议新增：

- `agents/coordination/store.py`：`CoordinationStore` Protocol/ABC
- `agents/coordination/sqlite_store.py`：SQLite 实现或对现有 HITL Store 的组合适配
- `agents/coordination/migrations.py`

禁止直接复制 `agents/hitl/sqlite_store.py`。优先方案：

1. 把 run/event/artifact 通用 CRUD 抽成内部 repository；
2. HITLService 和 CoordinationRuntime 分别组合该 repository；
3. 保留旧公开方法作为兼容 adapter；
4. 通过原 schema 数据迁移测试验证无损。

### EBC1-2：新增/扩展表

建议核心 schema（省略通用 audit/加密 envelope 字段，实施时不得省略 scope、版本与约束）：

```sql
CREATE TABLE agent_run_goal_versions (
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    goal_version INTEGER NOT NULL,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    goal_json TEXT NOT NULL,
    goal_hash TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(run_id, goal_version)
);

CREATE TABLE agent_work_items (
    work_item_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_id TEXT,
    workspace_id TEXT,
    parent_work_item_id TEXT,
    goal_version INTEGER NOT NULL,
    creation_key TEXT NOT NULL,
    goal_json TEXT NOT NULL,
    acceptance_criteria_json TEXT NOT NULL,
    required_capabilities_json TEXT NOT NULL,
    required_artifacts_json TEXT NOT NULL,
    output_schema_ref TEXT,
    side_effect_class TEXT NOT NULL,
    budget_json TEXT NOT NULL,
    deadline_at TEXT,
    status TEXT NOT NULL,
    wait_reason TEXT,
    priority INTEGER NOT NULL,
    owner_agent_id TEXT,
    owner_agent_version TEXT,
    routing_policy_version TEXT,
    registry_snapshot_hash TEXT,
    lease_epoch INTEGER NOT NULL DEFAULT 0,
    lease_expires_at TEXT,
    heartbeat_at TEXT,
    attempt INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(run_id, creation_key)
);

CREATE TABLE agent_progress_ledger (
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    ledger_version INTEGER NOT NULL,
    goal_version INTEGER NOT NULL,
    trigger_event_seq INTEGER,
    decision_key TEXT NOT NULL,
    coordinator_id TEXT NOT NULL,
    coordinator_version TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    progress_json TEXT NOT NULL,
    progress_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(run_id, ledger_version),
    UNIQUE(run_id, decision_key)
);

CREATE TABLE agent_artifact_revisions (
    artifact_id TEXT PRIMARY KEY,
    artifact_series_id TEXT NOT NULL,
    artifact_version INTEGER NOT NULL,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    work_item_id TEXT NOT NULL REFERENCES agent_work_items(work_item_id),
    storage_artifact_id TEXT NOT NULL REFERENCES agent_run_artifacts(artifact_id),
    artifact_type TEXT NOT NULL,
    owner_agent_id TEXT NOT NULL,
    owner_agent_version TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    media_type TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    review_policy_version TEXT NOT NULL,
    review_policy_hash TEXT NOT NULL,
    revision_state TEXT NOT NULL,
    review_state TEXT NOT NULL,
    adoption_state TEXT NOT NULL,
    supersedes_artifact_id TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(run_id, artifact_series_id, artifact_version)
);

CREATE TABLE agent_evidence_refs (
    evidence_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    source_type TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    locator_json TEXT NOT NULL,
    trust_level TEXT NOT NULL,
    data_classification TEXT NOT NULL,
    retrieval_trace_id TEXT,
    captured_at TEXT NOT NULL,
    expires_at TEXT
);

CREATE TABLE agent_artifact_evidence_refs (
    artifact_id TEXT NOT NULL REFERENCES agent_artifact_revisions(artifact_id),
    evidence_id TEXT NOT NULL REFERENCES agent_evidence_refs(evidence_id),
    claim_ref TEXT,
    PRIMARY KEY(artifact_id, evidence_id)
);

CREATE TABLE agent_review_decisions (
    review_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    work_item_id TEXT NOT NULL REFERENCES agent_work_items(work_item_id),
    artifact_id TEXT NOT NULL REFERENCES agent_artifact_revisions(artifact_id),
    artifact_version INTEGER NOT NULL,
    reviewer_id TEXT NOT NULL,
    reviewer_version TEXT NOT NULL,
    decision_key TEXT NOT NULL UNIQUE,
    decision TEXT NOT NULL,
    decision_json TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE agent_event_deliveries (
    event_id TEXT NOT NULL REFERENCES agent_run_events(event_id),
    consumer_group TEXT NOT NULL,
    handler_version TEXT NOT NULL,
    required INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,
    claimed_by TEXT,
    claim_epoch INTEGER NOT NULL DEFAULT 0,
    claim_expires_at TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    available_at TEXT NOT NULL,
    processed_at TEXT,
    last_error TEXT,
    dead_letter_at TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(event_id, consumer_group)
);
```

必须增加 `(tenant_id, run_id, status, priority)`、lease expiry、review/adoption、delivery claim/dead-letter 等查询索引，并为状态、版本、attempt、priority、retry_count 增加 `CHECK` 或应用层等价校验。所有按 ID 的 Store API 仍需 join `agent_runs` 校验 principal scope，不能把表内 tenant_id 当作唯一授权依据。

`agent_run_artifacts` 不新增 review/adoption 字段；只要求物理 ArtifactStore 稳定提供 storage-ready content ref、hash、size、encryption、retention 和 owner/run scope。现有 `status=active` 由 adapter 解释为 storage-ready，除非另有兼容迁移，不直接改名。ArtifactRevision/EvidenceRef 数量使用规范化关联表，不把无限数组塞入主行。

现有 `HITLArtifactStore.put_json()` 默认借用 `HITL_EVENT_RETENTION_DAYS` 计算 Artifact TTL；协作 adapter 必须传入独立 retention policy，并对非终态 Run 的必要内容做 pin/cleanup exclusion，不能让事件保留期意外删除仍被 WorkItem 或 Gate 引用的内容。

ArtifactRevision 的内容、hash、Owner、provenance、storage ref 和 EvidenceRef 绑定发布后不可变；`revision_state/review_state/adoption_state` 只是由合法事件、ReviewDecision 和 Coordinator 使用 `version` CAS 更新的投影。ReviewDecision 写入时必须在同一事务核对 `artifact_id + artifact_version`，不能接受二者不匹配。

### EBC1-3：事务边界

以下动作必须原子提交状态和事件：

- create WorkItem + `work_item_created`；
- claim/renew/release lease + 对应 event；
- publish ArtifactRevision + 固定 review policy/必需 Reviewer delivery + WorkItem submitted + `artifact_published/review_requested`；
- save immutable ReviewDecision + effective review state 流转 + `review_decided`；
- save ProgressDecision/ProgressLedger + create/cancel/reprioritize WorkItem + 对应 events；
- create RunGoal version + affected WorkItem keep/cancel/block decisions + `goal_updated`/work-item events；
- Human Gate 创建/决定 + Run/WorkItem 状态；
- Coordinator adoption + final result ref + Run succeeded + `artifact_adopted/run_completed`。

### EBC1-4：迁移与回滚

- 迁移前备份数据库并校验 checksum；
- migration 必须可重复运行并记录 component/version/checksum；
- 不得直接修改已登记的 `hitl` schema v2 文本，否则现有 `docflow_schema_migrations` 会触发 checksum drift；新增表和 `ALTER TABLE` 使用新的 `coordination` versioned migration，确需修改 HITL schema 时走显式新版本；
- 对现有表的变更只允许 additive nullable/default-safe migration，完成 backfill 与新旧二进制兼容验证后再收紧约束；
- 旧版本程序读取扩展 schema 不报错，新版本程序面对旧 schema 必须 fail startup 而不是运行到中途失败；
- 新表失败时不修改 legacy DAG 路径数据；
- 回滚仅关闭新路径，不删除已生成的 Board/ArtifactRevision/Events。

测试：

- `tests/test_coordination_sqlite_store.py`
- `tests/test_coordination_migrations.py`
- `tests/test_coordination_store_concurrency.py`
- 旧 HITL/TaskManager 回归测试

Phase 1 退出条件：schema migration、CAS、事务/Outbox、备份恢复和旧路径回归全部通过。

---

## 7. Phase 2：Event Runtime、Registry 与原子 Claim（P0）

### EBC2-1：事件运行时

建议新增：

- `agents/coordination/event_bus.py`
- `agents/coordination/runtime.py`
- `agents/coordination/handlers.py`
- `agents/coordination/outbox_worker.py`

接口建议：

```python
class EventTransport(Protocol):
    async def notify(self, run_id: str, event_seq: int) -> None: ...

class CoordinationRuntime:
    async def dispatch_pending(self) -> int: ...
    async def replay_delivery(self, run_id: str, consumer_group: str, after_seq: int) -> None: ...
    def register_handler(self, consumer_group: str, event_type: str, handler: EventHandler) -> None: ...
```

首期 transport 使用 SQLite Event Log/Outbox + `asyncio.Event/Queue` 唤醒。Queue 丢失不影响事实状态；Worker 定期扫描 `agent_event_deliveries` 补偿。每个事件在提交事务中按订阅快照创建 `(event_id, consumer_group)` delivery；delivery claim 每次递增 `claim_epoch`，ack/nack 同时校验 consumer、epoch 和 version，拒绝过期 handler 回写。新增订阅者从明确 cursor 回填，不能通过重置现有 `agent_run_events.processed_at` 抢占 legacy HITL webhook 通知。

`replay_delivery()` 只重放指定 consumer 的派生投影/通知，不把事件再次当作命令写权威 Board。handler 的 Board 写入仍需 aggregate CAS 和业务幂等键。必需 consumer dead-letter 时，Runtime 将受影响 WorkItem 置为 blocked 或创建 Recovery/Human Gate、把 capability 视图标记 degraded，并阻止 Run 成功完成；不得写入现有 `RunStatus` 中不存在的 degraded/blocked。

同库 handler 必须把 Board/Review/Progress 写入、业务幂等记录和 delivery `processed` ack 放在同一事务，并校验 claim_epoch/version；失败时整体回滚，不能先 ack 后写状态。外部副作用不能被该事务覆盖，必须先按 tool execution ledger 的 idempotency/recovery 语义执行或对账，再提交可证明的处理结果。

### EBC2-2：Agent Registry

建议新增：

- `agents/coordination/registry.py`
- `config/agent_registry.yaml`
- `tests/test_agent_registry.py`

Registry 需要组合：

- 静态 AgentCard；
- 运行时 enabled/disabled；
- health/last_seen；
- capability 和 schema；
- tool/data/workspace 权限；
- cost/latency/concurrency；
- trust tier 和独立 eval 摘要。
- owner/status/known limitations；
- 内部 Agent 固定 callable adapter；外部 Agent 才配置 endpoint/protocol/auth metadata。

首期仍可静态注册，但 Router 必须查询 Registry API，不能依赖 Prompt 内的 Agent 名称列表。

### EBC2-3：原子 Claim 与 lease

建议 API：

```python
claim = store.claim_work_item(
    work_item_id=work_item_id,
    agent_id=agent_id,
    agent_version=agent_version,
    principal=principal,
    registry_snapshot_hash=registry_snapshot_hash,
    routing_policy_version=routing_policy_version,
    expected_version=version,
    lease_seconds=lease_seconds,
)
store.heartbeat_work_item(
    work_item_id=work_item_id,
    agent_id=agent_id,
    agent_version=agent_version,
    lease_epoch=claim.lease_epoch,
)
```

测试必须覆盖：

- 20~100 个并发 claim 只有一个成功；
- lease 到期后新 Agent 可接管；
- 旧 Owner heartbeat/submit 被 fencing token 拒绝；
- Agent 权限或 capability 不匹配时不能 claim；
- Run 非 running、required Artifact 版本不可读/撤权或 Registry 快照失效时不能 claim；
- claim 后 Worker 崩溃可恢复；
- 租约续期不会越过 Run pause/cancel。
- Run Coordinator lease 与 WorkItem lease 互不替代，丢失任一 fence 的写入都被拒绝。
- lease 时间计算使用统一 UTC 时间源并监控时钟漂移；不能用各 Worker 不受控的本地时间判断所有权。

Phase 2 退出条件：事件重复投递、claim 竞争、lease 接管、dead-letter 和 Registry preflight 全部通过。

---

## 8. Phase 3：Specialist 执行与 Artifact 发布（P0）

### EBC3-1：统一 Agent Worker 接口

建议新增：

- `agents/coordination/worker.py`
- `agents/coordination/agent_adapter.py`
- `agents/coordination/artifacts.py`

```python
class SpecialistAgent(Protocol):
    agent_id: str
    capabilities: set[str]

    async def execute(self, packet: WorkPacket) -> ArtifactDraft: ...
```

`WorkPacket` 只包含：

- 固定 goal_version 的 Goal/non-goals/acceptance criteria；
- 当前 WorkItem；
- 被授权且固定版本/hash 的 ArtifactRevision/EvidenceRef；
- 最小工具集和权限快照；
- deadline/budget/attempt；
- tenant/user/session/workspace、run_id/work_item_id、Agent version、lease_epoch、Registry/路由策略版本和 trace context。

不得默认传递整个对话历史或其他 Agent 私有 scratchpad。

Specialist Worker 采用 pull/claim 循环，不由 Coordinator 点名调用：

```text
work_item_ready 通知或带抖动的周期扫描
→ 按 principal/capability/schema/permission/health/budget 查询 claimable WorkItem
→ 本地 preflight 并允许结构化 claim_declined
→ 单事务 CAS claim，取得 lease_epoch
→ heartbeat + 隔离执行
→ 发布 ArtifactRevision，或按 typed outcome requeue/block/escalate/fail
```

事件只用于降低发现延迟；通知丢失时周期扫描仍能发现 ready WorkItem。扫描必须有 capability 分片、批量上限、随机抖动和退避，避免所有 Agent 对所有任务惊群竞争；Coordinator/Registry 可以缩小候选集合，但不得绕过 claim CAS 直接赋予 Owner。

### EBC3-2：Artifact Publisher

发布顺序：

```text
validate draft schema
→ validate current lease/fencing token
→ persist/encrypt large content
→ calculate content hash
→ verify physical artifact is storage-ready
→ persist immutable content descriptor + initial lifecycle projections + pinned review_policy_version/hash
→ move WorkItem to submitted
→ append artifact_published event
→ commit transaction
```

失败时：

- 内容已存储但 ArtifactRevision 事务未提交：物理内容标为 quarantine/orphan，按 tenant/run retention 后台清理；
- 事务已提交但通知失败：Outbox 重投；
- 旧 lease：拒绝发布，保留 trace，不进入审查；
- schema/evidence 不完整：返回 typed validation error，可返工但不发布正式版本。

物理文件写入和 SQLite 不是单一 ACID 事务：storage put 必须使用确定性 idempotency key 或 content hash，数据库只引用已完成写入且可校验的 storage artifact；任何失败都不能把 storage-ready 误当成 review accepted。

### EBC3-3：现有 Agent 适配

首批适配：

- General/Technical Agent → Specialist adapter；
- 隔离 Subagent → IsolatedSpecialistExecutor；
- AgentTool → 不作为 WorkItem Worker 的默认实现，避免嵌套所有权混乱。

测试：

- `tests/test_coordination_worker.py`
- `tests/test_artifact_publisher.py`
- `tests/test_artifact_authorization.py`
- `tests/test_specialist_context_isolation.py`
- `tests/test_specialist_claim_loop.py`

Phase 3 退出条件：至少两个不同 capability 的 Agent 可认领任务并发布带 provenance 的 ArtifactRevision，且物理/逻辑状态分层明确、无跨 Run/租户读写。

---

## 9. Phase 4：Reviewer 与 Coordinator 动态协作循环（P0/P1）

### EBC4-1：ReviewerAdapter

建议新增：

- `agents/coordination/reviewer.py`
- `config/review_policies.yaml`

Reviewer 输入：

- WorkItem goal + acceptance criteria；
- Artifact 指定版本；
- EvidenceRef 可解析内容；
- Artifact 发布时固定的 policy/profile version；
- 已有冲突和已知限制。

Reviewer 输出 ReviewDecision。现有 CriticResult 通过 adapter 映射，不直接驱动 Board。

Reviewer Worker 通过 `review_requested` 的 per-consumer delivery 领取本组审查工作，读取并校验 Artifact 上固定的 review_policy_version/hash 后执行；同组重复投递依赖 `decision_key` 幂等，多个必需 Reviewer group 的决定由该固定 policy 汇总。Policy Registry 必须保留仍被非过期 Artifact 引用的不可变策略快照。配置热更新只影响此后发布的版本；已在审 Artifact 如需按新策略重审，必须创建新的 ArtifactRevision，不能原地换 policy。

规则层先执行：schema、EvidenceRef、引用可达性、权限、hash、禁止内容。LLM 只处理语义质量和复杂冲突。规则失败不能被 LLM 覆盖为通过。

ReviewerAdapter 必须显式覆盖现有 Critic 的 fail-open 边界：`critic_disabled`、规则执行异常、LLM 超时、非结构化输出和熔断均映射为 `abstain` 或 `escalate`，在 mandatory policy 下绝不能生成 accept。ReviewDecision 使用 `decision_key` 幂等并保持不可变；有效 `review_state` 由版本化 policy 汇总，`accept` 不直接写 adoption。

### EBC4-2：CoordinatorAgent

建议新增：

- `agents/coordinator_agent.py`
- `agents/coordination/progress.py`
- `agents/coordination/finalizer.py`
- `config/prompts/coordinator.yaml`

Coordinator 循环：

```text
load Board snapshot
→ assess progress using structured output
→ if complete: validate termination conditions and finalize
→ if stalled: replan/escalate/fail within limits
→ else: create/cancel/reprioritize WorkItems
→ commit ProgressLedger + events
→ wait for next relevant event
```

Coordinator Worker 在进入循环前必须以 CAS 获取现有 `agent_runs` 的 Run lease，并在长轮次中续租；每次 ProgressLedger、WorkItem 变更、目标更新、adoption 和 termination 事务都携带 `run lease_epoch + expected_run_version`。租约丢失后立即停止提交，由接管者从已提交 ledger/event cursor 恢复；LLM 计算可重复，但状态决定通过 `decision_key/creation_key` 幂等。

ProgressDecision 建议字段：

```json
{
  "decision_key": "run:run_xxx:ledger-v4:event-17",
  "expected_run_version": 8,
  "expected_ledger_version": 4,
  "trigger_event_seq": 17,
  "goal_satisfied": false,
  "forward_progress": true,
  "stalled": false,
  "unresolved_questions": [],
  "new_work_items": [],
  "cancel_work_item_ids": [],
  "final_artifacts": [{"artifact_id": "art_xxx", "artifact_version": 1}],
  "evidence_refs": [],
  "next_action": "wait",
  "reason_summary": "..."
}
```

必须限制：

- max rounds；
- max replans；
- max concurrent WorkItems；
- per-run token/cost/time budget；
- 同类失败指纹重复阈值；
- 未解决 high severity issue 时禁止 complete。

### EBC4-3：返工与收口

- `rework` 生成带 required_changes 的新 attempt；
- 不原地修改旧 Artifact；
- rework 达上限后 escalate 或 fail；
- `abstain` 有界改派 Reviewer，达到上限后创建 Human Gate；`reject` 进入 WorkItem rejected，必需任务没有替代项时 Run 不能成功；
- Finalizer 只读取 `review_state=accepted` 的候选 ArtifactRevision；
- SynthesisAgent 可作为 LLMFinalizer；失败时使用 DeterministicFinalizer；
- Coordinator 持有有效 Run lease 并选择候选版本后，在同一事务以 run/artifact version CAS 写 adoption_state、final_result_ref、Run succeeded 与 completion event；未选择的通过版本标记 pending/not_adopted，不得混入最终结果；
- 完成校验显式拒绝存在任意非终态 WorkItem、未妥善替代的 rejected/failed/cancelled 必需任务、未解决 high severity issue、Recovery Gate 或必需 delivery dead-letter 的 Run。

测试：

- `tests/test_review_decision.py`
- `tests/test_coordinator_progress_loop.py`
- `tests/test_coordination_rework.py`
- `tests/test_coordination_stall_replan.py`
- `tests/test_coordination_finalization.py`

Phase 4 退出条件：完成“动态创建任务 → claim → ArtifactRevision → review → rework/accept → final adoption”的内存模型和 SQLite 集成测试，覆盖 ReviewDecision reject/abstain、WorkItem blocked、未采纳通过版本且不依赖 DAG。

---

## 10. Phase 5：HITL、冲突仲裁与恢复闭环（P0）

### EBC5-1：复用 Human Gate

新增/扩展 GateType：

- `ARTIFACT_REVIEW`
- `AGENT_CAPABILITY_OVERRIDE`
- `EVIDENCE_CONFLICT`
- `COLLABORATION_STALL`

优先扩展上述 GateType；若为控制枚举规模而合并，至少新增一个 `COLLABORATION_REVIEW` GateType，再用受 schema 校验的 `subject_type/subject_id` 区分场景。不得复用 `TOOL_APPROVAL` 冒充协作审查，也不得另建审批系统或只靠自由文本 gate_type 分支。

为每类 Gate 定义独立 resolution allowlist 和 transition：输入/授权批准可回 READY；Artifact review 的人工决定必须物化为不可变 human ReviewDecision，再由 policy 汇总进入 REVIEWING/ACCEPTED；reject/cancel 进入对应终态；modify/replan 生成新 WorkItem 或 ArtifactRevision。禁止实现一个通用 `approve -> READY` 分支，也禁止人工审批旁路 ReviewDecision 直接改 review state。

暂停时保存：

- Run version 与相关 aggregate versions；
- ProgressLedger version；
- WorkItem/Artifact/ReviewDecision 版本；
- Coordinator round/budget；
- 待处理事件 cursor；
- 可公开 reasoning summary，不保存隐藏 CoT。

### EBC5-2：冲突仲裁

冲突类型：

- `artifact_write_conflict`
- `evidence_conflict`
- `role_disagreement`
- `tool_side_effect_conflict`
- `capability_conflict`
- `policy_conflict`
- `stale_lease_conflict`

默认规则：

- Artifact Owner 只拥有版本写入权，不天然拥有内容正确性；其他 Agent 只能提 Patch/新版本建议或 ReviewDecision，最终是否接受仍由 review policy/Coordinator 决定；
- 证据冲突复用 `KNOWLEDGE_CONFLICT_RESOLUTION_REQUIREMENT.md` 的来源、时效、版本和并列呈现规则；“更新鲜”本身不能覆盖更权威来源，无法裁决时显式保留冲突；
- 工具副作用冲突冻结写入并转人工；
- 安全策略冲突采用更严格的有效策略；
- 无明确 Owner 或证据无法裁决时转人工。

### EBC5-3：故障恢复矩阵

| 故障点 | 恢复行为 |
|---|---|
| claim 后、Agent 启动前 | lease 到期后 requeue |
| Agent 执行中崩溃 | 幂等读任务可重试；有副作用任务检查 ledger/Gate |
| Artifact 内容已写、描述未提交 | orphan cleanup |
| Artifact 与事件已提交、通知失败 | Outbox 重投 |
| ReviewDecision 重复提交 | review_id/event_key 幂等；冲突决定拒绝 |
| Coordinator 写 ProgressLedger 后崩溃 | 从 ledger version/event cursor 继续 |
| Coordinator 重复处理同一事件 | decision_key/creation_key 命中后返回既有结果，不重复创建 WorkItem |
| 一个 consumer 完成、另一个未处理 | 按 consumer-group delivery 独立恢复，不读取全局 processed_at 判定完成 |
| 人工等待期间重启 | 按 run_id/gate_id 查询并恢复原 Run |
| 外部副作用状态未知 | Recovery Gate，不自动重放 |
| Run 收到 cancel | 进入 cancelling、停止新 claim、协作式取消 Worker、撤销未消费 grant；副作用完成对账或转 Recovery Gate 后才 cancelled |

测试：

- `tests/test_coordination_hitl.py`
- `tests/test_coordination_conflicts.py`
- `tests/test_coordination_recovery.py`
- `tests/test_coordination_fault_injection.py`

Phase 5 退出条件：崩溃、重复事件、租约过期、人工暂停/恢复和未知副作用均通过自动化故障注入。

---

## 11. Phase 6：Router、API、UI、Trace 与 Shadow（P0/P1）

### EBC6-1：ExecutionRouter 集成

扩展现有 `agents.types.Strategy`，保持已公开值兼容：

```text
DIRECT_TOOL
BOUNDED_REACT
COLLABORATIVE
PLAN_AND_SOLVE        # 现有 value=planAndSolve，内部标记 legacy，不破坏 API/历史 trace
```

Router 输出增加：

- selected strategy；
- candidate strategies；
- collaboration benefit reason；
- required capabilities；
- estimated cost/latency/risk；
- fallback strategy。

`COLLABORATIVE` 失败时：

- 尚未发生外部副作用：可回退 legacy DAG 或 Bounded ReAct；
- 已发生副作用或已进入 HITL：不得启动新的独立 fallback Run，必须恢复原 Run；
- tool ledger 为 executing/unknown、存在已消费 grant 或无法证明无副作用时，一律按“已发生或未知”处理；
- fallback decision 记录原 run_id、目标路径、原因、证据和操作者/策略版本。

### EBC6-2：API 与 SSE

建议接口：

```text
GET  /agent-runs/{run_id}/board
GET  /agent-runs/{run_id}/work-items
GET  /agent-runs/{run_id}/artifacts
GET  /agent-runs/{run_id}/reviews
GET  /agent-runs/{run_id}/events
POST /agent-runs/{run_id}/control
```

SSE 事件复用统一 run event stream；前端只展示 public payload。内部 Prompt、凭证和私有 Artifact ref 不得下发。

所有端点复用服务端 principal，按 tenant/user/run 授权并限制分页、cursor、速率和 payload 大小；不存在与无权访问采用不泄露对象存在性的统一响应。SSE 断线只影响展示，不改变 Run/WorkItem 状态；cursor 必须签名并绑定 principal/run。

### EBC6-3：前端最小协作视图

复用 `TaskPanel`/`HumanGatePanel`，新增：

- 当前 Run 状态和 Coordinator 进度摘要；
- WorkItem 状态、Owner、attempt 和 lease；
- Artifact 版本、证据数和审查状态；
- 返工/人工等待原因；
- 最终采纳的 Artifact；
- 禁止展示隐藏 CoT。

### EBC6-4：Trace 与指标

新增低基数指标建议：

```text
coordination_runs_total{mode,status}
coordination_work_items_total{status,capability}
coordination_claim_conflicts_total{reason}
coordination_lease_expired_total{phase}
coordination_review_decisions_total{decision,policy}
coordination_rework_total{reason_class}
coordination_stalls_total{resolution}
coordination_event_retries_total{event_type}
coordination_dead_letters_total{event_type}
coordination_delivery_lag_seconds{consumer_group}
coordination_duration_seconds{mode}
coordination_cost_units_total{component}
```

Agent ID、run_id、work_item_id、artifact_id 不放 Prometheus label，只进入 Trace/Log。

### EBC6-5：Shadow

Shadow 行为：

- 使用真实请求生成 Route/WorkItem/ProgressDecision；
- 使用独立 shadow namespace/lease，不 claim 主路径 WorkItem、不消费 approval grant、不写主路径 Artifact/Memory/Knowledge；
- 优先复用主路径已录制且仍获授权的只读结果；新增调用只能使用 read-only allowlist 或隔离沙箱，禁止再次执行写工具；
- 不向用户返回 Shadow 结果；
- 不发送用户通知、不创建真实 Human Gate；命中写操作/审批需求时只记录 `shadow_skipped`；
- 记录“与当前路径的角色选择、任务数、完成判断、成本估算差异”；
- 对输出做脱敏和保留期控制。

Phase 6 退出条件：Shadow 连续运行达到预设样本量，未出现权限、重复副作用、状态不收敛或敏感数据泄露问题，并形成正式对比报告。

---

## 12. Phase 7：Canary、默认切换与 DAG 主路径退场（P0）

### EBC7-1：Canary 门禁

进入 Canary 前必须满足：

- R-EBC01~13 中进入 Canary 范围的 P0/P1 验收项全部通过；动态进度/停止条件（R-EBC08）和可观测性/轨迹评测（R-EBC12）不得豁免；
- 数据库备份/恢复、降级和开关演练完成；
- claim 竞争、事件重放、故障恢复和 tenant 隔离测试全部通过；
- Shadow 报告由人工签字确认；
- Runtime capability endpoint 正确报告 enabled/degraded/disabled；
- 生产密钥、Artifact retention、日志脱敏和告警就绪；
- 当前部署拓扑符合 SQLite 单主机约束；若为多主机，必须使用已通过相同一致性/故障注入套件的替代 CoordinationStore。

Canary 策略：

1. 仅白名单 tenant/user/task class；
2. 从只读文档分析任务开始；
3. 逐步扩大比例，写任务最后启用；
4. 每阶段比较单 Agent/DAG/EvidenceBoard 的质量、延迟、成本和人工介入；
5. 任一零容忍错误出现立即关闭新路径。

### EBC7-2：默认切换

默认切换仅改变复杂协作任务：

- 简单请求继续 Direct Tool/Bounded ReAct；
- `COLLABORATIVE` 只对 Shadow/Canary 已证明质量或时延收益、且成本/人工介入/安全指标通过门禁的 task class 成为默认；未证明收益的开放式复杂任务仍走现有路径；
- legacy DAG 保留一个发布周期作为 fallback；
- 新功能不再添加到 DAG 主路径；
- 后续根据调用量和回滚演练决定删除或仅保留测试工具。

### EBC7-3：文档和简历口径

切换前必须更新：

- `doc/README.md`
- `doc/ARCHITECTURE.md`
- `doc/IMPLEMENTATION_TRACKER.md`
- `doc/trackers/MA_IMPLEMENTATION_TRACKER.md`
- `doc/PROJECT_CHANGELOG.md`
- 相关 PUML/Mermaid 图
- `.env.example` 和 Compose
- `doc/EVIDENCE_BOARD_OPERATIONS_RUNBOOK.md`：启动/停机排空、迁移备份恢复、dead-letter 重放、租约接管、orphan cleanup、密钥/retention 检查、回滚和事故取证

只有代码、专项测试、Shadow 和至少 Canary 工程证据完成后，才能使用以下“已实现”描述；只有 Enforce 门禁通过后才能描述为生产默认路径：

> 设计基于 EvidenceBoard 的事件驱动协作协议，由 CoordinatorAgent 维护任务与进度账本，专业 Agent 按能力认领 WorkItem 并发布绑定来源证据的 ArtifactRevision；ReviewerAgent 返回结构化 ReviewDecision，未通过产物重新入队，通过后由 CoordinatorAgent 显式采纳指定版本。

---

## 13. 建议改动文件总表

| 文件 | 主要改动 | Phase |
|---|---|---|
| `agents/coordination/types.py` | 核心领域契约 | 0 |
| `agents/coordination/state_machine.py` | 合法流转和终止条件 | 0 |
| `agents/coordination/errors.py` | typed error | 0 |
| `agents/coordination/store.py` | Store 接口 | 1 |
| `agents/coordination/sqlite_store.py` | SQLite/CAS/事务 | 1 |
| `agents/coordination/migrations.py` | schema migration | 1 |
| `agents/coordination/event_bus.py` | transport 接口和进程内唤醒 | 2 |
| `agents/coordination/outbox_worker.py` | per-consumer delivery claim/retry/dead-letter | 2 |
| `agents/coordination/registry.py` | 能力、健康和权限路由 | 2 |
| `config/agent_registry.yaml` | Agent registry 数据 | 2 |
| `agents/coordination/worker.py` | WorkPacket 与 Worker | 3 |
| `agents/coordination/artifacts.py` | 物理 storage ref 与逻辑 ArtifactRevision 验证/发布 | 3 |
| `agents/coordination/reviewer.py` | ReviewDecision adapter | 4 |
| `agents/coordinator_agent.py` | 动态 Coordinator loop | 4 |
| `agents/coordination/progress.py` | ProgressLedger 与 stall | 4 |
| `agents/coordination/finalizer.py` | Synthesis/确定性收口策略 | 4 |
| `agents/coordination/authorization.py` | principal/scope、Registry 与 Artifact/Evidence 授权 | 0/2/3/6 |
| `config/prompts/coordinator.yaml` | Coordinator 版本化 Prompt | 4 |
| `config/review_policies.yaml` | 规则 + LLM review policy | 4 |
| `agents/hitl/*` | 抽取通用存储、扩展 Gate | 1/5 |
| `agents/orchestrator.py` | 新 Collaborative 路径与 legacy fallback | 6 |
| `agents/execution_router.py` | 新策略和路由理由 | 6 |
| `api/main.py` / routes | Board API、SSE 和 capability | 6 |
| `frontend/src/components/*` | WorkItem/Artifact/Review 可视化 | 6 |
| `monitor/*` | 指标与告警 | 6 |
| `evaluation/*` | 协作轨迹评测 | 0/6/7 |
| `doc/EVIDENCE_BOARD_OPERATIONS_RUNBOOK.md` | 部署、排空、恢复、投递重放、清理、告警与回滚操作 | 6/7 |

文件名可在实施时小幅调整，但不得改变领域边界或再次产生平行状态源。

---

## 14. 测试矩阵

### 14.1 单元测试

- schema 序列化与版本兼容；
- WorkItem/Artifact/Run 状态转换；
- WorkItem rejected/blocked、ReviewDecision abstain 与 review/adoption 双状态；
- Router capability 匹配；
- ReviewDecision 映射；
- stall/termination 规则；
- Artifact evidence/provenance 校验；
- 权限和 tenant boundary。

### 14.2 并发与一致性测试

- 并发 claim；
- heartbeat 与 lease expiry race；
- stale fencing token；
- Artifact 版本竞争；
- Coordinator Run lease 接管、重复进度决策和 stale Coordinator 提交；
- 重复 ReviewDecision；
- review policy 热更新不改变已在审 Artifact 的所需 Reviewer 和汇总结果；
- Event claim/retry/dead-letter；
- 过期 delivery claim epoch 的 ack/nack 被拒绝；
- 多 consumer delivery 独立完成/重放；
- pause/cancel 与 Worker 提交竞争。
- RunGoal 更新与旧 goal_version Worker publish 竞争。

### 14.3 集成测试

- 两个 Specialist 并行产生 Artifact；
- Reviewer rework 后新版本通过；
- Reviewer disabled/异常/非法输出 fail closed，持续 abstain 有界升级；
- Coordinator 动态新增验证任务；
- review accepted 但未 adopted 的版本不进入最终结果；
- proposed/blocked/recovery/dead-letter 未解决时 Run 不能 succeeded；
- Agent 不可用时 fallback/block；
- Human Gate 跨重启恢复；
- Synthesis 失败后安全降级；
- legacy DAG fallback；
- 未知副作用后禁止自动 fallback；
- SSE 断开后 cursor 重放。

### 14.4 故障注入

- 每个事务边界前后强制崩溃；
- EventBus 不可用；
- 数据库 busy/timeout；
- SQLite 单主机多 worker contention、时钟漂移和非支持多主机启动拒绝；
- Artifact storage 写入失败；
- LLM 超时/非结构化输出；
- Agent 中途失联；
- Reviewer 持续 abstain；
- Coordinator 重复创建等价 WorkItem。
- 已登记 HITL migration checksum 不漂移；旧 schema fail-fast、additive migration/backfill/回滚可重复。

### 14.5 评测与安全

- 路由准确性；
- Agent 选择与能力匹配；
- 证据覆盖和引用正确性；
- 协作成功率、首次审查通过率、重规划恢复率；
- 并行加速比和成本增量；
- Prompt injection 跨 Agent 传播；
- 越权 claim、Artifact 泄漏和副作用重复；
- Shadow 不 claim 主路径、不消费授权、不写 Artifact/Memory/Knowledge、不发通知；
- Event/Evidence/Artifact/Trace 的跨 tenant ID 猜测、分页和 cursor 越权；
- 无限讨论/返工/重规划上限。

---

## 15. 推荐提交边界

每个提交都应保持可回滚、测试可运行：

1. `docs: define evidence board collaboration protocol`
2. `feat: add coordination contracts and state machines`
3. `feat: add coordination sqlite store and migrations`
4. `feat: add event runtime registry and work item leasing`
5. `feat: add specialist artifact publication`
6. `feat: add reviewer decision and coordinator loop`
7. `feat: integrate coordination hitl and recovery`
8. `feat: add collaborative routing api and shadow mode`
9. `feat: enable evidence board canary`
10. `docs: switch multi-agent architecture from dag to evidence board`

每次代码提交执行：

```text
实现
→ 专项测试
→ 受影响回归
→ 数据/迁移校验
→ 文档与 Changelog 同步
→ 独立代码审查
→ 明确提交
```

---

## 16. 回滚策略

| 阶段 | 回滚方式 |
|---|---|
| Phase 0 | 仅文档/测试，不影响运行时 |
| Phase 1 | 关闭 feature flag；保留新增表，不做破坏性 down migration |
| Phase 2-5 | 停止 Coordination Worker；Outbox/Board 保留供诊断；legacy 路径继续服务 |
| Shadow | 关闭旁路，不影响用户结果 |
| Canary | `EVIDENCE_BOARD_MODE=disabled` 或路由白名单清空；未完成 Run 按原 run_id 安全结束/人工处理 |
| Enforce | 恢复 legacy route 前先确认没有已执行副作用或等待人工 Run 被重复启动 |

禁止通过删除 Board 数据实现回滚。回滚后仍需保留事件、Artifact、ReviewDecision 和人工决策以供审计。

---

## 17. 完成定义

该计划只有在以下条件全部满足后才可标记完成：

- [ ] R-EBC01~13 所有 P0/P1 验收项关闭；
- [x] 新路径不依赖 DAGExecutor 即可完成端到端复杂任务；
- [x] Agent 可按 capability 原子 claim、续租、结构化拒绝认领和安全交接 WorkItem；候选拒绝不与业务审查的 WorkItem rejected 混用；
- [x] 正式结果全部通过版本化 ArtifactRevision 流转，物理 storage、review state 和 adoption state 不混用；
- [x] Reviewer rework/escalate/accept/reject/abstain 状态可恢复，mandatory review 不存在 fail-open；
- [x] Coordinator 动态新增任务、检测停滞并有界结束；
- [x] Run 完成门禁覆盖 blocked/proposed/rejected/failed、Recovery Gate 和必需 delivery dead-letter；
- [x] 重启、重复事件、多 consumer delivery 和未知副作用故障注入通过；
- [ ] Shadow 和 Canary 报告满足发布门禁；
- [ ] 生产默认路径、capability endpoint、配置和文档一致；
- [x] legacy DAG 不再承担新多 Agent 功能，保留或移除决策有记录；
- [ ] 简历和 README 的实现描述有代码、测试和运行证据支持。

---

## 18. 当前实施声明

截至 2026-07-28：

- `agents/coordination/`、`CoordinatorAgent`、同库 migration、Collaborative 路由、统一 API/SSE、前端 EvidenceBoard 投影和配置均已实现；
- Specialist 按 capability pull/claim，Artifact/Review/Progress/HITL 通过权威 Board 与类型化事件流转；Coordinator 根据已接受的 specialist artifacts 动态创建 synthesis WorkItem，不预生成全局 DAG；
- 后端全量 `1776 passed, 1 warning, 9 subtests passed`；前端全量 `45 passed`，lint 与 production build 通过；
- 开发 Compose 默认 `shadow`，但当前 Shadow 只生成独立计划/WorkItem，不 claim、不调用工具、不创建 Artifact/Gate、不影响主结果；生产与评测 Compose 默认 `disabled`；
- 尚未完成 Phase 0 三路径正式基线、Phase 6 持续 Shadow 报告与 Phase 7 Canary/Enforce，因此本计划整体仍不可标记完成；
- legacy Supervisor/DAG 保留为迁移期 fallback，新增 EvidenceBoard 能力不再以 DAG 节点/边表达。
