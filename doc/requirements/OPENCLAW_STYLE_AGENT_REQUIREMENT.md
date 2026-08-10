# DocFlow OpenClaw 式常驻助理能力 - 需求规格

日期：2026-06-11
状态：已校正；ATF 前置底座已完成，OpenClaw 主路线待实现

> 2026-07-28 存储更新：Gateway、Task、Scheduler 和审批状态当前写 MySQL 8.4；正文 SQLite 限制是历史基线。

> 文档定位：记录 DocFlow 从“文档/RAG 工作台”演进到“常驻个人助理 / Gateway 型 Agent”的能力缺口、需求拆解和验收线。
> 何时阅读：规划多渠道入口、常驻会话、主动任务、持久任务、安全执行、隔离 workspace 或插件生态时阅读。
> 不负责：不重复定义 ATF 已完成的工具注入、文件工具白名单、审批 API/UI、ContextCompactor 和 RAG metadata 底座；执行步骤看 `../plans/OPENCLAW_STYLE_AGENT_PLAN.md`。

---

## 1. 定位结论

DocFlow 当前已经具备较强的文档处理能力：上传解析、RAG、混合检索、Agent Memory、多 Agent、Critic/Supervisor/Synthesis、联网搜索、多模型基础设施、前端工作台等。

截至 2026-06-11，`AGENT_TOOLCHAIN_FOUNDATION` 已完成 OpenClaw 路线的前置底座：

- ToolManager 注入与懒创建 Agent 工具可见性。
- 文件工具进入 Agent 白名单，并可被 ReAct 调用。
- `PermissionGate` 支持 pending / approve / deny / replay-on-approve，前端有最小审批条。
- `ContextCompactor` 与 LLM 截断恢复底座。
- RAG metadata 合同与检索结果透传。
- per-request `webSearchEnabled` 控制。

因此，OpenClaw 式能力后续不应再把“文件工具白名单”和“审批 API/UI 最小闭环”当作未实现项。真正缺的是：

```text
Gateway + Channel + Session Binding + 持久任务 + 后台执行
  + 生产级安全治理 + Agent Workspace 隔离 + 主动调度 + 插件生命周期
```

本路线的核心目标是让 DocFlow 从“打开 Web 工作台后提问”升级为“可长期在线、从多个入口接收消息、持续做事、可安全执行动作”的常驻 Agent 系统。

---

## 2. 当前真实差距

| 方向 | OpenClaw 式目标 | DocFlow 当前状态 | 差距等级 |
|---|---|---|---|
| Gateway / 多渠道入口 | 飞书、Slack、企业微信、WebChat 等统一接入 | 主要仍是 FastAPI + React/Vite Web 工作台 | 严重 |
| Session Binding | 跨渠道、跨账号、跨群组映射到稳定 agent/session/workspace | 有 `conv_id` 和 memory，但缺 channel/account/sender/session 绑定 | 严重 |
| 入站队列 | 同一 session 串行执行，不同 session 并发 | 当前请求主要由 API 即时处理，缺统一 inbound queue | 严重 |
| 主动性 | heartbeat / cron / webhook 主动唤醒 agent | 基本被动响应；后台 worker 不等价于主动 Agent 调度 | 严重 |
| 持久任务 | 长任务可排队、恢复、查询、重试、取消 | Supervisor DAG 主要在内存中，缺 task store / runner / frontend task panel | 高 |
| Action loop | Agent 能安全执行文件、搜索、生成、导出等动作 | ATF 已完成工具可见性和审批最小闭环；仍需灰度回归、风险 manifest、持久审计和 scoped policy | 中 |
| 权限治理 | 高风险工具调用可审批、可审计、可撤销、可追责 | pending/approve/deny 已有；缺生产级审计存储、撤销语义、审批超时持久化、风险清单 | 高 |
| Agent 隔离 | 每个 agent 有独立 workspace/state/auth/session/tool allowlist | 目前仍是角色分类 + 内存 Agent 池，缺实例级 workspace 隔离 | 高 |
| Gateway 安全 | webhook 签名、token、去重、限流、附件限制、重放防护 | 尚未建立 channel 安全包络 | 高 |
| 插件生态 | 渠道、工具、技能、模型 provider 可插件化 | MCPToolManager 是内部注册，缺外部插件生命周期 | 中 |

