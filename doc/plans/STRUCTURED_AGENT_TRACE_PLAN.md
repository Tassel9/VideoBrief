# DocFlow Agent 结构化 Trace 统一升级 — 实施计划

日期：2026-07-14　|　**文档状态：需求与计划已定稿，代码未实施**

> 2026-07-28 基线更新：未来 Trace migration 的目标库为 MySQL 8.4；旧 SQLite 备份/attach/WAL 步骤需要重新设计，不能直接执行。

需求基线：[STRUCTURED_AGENT_TRACE_REQUIREMENT.md](../requirements/STRUCTURED_AGENT_TRACE_REQUIREMENT.md)

> 本计划采用旧 Trace 存储直接替换路线。允许在开发环境、测试环境和数据库副本验证新实现，但正式生产发布不长期双写。
>
> 原始 `reasoning`/CoT 不持久化、不迁移、不通过 API/SSE 返回。运行时只生成结构化 `DecisionSummary`，优先复用既有结构化信号，不新增摘要专用 LLM 调用。

---

## 1. 已冻结决策

| 决策项 | 结论 |
|---|---|
| 统一模型 | `TraceRun / TraceStep / TraceEvent`，`trace_events` 为 append-only 事实源 |
| 标识基数 | `trace_id` 与稳定 `run_id` 一对一；同 Trace 子 Agent 用 `parent_step_id`，独立子任务才新建 Trace 并用 `parent_trace_id` |
| 旧存储路线 | 迁移并删除旧 Trace 表，不在生产环境长期双写 |
| 业务状态表 | `agent_tasks`、`agent_runs` 及 checkpoint/gate/ledger 等继续承担调度、恢复、审批和副作用幂等，并关联 `trace_id` |
| 推理内容 | 不保存或返回 reasoning/CoT，只保存结构化决策摘要 |
| 历史 reasoning | 不迁移；无法还原摘要时标记 `legacy_summary_unavailable` |
| 用量与成本 | 每次模型调用记录 Token、模型/价格版本和微美元成本；未知值为 `null` |
| 接口兼容 | 旧 Trace/HITL events 接口保留一个发布版本的只读投影 |
| 前端进度 | 使用安全的 `trace_event` 与 `progress`；停止 `thinking_delta` |
| 完整性等级 | Level 1 SHA-256 链；高风险/受监管生产启用 Level 2 HMAC + 主库外链头锚点 |
| 保留治理 | Run 创建时绑定 retention/legal hold；热温冷归档与合规导出改为消费统一 Trace |
| 切换与回滚 | 切换前 SQLite 备份，数据库副本 dry-run；失败时回退代码并恢复备份 |
| 外部备份 | 默认保留 30 天 |

---

## 2. 目标架构

```text
Router / Model / ReAct / Tool / Guardrail / Approval / HITL / Long Task
                              │
                              ▼
                TraceService + DecisionSummaryBuilder
                              │
                   ┌──────────┴──────────┐
                   ▼                     ▼
          append-only trace_events   protected result store
                   │
          ┌────────┼────────┐
          ▼        ▼        ▼
     trace_runs trace_steps trace_event_deliveries
          │        │        │
          └────────┴────────┘
                   │
          Public View / Audit View
                   │
           API / SSE / Compatibility Projection
```

建议实现组件：

- `TraceService`：创建 Run/Step、追加事件、推进状态、聚合成本和执行 fail-open/fail-closed 策略。
- `TraceStore`：事务、Trace 级 `event_seq` 分配、幂等、投影更新、哈希链和查询；`trace_runs` 以 `trace_id` 为主键并唯一约束 `run_id`。
- `DecisionSummaryBuilder`：从路由、证据、策略、工具选择和运行时状态生成固定结构摘要。
- `TraceRedactor`：字段白名单、密钥/路径/个人信息脱敏、长度限制和结果外置。
- `TraceViewProjector`：构造 Public/Audit 视图、完整性结果及旧接口兼容投影。
- `TraceMigration`：旧表发现、dry-run、迁移、校验、删除和回滚报告。

