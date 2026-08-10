# DocFlow Agent 结构化 Trace 统一升级 — 需求规格

日期：2026-07-14　|　**文档状态：需求与计划已定稿，代码未实施**

> 2026-07-28 基线更新：统一 Trace 仍未实施；其目标关系后端必须使用当前 MySQL 8.4，正文中的 SQLite 只描述旧表来源。

> 本文定义 DocFlow 后续 Agent Trace 的唯一目标模型。现有 `decision_records`、`react_tool_traces`、`action_audit_logs`、任务步骤和 HITL 事件仍代表当前运行态，但不再作为后续扩展依据。
>
> 原始 `reasoning`、思维链（CoT）及 provider 原生推理文本不得持久化、迁移或通过 API/SSE 返回。系统仅保留可审计、可脱敏的结构化决策摘要。

关联实施计划：[STRUCTURED_AGENT_TRACE_PLAN.md](../plans/STRUCTURED_AGENT_TRACE_PLAN.md)

---

## 1. 背景与目标

### 1.1 当前事实

DocFlow 已在不同模块中形成多套执行记录：

| 现有载体 | 当前职责 | 主要缺口 |
|---|---|---|
| `decision_records` | 决策步骤与部分模型推理记录 | 与工具、HITL、成本记录分离，并包含原始 reasoning |
| `react_tool_traces` | ReAct 工具调用、Observation、延迟与恢复记录 | 缺少统一父子步骤、全局事件顺序和完整成本归集 |
| `action_audit_logs` | 高风险动作审批与执行审计 | 与任务、模型调用和工具事实不是同一事件模型 |
| `agent_task_steps` | 长任务步骤和恢复状态 | 同时承担业务状态与 Trace 职责，缺少统一事件语义 |
| `agent_run_events` | HITL 运行事件与投递 | 仅覆盖 HITL 运行链路，无法形成全局 Trace |
| 独立 usage/cost 记录 | Token 与费用统计 | 尚未统一进入每个模型步骤及整条 Trace |

因此，当前系统可以看到若干局部结果，却无法稳定回答“任务在哪一步、由哪个 Agent 基于什么证据选择了什么动作、外部环境返回了什么、失败如何恢复、总 Token 与成本是多少”。

当前默认部署中，DocumentStore、TaskManager、ActionAuditLogger 与 HITL Store 都使用 `DOCFLOW_DB_PATH` 指向的同一 SQLite 文件，因此可以执行单库原子迁移。若某个部署将这些组件拆到不同数据库，必须先在停写状态下将源库以只读方式附加或汇集到迁移副本；不得把“跨多个独立 SQLite 文件”描述为一个原子事务。

本文描述的是目标状态而不是当前安全保证。代码实施前，现有运行时仍会在 `DecisionStep.reasoning`、`ToolTrace.thought/reasoning_content`、`agent_task_steps.thought` 及 API/SSE 中保存或返回推理文本，因此当前状态明确视为“不符合 R-TRACE02”。

### 1.2 建设目标

建立以 `TraceRun / TraceStep / TraceEvent` 为核心的统一 Trace 模型，使一次 Agent 任务从路由、模型调用、工具执行、Observation、重试、fallback、护栏、审批、HITL 到终止均可追踪、可分析、可回放和可审计。

这里的“可回放”仅指按事件顺序重建 Run/Step 投影和状态变化，不表示能够在缺少原始 prompt/reasoning、外部环境快照和确定性模型的情况下复现相同 LLM 输出或再次执行副作用。

### 1.3 非目标

- 不记录、还原或推测模型完整思维链。
- 不将 Trace 建设等同于 OpenTelemetry 全链路基础设施改造；后续可以通过适配器导出指标，但本期不以此为前提。
- 不删除仍承担调度职责的 `agent_tasks`、`agent_runs` 等业务状态表。
- 不要求为了生成决策摘要额外调用一次 LLM。
- 不在生产环境长期维持新旧 Trace 双写。

---

## 2. 固定设计原则

