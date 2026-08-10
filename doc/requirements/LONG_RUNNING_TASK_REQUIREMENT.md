# DocFlow 跨天长任务能力 — 需求规格

日期：2026-07-03
状态：R-LT01/02/03 ✅ Phase 1 已交付；HITL 已补充等待人工/控制/Recovery Gate 核心链路；R-LT04~07 仍待实施

> 2026-07-28 存储更新：任务、步骤、lease 和 heartbeat 当前写 MySQL 8.4；正文中的 SQLite 限制是历史基线，多主机能力仍需单独验证。

> **2026-07-14 Trace 边界说明：** `agent_tasks`、`agent_runs` 继续承担调度、恢复和 HITL 业务状态；`agent_task_steps`、`agent_run_events` 中的执行轨迹后续迁入统一 `TraceRun / TraceStep / TraceEvent`。本文保留当前已实施事实，后续 Trace 存储与接口以 [STRUCTURED_AGENT_TRACE_REQUIREMENT.md](STRUCTURED_AGENT_TRACE_REQUIREMENT.md) 为准，在新方案代码落地前不得把业务状态表或现有恢复能力提前删除。

> 2026-07-14 HITL 同步：`TaskStatus` 已增加 `waiting_human`、`pausing`、`resuming`、`cancelling`，暂停/恢复/取消通过 durable run 控制请求执行；非幂等首步崩溃残留会创建 Recovery Gate，避免后台重启后直接重放副作用。该能力不等于长任务 Phase 2 的事件驱动调度、凭证续期或 Phase 3 的完整可见性已经完成。

> 文档定位：记录 DocFlow 从"请求-响应式 Agent"演进到"可跨天执行的长期运行任务系统"的能力缺口、需求拆解和验收标准。
> 何时阅读：需要理解"跨天 Agent 与一次性对话系统的本质区别"、评估当前差距或规划长任务能力升级时阅读。
> 不负责：不展开技术实现细节；实现方案看 `../plans/LONG_RUNNING_TASK_PLAN.md`。
> 前置分析：2026-07-03 对话中已完成的差距分析（结论记录于 §1）。

---

## 1. 需求背景

### 1.1 跨天 Agent 的本质

跨天执行的 Agent，本质上**不是一次性对话系统**，而是一个**长期运行的任务实例**。它的难点不在上下文窗口，而在五个维度：

```text
┌─────────────────────────────────────────────────────────┐
│  1. 状态持久化   — 任务目标、进度、步骤、中间结果、     │
│                    失败日志全部外存，不依赖会话上下文    │
│  2. 事件驱动     — 不持续运行，等待条件满足后继续：     │
│                    定时触发/webhook/用户回复/审批通过    │
│  3. 断点恢复     — 中断/重启/失败后从 checkpoint 恢复，  │
│                    不从头重跑，避免副作用                │
│  4. 幂等与去重   — 系统知道某一步是否已执行过，         │
│                    恢复时不重复调用外部动作              │
│  5. 人工接管     — 外部条件变化、凭证失效、高风险动作    │
│                    需确认、审计或人工介入                │
└─────────────────────────────────────────────────────────┘
```

结论：长任务 Agent 更接近 **"LLM 参与决策的工作流系统"**，而不是无限延长上下文的聊天机器人。

### 1.2 对照分析结论

经与上述五个维度对照分析，DocFlow 已有的长任务基础设施（通过 OpenClaw Phase 3/6 落地）覆盖了**任务级别的状态持久化、调度和审批**，但核心差距集中在 **ReAct 循环内步骤级别的持久化与恢复**。