### 2.1 表职责

| 表 | 职责 | 写入策略 |
|---|---|---|
| `trace_runs` | 一次端到端执行的查询投影；`trace_id/run_id` 一对一 | 以 `trace_id` 为主键、`run_id` 唯一，由同一事件事务更新 |
| `trace_steps` | 步骤层级、当前状态与摘要投影 | 由同一事件事务更新 |
| `trace_events` | 不可变执行事实、序列和哈希链 | 仅追加，禁止更新和删除 |
| `trace_event_deliveries` | durable webhook/订阅/外部链头锚点投递状态 | `(event_id, consumer_id, channel)` 唯一，独立重试；浏览器 SSE 只用游标，不逐客户端建行 |
| `agent_tasks` / `agent_runs` | 调度、恢复、租约和 HITL 业务状态 | task 使用稳定 `trace_id`，run 使用非空 `trace_id`；不保存 Trace 原文 |

### 2.2 当前仓库边界

- `storage/document_store.py` 当前创建 `react_tool_traces` 和 `decision_records`，其中 `steps_json` 可包含 reasoning。
- `mcp/action_audit.py` 当前创建 `action_audit_logs`，没有可靠 `tenant_id`。
- `agents/task_system.py` 当前的 `agent_tasks.trace_ids` 是 JSON 列表，`agent_task_steps` 同时保存恢复状态、`thought`、参数和原始结果。
- `agents/hitl/sqlite_store.py` 当前的 `agent_run_events` 同时承担事件与 outbox，序列作用域是 `run_id`；`agent_runs` 还没有 `trace_id`。
- `agents/cost_tracker.py` 当前使用进程内静态 `MODEL_PRICES`，未知模型套默认价格、缺失 Token 退化为 `0`；这不满足价格版本与 `null` 缺失值要求，必须替换而不是直接复用。
- `api/main.py` 当前公开 `/react/traces`、`/audit/records`、`/audit/verify-chain`，其中 `/react/traces` 未接入用户鉴权；`api/hitl_routes.py` 公开 `/agent-runs/{run_id}/events`。
- 上述组件默认共享 `DOCFLOW_DB_PATH`，因此单库迁移可行；部署时若发现多库，必须先汇集到一致性副本，不能假定跨库事务。
- `agent_checkpoints`、`agent_run_nodes`、`agent_run_artifacts`、`human_gates`、`approval_grants`、`agent_run_control_requests`、`tool_execution_ledger`、`human_feedback_events` 不是待删除 Trace 表，必须保留。

---

## 3. 分阶段实施

## Phase 0：冻结 Schema、事件与隐私边界

### 工作项

1. 冻结 Run、Step、Event、DecisionSummary、UsageCost 的字段及版本号。
2. 冻结 `trace_id/run_id/parent_trace_id/parent_step_id` 基数、主外键、固定状态集合、合法状态转换和事件类型目录。
3. 为每类事件定义 Public/Audit Payload Schema、字段长度和引用规则。
4. 明确高风险/不可逆操作的 fail-closed 清单及普通只读请求的 fail-open 标记。
5. 同步修订旧审计、长任务和 reasoning streaming 文档，在顶部标明后续约束关系。
6. 建立字段级迁移白名单、reasoning/原文 denylist、状态映射、tenant 解析/隔离、确定性排序和 `legacy_summary_unavailable` 规则。
7. 冻结精确 drop/retain 清单：删除四张纯 Trace/事件表；保留业务、安全和副作用 ledger；`agent_task_steps` 重建为最小恢复投影或由新模型完全替代。
8. 冻结 Level 1/Level 2 完整性语义、JSON 规范化版本、HMAC 密钥轮换和主库外链头锚点协议。
9. 冻结 retention/legal hold、结果引用过期和兼容接口 Sunset 日期。
10. 准备包含全部旧表、重复记录、缺失 usage、缺失 tenant、时间冲突、未知状态和历史 reasoning 的 SQLite fixture。