1. **统一事实源**：`trace_events` 是执行事实的 append-only 事件源；`trace_runs` 和 `trace_steps` 是便于查询的聚合投影。
2. **摘要而非原文**：只保存结构化决策摘要、结果摘要和受控引用，不保存原始 reasoning/CoT。
3. **层级可还原**：所有运行、步骤和事件使用统一标识，显式表达父子步骤、并行分支和多 Agent 协作。
4. **缺失值真实表达**：无法获得的 Token、成本或置信度必须为 `null`，不得用 `0` 伪装为已采集。
5. **隐私默认收敛**：事件入库前完成密钥、路径、个人信息和大结果脱敏；公开视图不得依赖查询时临时补救。
6. **审计可验证**：事件具有严格顺序、前序哈希和可选 HMAC；能力必须按完整性等级如实表述，普通哈希链不能宣称可抵御能够重写整库的攻击者。
7. **直接切换**：允许在开发、测试和数据库副本中验证新实现；正式生产切换采用备份、迁移、校验、切换的一次性流程，不启用长期双写。
8. **历史与目标分离**：旧文档继续保留已实施事实，但凡涉及完整 CoT、旧 Trace 表继续扩展或旧 SSE 推理字段的后续要求，以本文为准。

`agent_tasks/agent_runs` 仍是调度、租约和 HITL 控制状态的业务事实源；`trace_events` 是执行历史的事实源，两者不可混为一张表。因其默认位于同一 SQLite，durable 状态变化与对应 Trace Event 应在同一事务提交；允许 fail-open 的只读请求除外，并必须使用独立 `trace_status` 暴露缺口。

---

## 3. 统一领域模型

### 3.1 TraceRun

`TraceRun` 表示一次端到端 Agent 执行实例。标识基数固定如下：

- `trace_id`：端到端 Trace 的主键；根 Agent、子 Agent、步骤重试和 HITL 暂停/恢复共享同一个 `trace_id`。
- `run_id`：该 Trace 对应的稳定执行实例 ID，与 `trace_id` 一对一且唯一。当前没有 durable `agent_runs` 行的同步请求也由 TraceService 生成 `run_id`，但不要求为了 Trace 强行创建一条 durable 业务 Run。
- `parent_trace_id`：确需拆成独立执行实例的子任务使用；同一 Trace 内的子 Agent 和并行分支使用 `parent_step_id`，不另造 Run。
- `task_id`：可选业务任务 ID；同步请求可以为 `null`。

至少包含：

- 标识与归属：`trace_id`、`run_id`、`task_id`、`parent_trace_id`、`request_id`、`session_id`、`conversation_id`、`tenant_id`、`user_id`。
- Agent 信息：`agent_id`、`agent_role`。
- 状态与时间：`status`、`started_at`、`finished_at`、`duration_ms`、`termination_reason`。
- 聚合数据：输入/输出 Token、reasoning Token、cached Token、微美元成本、步骤数、重试数。
- 结果信息：`result_summary`、受控的 `result_ref`、`error_code`、`error_summary`。
- 完整性与保留：`last_event_seq`、`chain_head_hash`、`integrity_level`、`retention_class`、`retention_until`、`legal_hold`。
- 版本信息：`trace_schema_version`、`runtime_version`、`projection_version`。

### 3.2 TraceStep

`TraceStep` 表示 Agentic Loop 中的一次结构化步骤，至少包含：

- `trace_id`、`step_id`、`parent_step_id`、`task_id`、`run_id`。
- `agent_id`、`agent_role`、`step_type`、`step_index`、`branch_key`、`tool_call_id`。
- `status`、`started_at`、`finished_at`、`latency_ms`。
- `input_summary`、`output_summary`、受控的输入/输出引用。
- `decision_summary`、`error_code`、`error_summary`、`recovery_action`。
- `retry_index`、`max_retries`、`idempotency_key`、`params_hash`、`checkpoint_ref`、模型/工具版本与用量成本字段。

`parent_step_id` 必须支持父子 Agent、子任务和并行分支；并行步骤不依赖连续的 `step_index` 表达先后，真实顺序以 `event_seq` 为准。

`step_type` 固定为 `plan / route / model / tool / observation / reflect / guardrail / approval / hitl / recovery / finish`。`step_index` 只用于同分支的逻辑展示，可在不同 `branch_key` 中重复，不承担全局排序或唯一性。

### 3.3 TraceEvent

`TraceEvent` 是不可变执行事实，至少包含：