| 维度 | 理想状态 | DocFlow 当前状态 | 差距等级 |
|---|---|---|---|
| 状态持久化 | 任务目标、进度、每步推理、中间结果全持久化 | ✅ SQLite `agent_tasks` 持久化任务级状态；❌ ReAct 循环内 Thought/Action/Observation 不持久化 | **高** |
| 事件驱动 | Scheduler + Webhook + 消息队列 + 事件总线 | ✅ Scheduler (cron/heartbeat/one-shot)；⚠️ 轮询驱动为主，无 webhook 回调、无外部事件总线 | 中 |
| 断点恢复 | 从 ReAct 步骤级 checkpoint 恢复，不重跑已完成步骤 | ✅ 任务级 lease/heartbeat/崩溃恢复；❌ 无法从 ReAct 中间步骤恢复，只能重跑整个任务 | **严重** |
| 幂等与去重 | 每一步执行前检查是否已完成，避免重复副作用 | ✅ 任务级 lease 互斥 + request_id 去重；❌ 无步骤级业务幂等标记 | **高** |
| 人工接管 | 审批暂停/恢复 + 凭证管理 + 条件变化检测 | ✅ 三道闸门 + 完整审批生命周期 (approve/deny/expire/revoke)；❌ 无凭证失效检测和自动刷新 | 中 |

### 1.3 已具备的前置底座

以下能力**已通过 OpenClaw Phase 0-6 落地**，本路线不再重复实现：

| 已有能力 | 来源 |
|---|---|
| 任务级 SQLite 持久化 (8 种状态、lease、heartbeat、死信) | `agents/task_system.py` (OA3-1/3-2) |
| 后台执行器 + 完成通知注入 | `agents/background_runner.py` (OA3-4) |
| 主动调度 (cron/heartbeat/one-shot) | `agents/scheduler.py` (OA6-1) |
| 三道闸门权限 + 审批生命周期 (approve/deny/expire/revoke) | `agents/permission.py` + `agents/approval_lifecycle.py` (OA2) |
| Gateway/Channel/Session 抽象 | `gateway/` (OA1) |
| Agent Workspace 隔离 | `agents/workspace_manager.py` (OA4) |
| 审批暂停/恢复 (PausableState + ApprovalInterruption) | `agents/approval.py` (ATF) |
| Supervisor DAG 任务分解 | `agents/supervisor_agent.py` (R-MA02) |

### 1.4 设计原则

| 原则 | 说明 |
|---|---|
| 渐进增强 | 在已有 `agent_tasks` / `BackgroundRunner` / `Scheduler` 基础上补齐步骤级能力，不推倒重来 |
| 步骤原子化 | 每个 ReAct 步骤（thought → tool_call → observation）作为最小持久化和恢复单元 |
| 事件驱动优先 | 新增能力优先用事件/回调驱动，减少轮询 |
| 外存优先 | LLM 推理中间态全量外存，上下文仅保留当前步骤所需的必要信息 |
| 向前兼容 | 现有同步 Agent 调用路径不受影响，长任务为可选升级路径 |

---

## 2. 需求列表

### R-LT01：ReAct 步骤级持久化

**优先级**：P0（必须——跨天任务的基础前提）

**描述**：将 ReAct 循环中的每一步（Thought → Tool Call → Observation）持久化到 SQLite 步骤表，使长任务的执行状态可查询、可审计、可恢复。

**当前痛点**：
- ReAct 循环在 `react_executor.py` 中完全在内存执行，每步的 thought、tool_call、observation 只记录到 `ToolTrace`
- ToolTrace 是"事后记录"，不是"执行中状态"——如果循环在第 5 步崩溃，前 4 步的中间推理不可恢复
- 任务恢复时只能重跑整个 `AgentTask`，浪费 token 且可能产生重复副作用

**用户故事**：
- 作为用户，我发起一个"对比 5 份合同条款差异"的长任务，系统在第 3 份合同分析时崩溃。恢复后，系统从第 3 份合同继续，而不是重头分析前 2 份。
- 作为运维，我能看到每个长任务当前执行到第几步、每步的 thought 是什么、调了什么工具、结果是什么。