### 退出条件

- Schema、状态机、事件目录、脱敏规则和迁移映射通过评审并版本化。
- 文档中不存在将“完整记录 CoT”作为未来要求的冲突表述。
- fixture 能证明历史 reasoning 在迁移输出、日志和报告中均不会泄露。
- 主键基数、状态映射、drop/retain 清单和历史 tenant 隔离策略没有未决项。

## Phase 1：建立统一存储与事件服务

### 工作项

1. 建立 `trace_runs`、`trace_steps`、`trace_events`、`trace_event_deliveries`。
2. TraceStore 连接强制 `PRAGMA foreign_keys=ON`、busy timeout；使用 `BEGIN IMMEDIATE` 实现单 Trace 内严格递增的事务性 `event_seq` 和幂等 `event_key`。
3. 实现版本化规范化 Payload 哈希、genesis、`prev_event_hash`、Level 1/2 校验和可选 HMAC/密钥版本。
4. 实现事件追加、Run/Step 投影及已配置 durable consumer 初始 delivery 的同事务提交。
5. 实现固定状态机、终态保护、父子步骤和并行分支约束。
6. 实现 UsageCost 聚合，明确 cached/reasoning Token 的包含关系，确保未知值为 `null` 且幂等重放不重复计数。
7. 实现 TraceRedactor、结果摘要与受控 `result_ref`。
8. 为 `agent_runs` 增加非空且唯一的 `trace_id` 并移除旧 `next_event_seq` 职责；将 `agent_tasks.trace_ids` 迁为一个稳定任务级 `trace_id`，步骤重试和 HITL 恢复沿用同一 `run_id`。
9. 实现 delivery 的多 consumer/channel 唯一约束、重试和 dead-letter，并接入主库外链头锚点 consumer。
10. 实现 Run 级 retention/legal hold 和结果引用授权/过期状态。
11. 增加 `TRACE_INTEGRITY_LEVEL`、`TRACE_HMAC_KEY_ID`、secret-only HMAC key、`TRACE_EVENT_MAX_BYTES`、默认 retention 和外部锚点配置；Level 2 缺少密钥/锚点时生产拒绝启动。

### 退出条件

- Schema、状态转换、并发序列、父子关系、幂等和哈希链单元测试通过。
- append-only 约束能拒绝已提交事件的更新和删除。
- 高风险写入失败能够在执行动作前阻断；只读 fail-open 能返回 `trace_unavailable=true`。
- `trace_runs` 基数、delivery 隔离、retention 和 Level 2 外部锚点测试通过。

> Phase 1 只建立新底座和测试能力，不代表生产开始双写。开发或测试环境可以通过专用开关仅运行新链路。

## Phase 2：接入全部运行链路

### 工作项