- `event_id`、幂等 `event_key`、`trace_id`、严格递增的 `event_seq`。
- `task_id`、`run_id`、`step_id`、`parent_step_id`。
- `agent_id`、`agent_role`、`event_type`、`status`、`occurred_at`。
- 已脱敏的 `public_payload` 与受角色保护的 `audit_payload`。二者均不得包含原始 reasoning/CoT。
- `payload_schema_version`、`hash_version`、`prev_event_hash`、`event_hash`、可选 `event_hmac` 与 `hmac_key_id`。
- 迁移来源字段：可选 `source_table`、`source_primary_key`、`source_content_hash` 和 `migration_order_inferred`；不得把旧记录原文塞入来源字段。

事件写入、`event_seq` 分配、Run/Step 投影更新及已配置 durable consumer 的初始 delivery 行必须在同一数据库事务中完成。任一环节失败不得产生已提交但无法投影或永远不会投递的半事件。

### 3.4 TraceEventDelivery

`trace_event_deliveries` 只保存 durable webhook、后台订阅和外部链头锚点的投递状态，不是第二份事件事实源。至少包含 `event_id`、`consumer_id`、`channel`、`delivery_status`、`attempt_count`、`available_at`、`claimed_at`、`processed_at`、`last_error_code` 和 `dead_letter_at`，并以 `(event_id, consumer_id, channel)` 唯一。`delivery_status` 独立固定为 `pending / processing / retrying / delivered / dead_letter`，不与 Trace 状态混用。投递重试只能更新 delivery 行，不得改写 `trace_events`；浏览器 SSE 使用 `after_seq/Last-Event-ID` 游标，不为每个客户端逐事件创建 delivery 行。

### 3.5 DecisionSummary

`DecisionSummary` 只表达可审计的决策结果，不表达模型逐字推理过程：

```json
{
  "objective": "当前步骤要完成的目标",
  "evidence_refs": ["doc:...", "event:...", "tool_result:..."],
  "candidate_actions": ["候选动作摘要"],
  "selected_action": "最终选择的动作",
  "selection_reason": "基于规则、证据和约束的简要理由",
  "expected_outcome": "预期结果",
  "confidence": 0.82
}
```

默认由路由结果、策略判定、工具选择、检索证据和运行时状态等结构化信号生成；字段不足时允许为 `null` 或空数组，不得为了“补全叙述”虚构信息或新增 LLM 调用。

`confidence` 只有在运行时存在可解释来源时才填写，范围为 `[0, 1]`，否则为 `null`；`evidence_refs` 只保存受授权的稳定引用与内容哈希，不复制证据正文。

### 3.6 UsageCost

每次模型调用及其所属步骤、运行均统一记录：

- `input_tokens`、`output_tokens`、`reasoning_tokens`、`cached_tokens`。
- `model_provider`、`model_name`、`model_version`。
- `pricing_source`、`pricing_version`、`cost_microusd`、`currency=USD`。
- `usage_status`：`reported`、`estimated` 或 `unavailable`。

工具步骤没有 Token 时，上述 Token 和成本字段保持 `null`；模型供应商未返回 usage 时也必须为 `null`，同时将 `usage_status` 设为 `unavailable`。

聚合规则固定如下：

- `cached_tokens` 是输入 Token 的子集，不得再次加到总 Token。
- `reasoning_tokens` 按 provider 原始 usage 语义保存；如果它是输出 Token 的子集，不得重复计入总 Token。
- provider 只返回部分 usage 时，已返回字段保留真实数值，缺失字段为 `null`，`usage_status=reported` 并附 `usage_fields_present`；只有全部不可得时才为 `unavailable`。
- `cost_microusd` 使用整数保存；价格计算必须绑定 `pricing_version` 和计价项，未知价格不得按零成本处理。
- 成本优先采用 provider 返回的账单值并标记 `pricing_source=provider`；否则使用带生效时间的本地版本化价格目录并标记 `estimated`，不得用当前价格倒算历史调用。

### 3.7 固定状态集合

所有 Run、Step 和适用事件只能使用以下状态：

`pending / running / retrying / waiting_human / succeeded / partial / failed / blocked / cancelled / skipped`