---

## 3. 已完成前置与不再重复实现的内容

| 能力 | 当前状态 | 后续只需补强 |
|---|---|---|
| 文件工具白名单 | ATF 已完成 | 只补 agent/channel/session scoped allowlist |
| 权限 API/UI | ATF 已完成 pending / approve / deny / replay-on-approve 和最小前端审批条 | 只补持久审计、撤销语义、审批超时策略 |
| ReAct 工具调用链 | ATF 已完成可见性和文件工具调用回归 | 只补 `REACT_LOOP_ENABLED=1` 主链路灰度评测和生产 trace |
| Web Search 请求开关 | ATF 已完成请求级控制 | 后续纳入 Gateway/Session 权限策略 |
| RAG metadata | ATF 已完成 metadata 合同 | 后续由 Agentic RAG 继续做源验证/冲突/缺口 |

---

## 4. 需求列表

### R-OA00：ATF 交接与生产级边界确认

**优先级**：P0

**描述**：OpenClaw 路线开工前，先确认 ATF 已完成项不被重复实现，并把后续工作边界改为生产级安全、Gateway 和任务系统。

**验收标准**：
- [ ] 文档明确标注文件工具白名单、审批 API/UI、ToolManager 注入、ContextCompactor、metadata 合同已由 ATF 完成。
- [ ] `tests/test_agent_toolchain_foundation.py` 继续作为 OpenClaw P0 前置回归。
- [ ] OA-P0 不再重复定义“新增 pending/approve/deny API”这类 ATF 已完成任务。
- [ ] 计划中的 P0 工作聚焦 Gateway/Session、安全治理生产化和任务持久化前置。

### R-OA01：Gateway 与 Channel 抽象

**优先级**：P0

**描述**：新增统一的渠道网关层，把不同入口（WebChat、后续 Telegram/Slack/企业微信等）归一为同一种消息模型，再交给现有 AgentOrchestrator。

**验收标准**：
- [ ] 定义 `ChannelMessage`、`ChannelReply`、`ChannelSession`、`ChannelAccount`、`ChannelBinding` 数据模型。
- [ ] Web 工作台先迁移为第一个 channel adapter，而不是直接调用业务对话函数。
- [ ] 每条入站消息都带 `channel/account/sender/session_key/request_id`。
- [ ] Gateway 输入和回复有统一 trace id。
- [ ] 所有渠道消息进入统一 inbound queue，避免并发 agent run 互相踩状态。

### R-OA02：Session Binding 与跨渠道会话管理

**优先级**：P0

**描述**：建立“渠道账号/联系人/群组 -> agent/session/workspace”的绑定规则。用户从不同入口发消息时，系统能找到正确的 agent 和上下文。

**验收标准**：
- [ ] 新增 session resolver，根据 `channel + account + sender/group` 解析 `agent_id` 和 `conv_id`。
- [ ] 支持一对一会话、群聊提及触发、默认 agent 三种模式。
- [ ] 绑定规则持久化到 SQLite。
- [ ] 未授权 sender 默认拒绝或进入只读低权限模式。
- [ ] session binding 变更有审计日志。

### R-OA03：WebChat Adapter 迁移

**优先级**：P0

**描述**：不先接外部聊天平台，先把现有 Web 工作台改造成第一个 Gateway channel，以最低风险验证通道抽象。

**验收标准**：
- [ ] 保留现有 `/documents/chat` 对外行为兼容。
- [ ] 内部新增 `handle_channel_message()` 或等价入口，WebChat 也走该路径。
- [ ] WebChat 请求可生成 `ChannelMessage` 并解析到稳定 session。
- [ ] 迁移后前端用户体验不退化，sources/tool traces 不丢失。

### R-OA04：生产级 Action Governance

**优先级**：P0

**描述**：在 ATF 审批闭环基础上补齐生产级安全治理：风险声明、持久审计、撤销语义、审批超时、agent/channel/session scoped policy。