1. Router 接入 `route.decided` 和结构化候选/选择信息。
2. 所有模型调用接入 started/completed/failed 事件、版本、usage 和价格版本；成本优先采用 provider 账单值，否则使用版本化本地价格目录估算并标记 `estimated`。
3. ReAct 接入 Step、Tool、Observation、Retry、Recovery 与终止事件。
4. 工具执行层接入参数摘要、结果引用、耗时、错误分类和重试次数。
5. Guardrail、Action Audit 与审批链接入策略判定、阻断和审批事件。
6. HITL 接入 paused/requested/decided/resumed 事件；durable 通知走 delivery，浏览器 SSE 直接按事件游标读取。
7. 长任务接入任务步骤、租约恢复、取消和部分成功事件；将 `agent_task_steps` 的原文 Trace 字段迁出，恢复所需最小状态、`execution_input_ref` 与参数哈希保留为业务投影。
8. Direct 与并行 Agent 链路接入统一 Trace，并传递父子步骤和 Agent 身份。
9. 使用 `DecisionSummaryBuilder` 从既有结构化信号生成摘要，不新增 LLM 调用。
10. 删除或禁用运行时对原始 reasoning 的存储、日志、缓存和 Trace 传递；不得把现有 `decision_reason/thought` 直接改名为摘要。
11. 保留 `tool_execution_ledger` 的副作用幂等职责，并实现“副作用完成、结果事件失败”时独立 `audit_state=audit_incomplete` 的对账与后续高风险阻断。
12. 同步响应 fail-open 时返回 body 标记和 `X-Trace-Status`；durable 任务在业务状态记录 `trace_status` 并发出低敏告警。
13. 对 durable 任务/HITL，把 `agent_tasks/agent_runs` 状态变化与对应 Trace Event 放入同一 SQLite 事务；保持业务状态与执行历史各自职责，不允许跨连接先后写造成半状态。

### 退出条件

- Direct、ReAct、并行 Agent、工具重试、模型 fallback、HITL 和长任务恢复端到端测试通过。
- 每个终止路径均产生明确终止事件和固定终态。
- 新链路不再依赖 `decision_records`、`react_tool_traces`、`action_audit_logs` 等旧表写入。
- 数据库、日志和缓存的敏感扫描未发现 reasoning/CoT、密钥、本机路径或未截断大结果。
- 长任务恢复、HITL 审批和外部副作用幂等未因 Trace 存储替换而退化。

## Phase 3：迁移工具、dry-run 与数据校验

### 工作项

1. 实现只读发现和 dry-run，输出表规模、映射数量、丢弃字段类型、预计耗时和空间需求。
2. 转换前验证旧 DecisionRecord 哈希链及已存在的签名、旧事件唯一序列与外键；失败源行进入隔离报告，未解释差异阻断切换。
3. 使用 `legacy:<source_table>:<primary_key>` 生成稳定 source key；派生事件使用 `:<event_type>:<ordinal>` 后缀生成确定性幂等键。
4. 解析 `trace_id/run_id/task_id`：无冲突时复用旧 ID；多 ID 合并、缺失或冲突时使用固定 namespace 的确定性 UUID，并保留来源别名供兼容投影解析。
5. 解析 `tenant_id`；缺少可靠 tenant 的源行只进入临时隔离表和加密迁移报告，不进入新 Trace。事务完成前删除临时表，报告按备份保留期销毁。
6. 按字段白名单生成 Run、Step 和 Event；历史 `reasoning/reasoning_content/thought/decision_reason` 直接丢弃，旧 JSON/参数/结果不得整段复制。
7. 无法从旧结构化字段形成摘要的事件标记 `legacy_summary_unavailable=true`。
8. 对多表重复事实执行确定性去重，保留来源表、旧主键和旧内容哈希，不保留原文。
9. 按 `normalized_occurred_at, source_priority, source_primary_key, derived_event_ordinal` 重建 `event_seq`、父子关系、Run/Step 投影和哈希链；source priority 版本化，推断顺序显式标记。
10. 应用版本化旧状态映射；无法可靠判断结果的记录使用 `partial + legacy_status`，不猜测成功。
11. 将 `agent_run_events` 的不可变事件与可变投递列分别迁到 events/deliveries；现有 run 级序列仅作为来源顺序，新序列按 trace 级重建。
12. 校验源记录数与迁移/丢弃/隔离计数守恒、主键/外键、顺序、哈希链、成本汇总和抽样语义 Diff，并要求 `PRAGMA foreign_key_check` 无结果。
13. 实现迁移失败注入，验证事务回滚后旧库完全可用。
14. 在生产数据库副本完成 dry-run、正式模拟迁移、WAL 一致性备份和恢复演练。

### 迁移映射