终态固定为 `succeeded / partial / failed / cancelled / skipped`；非终态为 `pending / running / retrying / waiting_human / blocked`。`waiting_human` 只表示等待人工决策，依赖、策略或用户暂停使用 `blocked` 并写明 `reason_code`。

状态转换必须由事件驱动并通过白名单校验；终态不可直接回到 `running`。同一 Run 的暂停/恢复必须产生明确恢复事件；终态后重新执行则创建新的 `trace_id/run_id` 并通过 `parent_trace_id` 关联。审批的 `approved/rejected/expired`、护栏的 `allowed/denied` 等领域结果写入 Payload 的 `decision/outcome`，不得扩充或挪用 Trace 状态集合。纯事实事件的 `status` 可以为 `null`；一旦填写，只能来自固定集合。

### 3.8 事件类型

至少覆盖以下事件族：

- 运行：`run.started`、`run.status_changed`、`run.completed`、`run.terminated`。
- 路由与决策：`route.decided`、`decision.recorded`、`fallback.selected`。
- 模型：`model.started`、`model.completed`、`model.failed`。
- 工具与 Observation：`tool.started`、`tool.completed`、`tool.failed`、`observation.recorded`。
- 恢复：`retry.scheduled`、`retry.completed`、`recovery.started`、`recovery.completed`。
- 安全与审批：`guardrail.checked`、`approval.requested`、`approval.decided`、`hitl.requested`、`hitl.decided`、`hitl.paused`、`hitl.resumed`。
- 步骤：`step.started`、`step.status_changed`、`step.completed`。

事件类型清单、Payload Schema 和版本策略必须在实现前冻结；新增事件允许向后兼容扩展，不得复用旧事件名改变既有语义。

---

## 4. 功能需求

### R-TRACE01：建立统一 Trace 模型

建立 `TraceRun / TraceStep / TraceEvent` 统一模型，替代 `decision_records`、`react_tool_traces`、`action_audit_logs` 等分散 Trace 存储。

验收要求：

- 同一 `trace_id` 能查询完整 Run、Step 和 Event。
- `agent_task_steps` 和 `agent_run_events` 中属于执行轨迹的内容迁入统一事件模型；原有服务可暂时保留接口外观，但不得继续拥有独立 Trace 事实源。
- `agent_runs` 增加非空且唯一的 `trace_id`；`agent_tasks` 从当前 `trace_ids` JSON 列表迁移为一个稳定的任务级 `trace_id`。同一任务的步骤重试与 HITL 恢复沿用同一 `run_id`，旧 Trace ID 仅作为迁移来源元数据保留。
- `agent_tasks`、`agent_runs` 继续承担任务调度、恢复和 HITL 业务状态职责；`agent_checkpoints`、`human_gates`、`approval_grants`、`tool_execution_ledger`、artifact 与 control request 等安全/恢复表也必须保留。
- `agent_task_steps` 当前同时承载恢复/幂等状态和 Trace 原文。实施时必须将 `thought/tool_params/tool_result/observation` 等 Trace 内容迁走并删除；如恢复逻辑仍需执行输入，则改存受权限保护的 `execution_input_ref` 与参数哈希。最小步骤状态只能作为业务投影，不得成为第二事实源继续双写。
- 生产切换事务明确删除 `decision_records`、`react_tool_traces`、`action_audit_logs` 和被 `trace_events + trace_event_deliveries` 替代的 `agent_run_events`；不得用“旧 Trace 表”模糊指代并误删上述业务/安全表。
- 新增 Agent 执行链路不得再创建独立的 Trace 表或私有事件序列。

### R-TRACE02：仅保存结构化决策摘要

定义统一 `DecisionSummary`，仅记录目标、证据引用、候选动作、最终选择、选择原因、预期结果和置信度。

验收要求：

- 数据库、日志、缓存、API、SSE 和前端状态中均不得出现原始 reasoning/CoT。
- 历史 reasoning 不迁移；无法从旧结构化字段还原摘要时，写入 `legacy_summary_unavailable=true`，不得调用模型重建。
- `selection_reason` 必须是面向审计的简短理由，不得成为自由文本 CoT 的替代容器。
- 迁移与新写入都采用字段白名单。旧 `reasoning`、`reasoning_content`、`thought`、`decision_reason` 不得直接映射到 `selection_reason`；`steps_json`、`tool_result`、`observation`、`final_output` 和 `params_summary` 必须重新脱敏、摘要或外置引用，禁止整段透传。