**验收标准**：
- [ ] 新增 SQLite 表 `agent_task_steps`，字段至少包含：`step_id, task_id, step_index, thought, tool_name, tool_params, tool_result, observation, status, started_at, finished_at, retry_count`
- [ ] `react_executor.py` 每执行一步，写入 `agent_task_steps`
- [ ] 步骤状态支持 `pending / running / succeeded / failed / skipped`
- [ ] 步骤失败时写入 `error` 字段和 `retry_count`
- [ ] 步骤记录在写入后立即 commit（不依赖循环结束后的批量写入）
- [ ] 前端任务面板可展开查看步骤详情

---

### R-LT02：步骤级断点恢复

**优先级**：P0（必须）

**描述**：长任务中断后，能从最后成功完成的步骤之后继续执行，而非从头重跑。恢复时重建 ReAct 循环上下文（已完成的 thought/observation 序列），跳过已成功步骤的工具调用。

**当前痛点**：
- `BackgroundRunner._execute_task()` 调用 handler 从头执行整个任务
- `TaskManager.recover_after_restart()` 只将 running 任务重置为 queued，不记录执行进度
- 没有 checkpoint 机制——重跑意味着重新调用 LLM、重新调用工具

**用户故事**：
- 作为用户，一个需要 20 步 ReAct 循环的长任务在第 15 步时因 LLM API 限流失败。恢复后系统从第 15 步重试，而非重跑前 14 步。

**验收标准**：
- [ ] `BackgroundRunner` 恢复任务时，先查询 `agent_task_steps` 获取最后成功步骤的 `step_index`
- [ ] 从 `step_index + 1` 开始执行，而非从 0 开始
- [ ] 恢复时重建 `messages` 列表：系统提示 + 已完成步骤的 thought/observation 摘要（不超过上下文窗口的 50%）
- [ ] 跳过已成功步骤的工具调用（不重复执行外部动作）
- [ ] 支持配置 `max_resume_attempts`（默认 3），超过后任务标记为 `dead_letter`
- [ ] 恢复过程记录 INFO 日志：`task_id=%s resume from step=%d`

---

### R-LT03：步骤级幂等标记

**优先级**：P0（必须——防止恢复时重复副作用）

**描述**：对于有外部副作用的工具调用（写文件、发送消息、调用外部 API），在执行前先检查该步骤是否已成功完成，避免恢复时重复执行。

**当前痛点**：
- 任务级 lease 互斥只能防止两个 worker 同时执行同一任务
- 没有机制判断"发送邮件"这一步在崩溃前是否已经执行成功
- 崩溃恢复场景下，最后一步可能处于"已执行但未记录成功"的中间态，恢复时可能重复执行

**用户故事**：
- 作为一个长任务，在第 10 步调用了"发送飞书通知"。崩溃后恢复，系统确认第 10 步已成功，跳过该步骤，从第 11 步继续。

**验收标准**：
- [ ] 工具清单中声明 `idempotent: true/false`（纯读工具为 true，写工具为 false）
- [ ] 非幂等工具调用前，检查 `agent_task_steps` 中同 `step_index` + `tool_name` + 相同 `tool_params` 哈希是否已有 `succeeded` 记录
- [ ] 若已成功：跳过执行，直接复用 `tool_result`，记录 `[SKIPPED - already completed]` 日志
- [ ] 若状态为 `running`（崩溃残留）：根据工具类型决定——纯读工具重试，写工具标记为 `failed` 并请求人工确认
- [ ] `ToolManifest` 新增 `idempotent` 字段（默认 false）

---

### R-LT04：外部事件驱动唤醒

**优先级**：P1（重要——从轮询升级为真正的事件驱动）

**描述**：支持 webhook 回调、用户回复、审批通过等外部事件唤醒等待中的长任务，替代当前的纯轮询模式。

**当前痛点**：
- `Scheduler` 使用 `asyncio.create_task` 轮询检查 `next_run_at`
- `BackgroundRunner` 使用 `_poll_loop` 轮询检查 queued 任务
- 审批通过后的重播依赖 `ApprovalLifecycleManager` 的内存回调（`replay_callback`），服务重启后回调丢失
- 没有 webhook 入口可以让外部系统通知 DocFlow "条件已满足，继续执行"