| 旧数据源 | 新目标 | 去重与保留规则 |
|---|---|---|
| `decision_records` | `trace_runs`、决策 Step/Event | 只解析白名单结构字段；`steps_json.reasoning` 与原始 final output 不直拷 |
| `react_tool_traces` | 工具 Step、Tool/Observation Event | 作为工具执行事实优先来源；thought/reasoning/decision_reason 丢弃，参数/结果重脱敏 |
| `action_audit_logs` | Guardrail/Approval/Execution Event | 保留风险、策略和审批语义；params/result/error 重脱敏，不与工具事实误合并 |
| `agent_task_steps` | 长任务 Step/Event + 最小业务投影 | 状态、参数哈希、受控 execution input ref、重试和恢复事实保留；thought/原始参数/结果/Observation 删除 |
| `agent_run_events` | HITL Event/Delivery | payload 重脱敏；事件和 outbox 字段拆分，`agent_runs` 继续保留 |
| usage/cost 记录 | Model Event/Step/Run 聚合 | 仅在关联可靠时迁移，否则置 `null/unavailable` |

### 精确删除与保留清单

- **事务内删除**：`decision_records`、`react_tool_traces`、`action_audit_logs`、`agent_run_events`。
- **保留并升级关联**：`agent_tasks`、`agent_runs`；前者使用稳定任务级 `trace_id`，后者使用非空唯一 `trace_id` 并移除 `next_event_seq` 的事件序列职责。
- **重建或替代**：`agent_task_steps`。只有在所有恢复/幂等读路径已切到最小业务投影或新存储后，才删除旧表/旧列。
- **明确保留**：`agent_checkpoints`、`agent_run_nodes`、`agent_run_artifacts`、`human_gates`、`approval_grants`、`agent_run_control_requests`、`tool_execution_ledger`、`human_feedback_events`。

### 退出条件

- 全量 fixture 的 dry-run、迁移、重复执行、失败回滚和旧表删除测试通过。
- 数据库副本的迁移报告无未解释差异，恢复演练满足发布窗口要求。
- 报告中不打印原始 Payload、reasoning、凭证或本机路径。
- tenant 隔离源行、状态推断记录和丢弃字段都有独立计数及人工抽样结果；临时隔离表已删除，加密报告已登记销毁日期。

## Phase 4：统一查询 API 与兼容投影

### 工作项

1. 新增 `GET /traces`，支持租户、用户、任务、运行、Agent、状态、类型和时间过滤。
2. 新增 `GET /traces/{trace_id}`，返回授权后的 TraceRun 与 Step 摘要。
3. 新增 `GET /traces/{trace_id}/events`，支持 `after_seq`、`limit` 和 Public/Audit 视图。
4. `GET /traces` 使用绑定租户、过滤条件和排序键的签名游标；事件继续使用 Trace 级 `after_seq`。
5. 新增独立 `TRACE_CURSOR_SIGNING_KEY`；生产缺失时拒绝启动 Trace 查询服务，游标设置有效期且不复用事件 HMAC 密钥。
6. 对查询先执行租户和对象授权，再执行视图投影与字段脱敏；未授权 `view=audit` 返回 403，不静默降级。
7. 将 `GET /react/traces`、`GET /audit/records`、`GET /audit/verify-chain`、`GET /agent-runs/{run_id}/events` 改为统一 Trace 的只读兼容投影。
8. 为当前未鉴权的 `/react/traces` 增加 `require_user`、租户与对象授权；无可靠 tenant 的历史源行不进入新 Trace，普通接口不可见，管理员仅能查看加密迁移报告中的最小元数据。
9. 旧接口返回 `Deprecation`、`Sunset` 和新接口迁移链接，并仅保留一个发布版本；审计 PUT/DELETE 拒绝端点不改成写入口。
10. 保留旧 GET 的查询参数、状态码和响应 envelope；reasoning/原文字段固定为 `null` 或省略。HITL SSE 继续支持 `Last-Event-ID/after_seq`，按新序列恢复并接受过滤后的序号间隙。
11. `verify-chain` 使用新完整性验证器并返回 integrity level、验证范围、可信锚点和结果；区间参数按 Trace 完成顺序返回 `per_trace_aggregate`，不冒充旧跨记录链。
12. 保证 Public 视图不暴露审计专用字段，Audit 视图也不返回 reasoning/CoT；结果引用仍需单独授权。