### R-TRACE03：统一标识和父子关系

统一使用 `trace_id / task_id / run_id / step_id / parent_step_id / agent_id / agent_role`，支持并行子 Agent 和父子步骤。

验收要求：

- 一次根任务及其子 Agent 默认共享 `trace_id/run_id`；确需独立执行的子任务才创建新的 `trace_id/run_id` 并使用 `parent_trace_id`。
- 任意非根步骤均可定位同一 Trace 内的父步骤；并行分支具有独立 `step_id` 和稳定 `branch_key`。`parent_step_id` 与 `parent_trace_id` 禁止自引用和循环。
- `event_seq` 在单个 `trace_id` 内严格递增且唯一，并发写入不产生重复或倒序提交。
- `trace_runs` 以 `trace_id` 为主键并对 `run_id` 建唯一索引；`trace_steps.step_id` 与 `trace_events.event_id/event_key` 全局唯一，数据库约束必须与上述基数一致。

### R-TRACE04：统一 Token 与成本

每次模型调用记录输入、输出、reasoning、cached Token、模型版本、价格版本和微美元成本。

验收要求：

- 模型调用的 usage 归属到具体事件和步骤，并能无重复地聚合到 Run。
- reasoning Token 仅指供应商返回的数值用量，不包含也不允许反推出 reasoning 文本。
- 工具步骤没有 Token 时保持 `null`，不得伪装为零。
- 价格缺失或供应商未返回 usage 时保留 `null` 并标记来源状态；历史数据不得伪造精度。
- Run 聚合必须说明 cached/reasoning Token 是否已包含于 input/output，测试证明不会重复相加；同一 `event_key` 重放也不得重复计费。

### R-TRACE05：覆盖完整 Agentic Loop

Trace 必须覆盖路由、模型调用、工具调用、Observation、重试、fallback、护栏、审批、HITL 和终止事件。

验收要求：

- Direct、ReAct、并行 Agent、长任务和 HITL 均写入同一事件服务。
- 每次工具调用均可关联调用参数摘要、结果摘要、错误、耗时、重试和权限判定。
- 每个终止分支均产生明确终止事件和终态，不允许仅靠“最后一条日志”推断结果。
- `tool_execution_ledger` 继续承担外部副作用幂等和执行对账；Trace 不替代它。高风险动作必须先持久化审批/开始事实和 ledger，再执行副作用；若副作用完成后结果事件写入失败，必须在独立业务字段标记 `audit_state=audit_incomplete`、阻断后续高风险动作并进入对账恢复，不能把 `audit_incomplete` 塞入固定 Trace 状态集合。

### R-TRACE06：保证顺序、完整性和大结果安全

事件采用 append-only 模式，包含严格递增的 `event_seq`、前序哈希和可选 HMAC；长结果仅保存摘要与受权限保护的引用。

验收要求：

- 更新或删除已提交事件必须被存储层拒绝。
- 哈希链覆盖事件标识、顺序、类型、UTC 时间和规范化 Payload；必须冻结 JSON 规范化算法与 `hash_version`。首事件的 `prev_event_hash` 使用约定的 genesis 值。
- 完整性分级：Level 1 为 SHA-256 链，只能检测非对抗性损坏和与可信链头不一致；Level 2 为 HMAC（密钥不存数据库）并将完成/周期链头投递到主库之外的审计锚点，才能对能够修改主库的攻击者提供更强证据。生产高风险/受监管场景必须启用 Level 2，其他场景可配置 Level 1，但不得宣传为“不可篡改”。
- 长 JSON、网页正文、文档内容和工具原始输出进入受控结果存储，Trace 仅保存截断摘要、内容哈希和引用 ID。
- 结果引用必须绑定 `tenant_id/user_id/trace_id`、内容哈希、保留期和权限；目标过期后返回 `ref_status=expired`，不得因 Trace 可见而绕过结果存储授权。
- 不可逆或高风险操作无法写入 Trace 时必须阻断执行；普通只读请求允许 fail-open，但同步响应必须同时返回 `trace_unavailable=true` 与 `X-Trace-Status: unavailable`，durable 任务在业务状态表记录 `trace_status=unavailable`。该降级必须产生不含敏感内容的指标/告警。
- `retention_class`、`retention_until` 和 `legal_hold` 在 Run 创建时确定并由事件继承。常规 API 不得删除事件；到期清理只能由治理任务按整条 Trace 执行，并在外部审计锚点登记。热/温/冷归档和合规导出继续受 `DECISION_AUDIT_REQUIREMENT.md` 的 R-AUD04/R-AUD07 约束，但必须消费统一 Trace，不能恢复旧表写入。