**验收标准**：
- [ ] 工具声明包含 `risk_level`、`read_write`、`requires_approval`、`concurrency_safe`、`allowed_agents`、`allowed_channels`。
- [ ] 审批请求包含工具名、参数摘要、影响范围、风险等级、创建人、session、超时时间。
- [ ] 审批、拒绝、自动拒绝、执行结果写入持久审计日志。
- [ ] 审批超时自动拒绝，并在服务重启后仍能生效。
- [ ] scoped allowlist 可按 agent/channel/session 过滤工具。
- [ ] deny list 覆盖系统目录、`.env`、`.git`、SSH key、浏览器凭证等敏感路径。

**撤销语义**：
- 未执行的 pending approval 可撤销。
- queued/running task 可取消。
- 已执行动作只有在工具显式提供 `undo_plan` 或可逆操作记录时才支持回滚；默认不承诺通用回滚。

### R-OA05：持久任务系统

**优先级**：P1

**描述**：把复杂 Agent 工作从一次请求内的内存 DAG 升级为可恢复、可查询、可重放的持久任务系统。首期固定使用 SQLite，避免 JSON 文件任务带来的并发锁、租约和一致性问题。

**验收标准**：
- [ ] 新增 SQLite `agent_tasks` 表，不使用 `.tasks/{task_id}.json` 作为首期主存储。
- [ ] 支持 `queued / running / blocked / succeeded / failed / cancelled / timed_out / dead_letter` 状态。
- [ ] 支持 `blocked_by` 依赖关系。
- [ ] 支持 worker lease / heartbeat，避免重启或多 worker 下重复执行。
- [ ] Supervisor 生成的 DAG 可持久化为任务。
- [ ] 服务重启后可恢复未完成任务。
- [ ] 前端能查看任务进度和失败原因。

### R-OA06：后台执行与完成通知

**优先级**：P1

**描述**：长任务不阻塞当前对话。任务完成后通过通知注入原 session，并可推送到发起渠道。

**验收标准**：
- [ ] 长任务可自动或显式进入后台执行。
- [ ] 后台任务完成后生成 `task_notification`，注入下一轮上下文。
- [ ] 任务完成/失败可通过 Web 工作台或 channel adapter 返回给用户。
- [ ] 后台任务失败支持重试策略和死信记录。

### R-OA07：Gateway 安全包络

**优先级**：P0（外部 channel 接入前必须完成）

**描述**：任何外部 channel adapter 接入前，Gateway 必须具备基础安全包络。

**验收标准**：
- [ ] webhook 请求支持签名校验或 token 校验。
- [ ] 入站消息有 `request_id/message_id` 去重，避免重复执行。
- [ ] 对 sender/channel 做 rate limit。
- [ ] 附件数量、大小、类型有上限。
- [ ] 支持重放攻击防护，过期 timestamp 被拒绝。
- [ ] 所有拒绝原因进入安全审计日志。

### R-OA08：隔离 Agent Workspace

**优先级**：P1

**描述**：把当前 General/Technical/Review 的“角色分类”升级为可隔离的 agent 实例：每个 agent 有 workspace、state、auth profile、session store 和工具 allowlist。

**验收标准**：
- [ ] 定义 `agent_id` 和 `agent_dir`。
- [ ] 每个 agent 有独立 `workspace/`、`sessions/`、`auth/`、`config.json`、`artifacts/`。
- [ ] 文件工具默认限制在当前 agent workspace。
- [ ] Windows 下防护 `..`、绝对路径、跨盘符、大小写绕过、symlink、junction。
- [ ] 不同 agent 的会话历史和 auth profile 默认不共享。
- [ ] 可通过配置显式共享部分只读资料或工具。

### R-OA09：Heartbeat 与 Cron 主动调度

**优先级**：P1

**描述**：支持主动唤醒 agent：heartbeat 用于“看看有没有需要提醒/继续的事”，cron 用于明确时间表任务。

**验收标准**：
- [ ] 新增 `agents/scheduler.py` 或独立 scheduler 服务。
- [ ] 支持一次性提醒和 cron 表达式。
- [ ] 定时任务持久化，跨重启保留。
- [ ] heartbeat 不创建后台任务记录，cron/background task 创建任务记录。
- [ ] 主动触发的消息进入同一 Gateway/Channel 队列。