### 退出条件

- API、租户隔离、对象授权、分页稳定性和视图差异测试通过。
- 旧接口兼容测试和弃用响应头测试通过。
- `/react/traces` 的历史鉴权缺口已关闭，完整性接口不再依赖已删除的 DecisionRecord 链。

## Phase 5：前端安全进度与 reasoning 字段退场

### 工作项

1. SSE 统一发送安全的 `trace_event` 和 `progress` 两类事件，只包含阶段、动作和结果摘要。
2. 前端按 Run/Step/Event 展示当前阶段、父子步骤、工具动作、结果摘要、重试、HITL 和终止状态。
3. 停止发送 `thinking_delta`，并删除前端对原始思维链增量的解析与缓存。
4. `reasoning_content` 在一个发布版本内固定为 `null`，下一版本从后端 Schema、前端类型和兼容逻辑中删除。
5. 对历史客户端补充迁移说明，明确 `trace_event` 与 `progress` 不是 CoT 的替代输出。
6. 验证 Direct、ReAct、并行 Agent、HITL 和长任务的进度展示一致性。

### 退出条件

- API、SSE、数据库、日志和浏览器缓存的扫描均未发现原始 reasoning/CoT。
- 前端进度在 Direct、ReAct、HITL 和长任务中一致可用。
- `thinking_delta` 停发测试和 `reasoning_content=null` 兼容测试通过。

---

## 4. 生产原子切换与回滚

### 发布前

1. 冻结写入窗口并确认所有实例版本一致。
2. 停止应用写入并完成 `PRAGMA wal_checkpoint(FULL)`；使用 SQLite Backup API、`VACUUM INTO` 或等价一致性方式创建带时间戳的加密外部备份，禁止只复制主 `.sqlite3` 文件而遗漏 WAL。
3. 再次在最新数据库副本执行 dry-run，确认空间、耗时和校验结果。
4. 对备份执行 `PRAGMA integrity_check`、文件校验和和真实恢复演练；确认回滚包、旧代码镜像、备份位置和恢复命令已登记。

### 正式切换

1. 在单一迁移事务中创建/确认新表、迁移数据、升级业务表关联、执行强校验，并按精确清单删除/重建旧 Trace 表。
2. 部署只写统一 Trace 的代码，不启用生产双写。
3. 启动服务并执行 smoke test：Direct、ReAct、只读 fail-open、高风险 fail-closed、HITL 和 Trace 查询。
4. 监控事件写入失败、序列冲突、投影延迟、durable delivery、SSE 游标恢复、Token/成本差异和权限拒绝率。

### 回滚

- 迁移事务内失败：数据库自动回滚，继续运行旧版本。
- 事务成功但新版本不可用：停止服务，回退代码并恢复切换前 SQLite 备份。
- 不以恢复旧表的反向迁移代替已演练的备份恢复。
- 备份可能含历史 reasoning，必须单独加密、最小授权且不得作为分析数据源；默认保留 30 天，兼容版本稳定且审计确认后按治理流程销毁。

### 退出条件

- 新存储连续运行通过观察期，且无旧 Trace 表写入；业务/安全表恢复、审批和 ledger 路径正常。
- 事件完整性、租户隔离、SSE 进度和成本聚合指标正常。
- 一个发布版本后删除旧 API 投影和 `reasoning_content` 兼容字段。
- 文档状态更新为“已实施”，并附迁移报告、测试证据和备份销毁日期。

---