### R-TRACE07：提供安全查询和兼容视图

提供统一查询、公开视图与审计视图，并执行租户隔离、字段脱敏和角色权限控制。

新接口：

- `GET /traces`
- `GET /traces/{trace_id}`
- `GET /traces/{trace_id}/events`

验收要求：

- 列表接口支持按租户、用户、任务、运行、Agent、状态、事件类型和时间范围过滤。
- 普通用户只能访问其租户和授权范围内的公开视图；管理员审计视图也不得返回 reasoning/CoT、密钥或未脱敏原文。
- 事件接口支持 `after_seq`、`limit` 和稳定分页，不得因并发事件造成漏读或重复语义。
- `GET /traces` 使用稳定游标而不是 offset；游标至少绑定排序键、租户和过滤条件，防止跨租户复用。请求未授权的 `view=audit` 必须返回 403，不得静默降级。
- 生产游标必须由独立 `TRACE_CURSOR_SIGNING_KEY` 签名并设置有效期；不得复用数据库 HMAC 密钥或接受未签名游标。
- 精确兼容范围为 `GET /react/traces`、`GET /audit/records`、`GET /audit/verify-chain` 和 `GET /agent-runs/{run_id}/events`，保留一个发布版本的只读投影并返回 `Deprecation`、`Sunset` 和迁移链接。现有审计 PUT/DELETE 拒绝接口不改造成写接口。
- 兼容期保留旧 GET 的查询参数、HTTP 状态和响应 envelope；被禁止的 reasoning/原文字段固定为 `null` 或省略，并在迁移说明中列出。HITL SSE 继续接受 `Last-Event-ID/after_seq`，按新 Trace `event_seq` 恢复，允许因 run 过滤出现序号间隙但不得重复或漏掉匹配事件。
- 兼容不保留安全缺陷：当前未鉴权的 `/react/traces` 必须接入 `require_user`、租户/对象授权；无法可靠确定租户的历史源行不进入新 Trace，也不得通过普通兼容接口暴露。
- `GET /audit/verify-chain` 在兼容期改为验证新事件链；新接口的 Audit 视图必须返回完整性等级、校验范围、可信锚点和验证结果。
- 兼容 `verify-chain` 保留原参数：单 Trace 请求验证其事件链；区间请求按确定的 Trace 完成顺序逐条验证并返回聚合结果，同时明确 `verification_semantics=per_trace_aggregate`，不得伪装成旧 DecisionRecord 的跨记录哈希链。
- 前端改用安全的 `trace_event` 与 `progress` 展示阶段、动作和结果摘要；停止发送 `thinking_delta`。`reasoning_content` 兼容字段仅在一个版本内固定为 `null`，随后移除。

### R-TRACE08：完成历史迁移和原子切换

定义历史迁移、校验、切换、旧表删除和备份回滚标准。

验收要求：