**用户故事**：
- 作为用户，我在飞书中回复"批准"后，等待中的长任务立即继续执行，无需等待下一次轮询周期。
- 作为外部系统，CI/CD 流水线完成后通过 webhook 通知 DocFlow，触发下一步文档生成任务。

**验收标准**：
- [ ] 新增 API 端点 `POST /api/tasks/{task_id}/events` 接收外部事件
- [ ] 事件模型：`{event_type, event_payload, timestamp, source}`
- [ ] 支持事件类型：`user_approved`, `user_replied`, `webhook_callback`, `condition_met`, `timer_fired`, `timeout`
- [ ] `Scheduler` 支持注册 webhook URL，到期时主动 POST 回调（而非仅内部触发）
- [ ] `ApprovalLifecycleManager` 的 `replay_callback` 持久化到 SQLite，服务重启后可恢复
- [ ] 事件驱动模式下，轮询降级为兜底机制（heartbeat 间隔延长到 600s）

---

### R-LT05：凭证生命周期管理

**优先级**：P1（重要——跨天任务特有风险）

**描述**：跨天任务可能跨越数小时甚至数天，期间外部 API 凭证（OAuth token、API key）可能过期。系统需在任务恢复前检测凭证有效性，必要时触发刷新或请求用户重新授权。

**当前痛点**：
- LLM API key 从环境变量读取，假设始终有效
- 飞书 adapter 的 token 管理在 `gateway/adapters/feishu.py` 中，没有统一的凭证过期检测
- 没有机制在任务恢复前检查"这个任务依赖的凭证是否还有效"

**用户故事**：
- 作为系统，一个跨天任务在恢复时检测到飞书 token 已过期，自动刷新后续执行，不中断任务。
- 作为用户，当一个任务需要的 OAuth 权限已过期时，系统在任务恢复前推送通知要求重新授权，而非直接失败。

**验收标准**：
- [ ] 新增 `CredentialManager` 类，统一管理 Agent 使用的外部凭证
- [ ] 凭证模型：`{credential_id, type (api_key/oauth_token), value, expires_at, refresh_url, owner_agent_id}`
- [ ] `BackgroundRunner` 恢复任务前，检查该任务关联的所有凭证是否有效
- [ ] OAuth token 过期：若配置了 `refresh_url`，自动尝试刷新；刷新失败则标记任务为 `blocked`，通知用户
- [ ] API key 过期/失效：标记任务为 `blocked`，通知用户更新
- [ ] 凭证刷新成功/失败记录审计日志

---

### R-LT06：长任务可见性与管理

**优先级**：P1（重要——运维和用户体验）

**描述**：为长任务提供完整的可观测性和管理能力：实时进度、步骤详情、预估剩余时间、手动暂停/恢复/取消、历史查询。

**当前痛点**：
- 前端 `TaskPanel.tsx` 只展示任务级状态（queued/running/succeeded/failed），无步骤进度
- 无法手动暂停运行中的长任务
- 没有预估剩余时间或进度百分比
- 没有按时间范围/状态/Agent 筛选任务历史的能力

**用户故事**：
- 作为用户，我能在工作台看到"文档合规审查"任务当前进度 60%（第 12/20 步），预估还需 3 分钟。
- 作为用户，我能手动暂停一个运行中的长任务，稍后恢复。
- 作为运维，我能查看过去 7 天所有失败的长任务及失败原因。