### R-OA10：工具/插件生命周期

**优先级**：P2

**描述**：在现有 MCPToolManager 基础上建立插件化工具加载、启停、权限声明和能力卡片。

**验收标准**：
- [ ] 插件声明包含权限级别、读写类型、可并发性、风险等级。
- [ ] 插件加载失败不影响核心对话。
- [ ] 支持按 agent/channel/session 过滤工具。
- [ ] `/tools` 或 `/skills` 返回工具能力、风险和启用状态。

### R-OA11：自动化安全与评测

**优先级**：P1

**描述**：常驻 Agent 的风险高于文档问答，需要专门评测其“是否误执行、越权、无审批写文件、错误调用外部工具”。

**验收标准**：
- [ ] 增加 action-loop eval case：读文件、写文件、覆盖审批、拒绝越权、任务恢复、定时触发。
- [ ] 增加 prompt injection 防护 case：文档内容诱导删除文件、泄露 key、访问敏感路径。
- [ ] 增加 Gateway case：重复消息、未授权 sender、rate limit、附件限制。
- [ ] CI 至少覆盖权限门、工具白名单、session binding、workspace path guard。
- [ ] 关键 action trace 可回放。

---

## 5. 与现有路线的关系

| 现有路线 | 关系 |
|---|---|
| `AGENT_TOOLCHAIN_FOUNDATION_REQUIREMENT.md` | 已完成 OA 前置底座；OpenClaw 路线不重复实现 ATF，只在其上做生产化和常驻化。 |
| `MODEL_SWITCHING_REQUIREMENT.md` | 模型切换是体验增强，不是 OpenClaw 式差异化的第一优先级。AutoRouter/降级链应服务于任务质量和成本。 |
| `TOOL_USE_AND_PLANNING_REQUIREMENT.md` | R-TP01~03 已提供工具使用底座；R-TP04 动态重规划可作为持久任务系统的能力来源。 |
| `DOCUMENT_GENERATION_REQUIREMENT.md` | DG 的文件工具、权限、任务系统、后台执行、cron、workspace 与本路线高度重叠；本路线把它们提升为常驻助理底座。 |
| `CONTEXT_MEMORY_REQUIREMENT.md` | Agent Memory 自动注入、session 归档、scratchpad 是常驻 session 的上下文基础。 |
| `MULTI_AGENT_COLLABORATION_REQUIREMENT.md` | 当前多 Agent 是协作编排；R-OA08 需要进一步实现 agent 实例级隔离。 |
| `WEB_SEARCH_REQUIREMENT.md` / `FRESH_WEB_SEARCH_REQUIREMENT.md` | 联网搜索是 action loop 工具；外部搜索必须受 channel/session 权限与时效性证据约束。 |

---

## 6. 非目标

- 不直接复制 OpenClaw 的代码或配置格式。
- 不在第一阶段接入所有聊天平台；先以 WebChat adapter 验证 Gateway 抽象。
- 不在 Gateway 安全包络和生产级审计完成前开放高风险系统工具、浏览器凭证、邮件/日历写操作。
- 不把模型切换作为常驻助理路线的 P0。
- 不承诺所有已执行动作可通用回滚；只有工具提供可逆计划时才支持回滚。

---

## 7. 不允许遗漏的验收线

```text
1. 文档中必须区分“ATF 已完成前置底座”和“OpenClaw 主路线待实现”。
2. 多渠道入口必须先解决 session binding，不能把不同用户/群组消息混到同一上下文。
3. Gateway 队列必须避免同一 session 的多个 agent run 并发写状态。
4. 外部 channel 接入前必须具备签名/token、去重、限流、附件限制和重放防护。
5. Agent 写文件、覆盖文件、导出文件前必须经过权限门或明确低风险白名单。
6. 所有主动任务必须可追踪来源：谁创建、什么时候触发、由哪个 agent 执行、输出到哪里。
7. 每个隔离 agent 默认只能访问自己的 workspace 和 auth profile。
8. 持久任务首期使用 SQLite，并具备 lease/heartbeat，不能只用无锁 JSON 文件。
9. 任何功能缺少凭证、服务或权限时必须优雅降级，而不是请求 500。
```