## 5. 代码改造面清单

以下是实施阶段的预期触点，具体文件名可在编码前按现有模块边界调整：

| 改造面 | 主要工作 |
|---|---|
| Trace 领域模型 | 新建 `agents/trace_models.py`：Run/Step/Event/Delivery/DecisionSummary/UsageCost、状态与事件枚举 |
| SQLite 存储 | 新建 `storage/trace_store.py`：新表、索引、事件事务、Trace 级序列、哈希/HMAC、投影和 delivery |
| 统一服务 | 新建 `agents/trace_service.py`：写入策略、DecisionSummaryBuilder、Redactor、Public/Audit projector 和完整性验证 |
| Router/Agent 执行器 | 修改 `agents/base.py`、`agents/orchestrator.py`、`agents/react_executor.py`：传递统一标识并写入完整 Agentic Loop |
| 模型网关与计价 | 修改 `core/llm_client.py`、`agents/output_budget.py`、`agents/cost_tracker.py`，新建 `core/model_pricing.py` 与 `config/model_pricing.yaml`：移除未知模型默认价/缺失 usage 置零，统一包含关系、版本化价格和微美元成本 |
| 工具执行与结果存储 | 修改 `mcp/tool_manager.py`、`core/tool_result_store.py`：摘要、受控引用、重试、错误、权限和长结果外置 |
| Guardrail/Action Audit | 修改 `agents/pre_execution_pipeline.py`、`mcp/action_audit.py`：写统一事件，保留 ledger 幂等，不再维护独立 Trace 事实表 |
| HITL/长任务 | 修改 `agents/task_system.py`、`agents/hitl/sqlite_store.py`：业务状态关联 `trace_id`，事件/outbox 拆分，步骤原文迁出 |
| API/SSE | 修改 `api/main.py`、`api/hitl_routes.py`：新查询、Public/Audit 投影、四个兼容 GET 接口、鉴权和安全进度事件 |
| 前端 | 修改 `frontend/src/App.tsx`、`frontend/src/api/docflow.ts`：移除思维链展示依赖，改为阶段、动作与结果摘要 |
| 配置与部署 | 修改 `.env.example`、`docker-compose.yml`：完整性等级、HMAC key id/secret 注入、cursor key、事件大小、retention、外部锚点；真实密钥不写仓库 |
| 迁移工具 | 新建 `scripts/migrate_structured_trace.py`：dry-run、tenant 隔离、确定性映射、强校验、精确删除/重建和报告 |

迁移实现不得顺手修改 Agent 决策策略、工具业务逻辑或任务调度语义；本次升级只统一可观测性、审计、查询和成本记录。

---

## 6. 测试计划

### 6.1 单元与属性测试

- Schema 必填项、枚举和 Payload 版本兼容。
- 合法/非法状态转换及终态保护。
- 并发 `event_seq`、幂等键和 append-only 约束。
- 父子步骤、多 Agent 并行分支和独立子 Trace。
- parent step/trace 跨 Trace 非法引用、自引用和循环检测。
- 哈希链、HMAC 开关、篡改检测和密钥版本。
- DecisionSummary 白名单、长度限制和 `legacy_summary_unavailable`。
- Trace/Run 一对一、同步请求自动生成 `run_id`、跨 Trace 关联和主外键约束。
- delivery 多 consumer/channel、重试、dead-letter 和外部链头锚点。

### 6.2 集成与端到端测试

- Direct 成功/失败。
- ReAct 多步、工具错误、重试、Observation 和恢复。
- 并行 Agent 和父子任务。
- 模型 fallback、供应商 usage 缺失和缓存 Token。
- Guardrail 阻断、审批通过/拒绝、HITL 暂停/恢复。
- 长任务取消、租约恢复、部分成功和终止。
- 副作用完成但结果事件写入失败后的 `audit_state=audit_incomplete`、ledger 对账和后续高风险阻断。