**验收标准**：
- [ ] 前端任务面板展示步骤进度条 + 当前步骤描述
- [ ] 支持手动暂停（`POST /api/tasks/{task_id}/pause`）和恢复（`POST /api/tasks/{task_id}/resume`）
- [ ] 支持手动取消（`POST /api/tasks/{task_id}/cancel`），取消时优雅终止（等待当前步骤完成或超时强制终止）
- [ ] `GET /api/tasks/{task_id}` 返回完整步骤列表和每步状态
- [ ] `GET /api/tasks` 支持筛选参数：`status`, `agent_id`, `created_after`, `created_before`, `limit`, `offset`
- [ ] 基于已完成步骤的平均耗时估算剩余时间（`estimated_remaining_seconds`）

---

### R-LT07：长任务上下文管理

**优先级**：P1（重要——上下文窗口有限但任务步数无限）

**描述**：跨天任务可能有几十甚至上百个 ReAct 步骤，不可能将所有步骤的完整 thought/observation 塞进 LLM 上下文。需要设计分层上下文策略：热上下文（最近 N 步完整保留）+ 温上下文（早期步骤摘要）+ 冷上下文（按需检索）。

**当前痛点**：
- `ContextCompactor` 处理的是单次请求内的消息窗口管理
- 没有针对长任务的多步骤上下文累积策略
- 如果不做管理，20 步以上的任务会超出上下文窗口导致截断或成本暴涨

**用户故事**：
- 作为系统，一个 50 步的长任务执行到第 30 步时，LLM 上下文包含：系统提示 + 最近 5 步完整 + 前 25 步摘要（约 2000 tokens），总共不超过 8000 tokens。

**验收标准**：
- [ ] 长任务上下文分层策略：热窗口（最近 5 步完整 thought/observation）、温窗口（前 5-25 步规则引擎生成的步骤摘要，不消耗 LLM token）、冷存储（全部步骤持久化在 SQLite 中，支持按需检索）
- [ ] 每完成一步，`ContextCompactor` 检查上下文是否超过 `max_context_tokens` 的 80%
- [ ] 超阈值时触发渐进压缩：先压缩最旧的热窗口步骤为摘要 → 合并温窗口摘要 → 将最旧的温窗口步骤移入冷存储
- [ ] 冷存储步骤通过 `agent_memory_search` 工具按需检索
- [ ] 压缩操作本身不消耗 LLM token（使用规则引擎生成步骤摘要模板）

---

## 3. 优先级汇总

| 编号 | 需求 | 优先级 | 依赖 |
|---|---|---|---|
| R-LT01 | ReAct 步骤级持久化 | P0（必须） | — |
| R-LT02 | 步骤级断点恢复 | P0（必须） | R-LT01 |
| R-LT03 | 步骤级幂等标记 | P0（必须） | R-LT01 |
| R-LT04 | 外部事件驱动唤醒 | P1（重要） | 已有 Scheduler/Gateway |
| R-LT05 | 凭证生命周期管理 | P1（重要） | 已有 Gateway |
| R-LT06 | 长任务可见性与管理 | P1（重要） | R-LT01 |
| R-LT07 | 长任务上下文管理 | P1（重要） | R-LT01, ContextCompactor |

```mermaid
flowchart TB
    LT01["R-LT01: 步骤级持久化"] --> LT02["R-LT02: 步骤级断点恢复"]
    LT01 --> LT03["R-LT03: 步骤级幂等标记"]
    LT01 --> LT06["R-LT06: 可见性与管理"]
    LT01 --> LT07["R-LT07: 上下文管理"]
    LT04["R-LT04: 事件驱动唤醒"]
    LT05["R-LT05: 凭证生命周期"]
```

---

## 4. 不做什么（明确边界）

| 不做的内容 | 原因 |
|---|---|
| 分布式任务调度（Celery/Temporal） | 当前单体架构足够，后续按需升级 |
| 跨实例任务迁移 | 当前单实例部署，无此需求 |
| LLM 上下文无限延长 | 不合乎成本/延迟约束，走分层上下文策略 |
| 通用回滚/补偿事务 | 只承诺步骤级幂等跳过，不回滚已执行的写操作 |
| 实时协作/多用户同时操作同一任务 | 不属于长任务系统范畴 |