- 使用包含全部旧 Trace 表的 SQLite fixture 验证迁移、去重、失败回滚和旧表删除。
- 历史 reasoning/CoT 不进入新表、迁移事件、迁移日志或校验报告；其余可用结构化事实按确定性规则迁移。切换前的全库回滚备份可能包含旧字段，必须加密、限制访问，并在默认 30 天保留期结束后销毁。
- 每个源行使用 `legacy:<source_table>:<primary_key>` 作为稳定 `source_key`；一行拆成多个事件时，`event_key` 使用 `legacy:<source_table>:<primary_key>:<event_type>:<ordinal>`，重复执行 dry-run 不产生重复事件或键冲突。
- 历史 ID 在无冲突且能唯一关联时原值复用；多 ID 合并、缺失或冲突时使用固定 namespace 的确定性 UUID 生成新 `trace_id/run_id`，并把旧 ID 作为来源别名写入脱敏迁移元数据，保证兼容投影可解析。
- 转换前验证旧 DecisionRecord 哈希链/签名（如存在）、旧事件唯一序列及外键关联。完整性失败的源行不得被新哈希链“洗白”；必须隔离、报告并由发布负责人明确处置，未解释差异阻断生产切换。
- 历史顺序按 `normalized_occurred_at ASC, source_priority ASC, source_primary_key ASC, derived_event_ordinal ASC` 确定；`source_priority` 映射必须版本化。缺失/冲突时间使用可解释的来源回退并标记 `migration_order_inferred=true`，不得依赖 SQLite 自然行序。
- `react_tool_traces` 和 `action_audit_logs` 缺少可靠 `tenant_id` 时，必须通过 trace/request/task/run 关联解析。无法唯一解析的源行不得进入新 Trace：仅将 source key、哈希和错误码写入临时隔离表与加密迁移报告，事务完成前删除临时表；报告只允许管理员访问并按迁移备份保留期销毁。禁止盲目归入 `default` 租户或公开视图。
- 旧业务状态映射必须显式版本化：`queued→pending`、`resuming/pausing/cancelling→running`、`paused→blocked`、`waiting_human→waiting_human`、`timed_out/dead_letter→failed`；审批/护栏结果进入 Payload。无法可靠判断终态的旧记录使用 `partial` 并保留 `legacy_status`，不得猜测为成功。
- 校验源记录数、迁移/丢弃/隔离计数守恒、主键/外键、事件顺序、父子关系、哈希链、成本汇总和抽样语义 Diff。
- 迁移连接必须启用 `PRAGMA foreign_keys=ON`；提交前 `PRAGMA foreign_key_check` 必须返回零行，恢复副本的 `PRAGMA integrity_check` 必须仅返回 `ok`，否则阻断切换。
- 正式迁移在维护窗口内执行；新表写入、强校验、旧表删除及业务表 `trace_id` 关联升级属于同一迁移事务。事务失败必须完整回滚。
- 切换前停止写入并完成 WAL checkpoint，使用 SQLite Backup API 或等价一致性快照创建备份，执行 `PRAGMA integrity_check` 和恢复演练；先在数据库副本完成 dry-run，正式发布不启用双写。
- 故障回滚采用回退代码并恢复切换前备份。外部备份默认保留 30 天，到期按数据治理流程销毁。

---

## 5. 数据边界与权限

### 5.1 禁止进入 Trace 的内容

- 原始 reasoning、CoT、隐藏提示词和 provider 原生推理正文。
- API Key、Cookie、Authorization Header、数据库口令和临时凭证。
- 未经脱敏的个人信息、租户敏感字段和本机绝对路径。
- 未截断的网页、文档、长 JSON、二进制内容和完整工具返回。
- 无法确认租户归属的历史记录内容；隔离区只保存最小来源标识、哈希和迁移错误码。

### 5.2 可保存内容

- 结构化目标、策略结果、证据引用、动作选择、状态变化和错误分类。
- 经过字段白名单与长度限制的输入/输出摘要。
- 受权限保护的结果引用、内容哈希和保留策略元数据。
- 数值型 usage、成本、延迟及版本信息。

### 5.3 视图规则

| 视图 | 使用者 | 可见范围 |
|---|---|---|
| Public | 任务所有者或获授权的同租户用户 | 阶段、动作摘要、结果摘要、公开错误和进度 |
| Audit | 授权管理员、审计角色 | Public 内容及策略判定、受控参数摘要、恢复信息和完整性字段 |
| Internal projection | 后台服务 | 仅为恢复、聚合和投递所需的结构化字段；仍禁止 reasoning/CoT |

所有查询先进行租户与对象授权，再选择视图和字段；不得先读取完整事件再由前端隐藏。

---

## 6. 迁移映射原则