### 6.3 Token 与成本测试

- 单模型事件、单步骤和整条 Run 的无重复聚合。
- input/output/reasoning/cached Token 的独立统计。
- `reported/estimated/unavailable` 三种 usage 状态。
- 价格版本、微美元舍入、未知价格与工具步骤 `null`。
- cached/reasoning Token 包含关系与事件幂等重放不重复计费。

### 6.4 安全测试

- 扫描 API、SSE、SQLite、缓存和日志，确认不含 reasoning/CoT。
- 密钥、Cookie、Authorization、本机绝对路径、个人信息和长结果脱敏。
- Public/Audit 视图字段白名单。
- 租户越权、对象越权、分页游标伪造和结果引用越权。
- 高风险 Trace 写入失败时阻断，普通只读 fail-open 时带 `trace_unavailable`。
- 当前 `/react/traces` 未鉴权回归、无 tenant 历史记录隔离、Audit view 403 和备份访问控制。

### 6.5 迁移与兼容测试

- 包含全部旧表、重复事实、断链数据、缺失 tenant、时间冲突、未知状态、WAL 和历史 reasoning 的 SQLite fixture。
- dry-run、正式迁移、重复执行、失败注入、事务回滚和精确 drop/retain 清单。
- 源记录与迁移/丢弃/隔离计数守恒、主键、确定性顺序、父子关系、哈希链、成本和抽样 Diff。
- `/react/traces`、`/audit/records`、`/audit/verify-chain`、`/agent-runs/{run_id}/events` 的只读投影。
- 弃用响应头、`reasoning_content=null` 兼容期和 `thinking_delta` 停发。
- WAL checkpoint、SQLite 一致性备份、`integrity_check` 和真实恢复演练。
- `foreign_keys=ON`、`foreign_key_check`、并发 `BEGIN IMMEDIATE` 与 busy timeout 行为。

### 6.6 保留与治理测试

- `retention_class/retention_until/legal_hold` 创建、继承和 legal hold 阻止清理。
- 结果引用过期、跨租户拒绝和 `ref_status=expired`。
- Level 1 能力边界、Level 2 HMAC/外部锚点验证及密钥轮换。

---

## 7. 发布门禁

任一条件未满足，不得执行生产切换：

- 数据库副本 dry-run 与恢复演练未通过。
- 仍有运行链路写入旧 Trace 表。
- reasoning/CoT 或敏感字段扫描出现命中且未解释。
- 高风险 fail-closed、租户隔离或对象授权测试失败。
- 事件序列、哈希链、投影或 Token/成本聚合存在差异。
- 新 API、兼容投影或前端安全进度未完成。
- SQLite 备份、校验和、保留期限和回滚负责人未登记。
- 历史 tenant 隔离、精确 drop/retain 清单、业务恢复路径或外部链头锚点仍有未解释差异。

---

## 8. 交付物与责任矩阵

| 阶段 | 必要交付物 | 状态 |
|---|---|---|
| Phase 0 | Schema/基数、事件目录、隐私规则、drop/retain、tenant/状态映射、fixture | 未实施 |
| Phase 1 | 四张新表、TraceService/Store、状态机、完整性等级、delivery/retention 测试 | 未实施 |
| Phase 2 | 全运行链路接入、DecisionSummary、ledger 对账、无 reasoning 回归测试 | 未实施 |
| Phase 3 | 迁移工具、隔离区、dry-run 报告、Diff、回滚与恢复演练 | 未实施 |
| Phase 4 | 新查询 API、权限视图和四个旧 GET 接口只读兼容投影 | 未实施 |
| Phase 5 | 安全 SSE 进度、前端 Trace 展示和 reasoning 字段退场 | 未实施 |
| 生产切换 | 生产备份、原子迁移、旧表删除、观察与清理报告 | 未实施 |

本文件当前仅确定升级路线与验收门禁，不表示任何运行时代码已经落地。