| 旧数据源 | 新模型 | 迁移规则 |
|---|---|---|
| `decision_records` | Run、Decision Step、Decision Event | 保留结构化目标、候选项和选择结果；丢弃 reasoning 原文 |
| `react_tool_traces` | Tool Step、Tool/Observation Event | 丢弃 thought/reasoning/decision_reason；参数、Observation 和结果重新脱敏、摘要或外置 |
| `action_audit_logs` | Guardrail/Approval/Execution Event | params/result/error 重新脱敏；保留策略、审批、风险级别和执行结果 |
| `agent_task_steps` | Long-running Step/Event + 最小业务投影 | 丢弃 thought 和原始结果；迁移步骤状态、参数哈希、重试和恢复事实 |
| `agent_run_events` | HITL Event/Delivery | 迁移事件序列和投递状态；运行业务表继续保留 |
| 独立 usage/cost | Model Event/Step/Run aggregation | 有可靠关联才迁移；无法可靠关联时保持 `null` 并标记 unavailable |

同一事实在多个旧表重复出现时，以执行事实的稳定主键、时间和关联 ID 去重；决策、工具执行、审批属于不同语义时分别保留，不得仅因时间相近而合并。

---

## 7. 测试与验收总表

### 7.1 模型与存储

- Schema、固定状态集合和合法/非法状态转换测试。
- `event_seq` 并发分配、幂等键、父子步骤、并行分支和哈希链测试。
- append-only 限制、Level 1/Level 2 完整性、外部链头锚点、结果引用和投影一致性测试。
- Trace/Run 一对一、独立子 Trace、同步请求无 `task_id` 和自动生成 `run_id` 的基数测试。

### 7.2 运行链路

- Direct、ReAct、并行 Agent、工具重试、模型 fallback、HITL 审批和长任务恢复端到端测试。
- 高风险写入失败时 fail-closed；普通只读写入失败时返回 `trace_unavailable`。
- 所有成功、失败、取消、阻断和部分成功路径均具有明确终态。
- 外部副作用完成但结果事件失败时设置 `audit_state=audit_incomplete`、阻断后续高风险动作并由 ledger 对账恢复。

### 7.3 Token 与成本

- 单步及任务级 Token/成本聚合测试。
- 缺失 usage、缓存 Token、reasoning Token 数值、价格版本和微美元舍入测试。
- 工具步骤 Token/成本为 `null` 的回归测试。

### 7.4 安全与接口

- API、SSE、数据库、缓存及日志中不得出现原始 reasoning、密钥、本机路径或未截断大结果。
- 租户隔离、对象授权、管理员审计视图和普通用户公开视图测试。
- 未鉴权 `/react/traces` 的权限收紧、迁移隔离记录不可见、游标签名/过滤绑定和结果引用越权测试。
- 四个旧 GET API 投影、弃用响应头、完整性验证、`reasoning_content=null` 兼容期和 `thinking_delta` 停发测试。

### 7.5 迁移

- 使用包含全部旧表和重复数据的 SQLite fixture 执行 dry-run 与正式迁移。
- fixture 必须包含无 tenant、时间冲突、未知状态、复合来源、敏感 params/result、WAL 未 checkpoint 和中途失败样本。
- 验证源记录与迁移/丢弃/隔离计数守恒、幂等、确定性顺序、哈希、成本汇总、抽样 Diff、失败回滚和精确 drop/retain 清单。
- 在数据库副本上完成迁移性能评估和恢复演练后，方可进入生产切换。

---

## 8. 完成定义

只有同时满足以下条件，结构化 Trace 升级才可标记为“已实施”：

- 所有目标运行链路均通过统一事件服务写入，无新增旧 Trace 写入。
- 生产数据库已完成一次性迁移；`decision_records`、`react_tool_traces`、`action_audit_logs`、`agent_run_events` 已删除，`agent_task_steps` 已删除 Trace 原文字段或重建为最小业务投影，其他业务/安全表保持正常。
- 新 API、兼容投影和前端安全进度展示均通过权限与隐私测试。
- 数据库、API、SSE、日志和前端中不存在原始 reasoning/CoT。
- Token/成本聚合、事件完整性等级、租户隔离、历史隔离报告处置和备份恢复演练全部通过。
- 旧接口兼容期和外部备份 30 天销毁日期已登记。

在上述条件完成前，本文状态保持“需求与计划已定稿，代码未实施”。
