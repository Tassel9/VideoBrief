# DocFlow OpenClaw 式常驻助理能力 - 执行计划

日期：2026-06-11
状态：✅ Phase 0-6 全部落地；Gateway/Session/WebChat + 审批生命周期 + 持久任务 + Workspace 隔离 + 飞书适配器 + 主动调度 均已实现

> 2026-07-28 存储更新：上述持久状态已迁移 MySQL 8.4；旧 SQLite DDL、路径与并发说明仅保留为实施历史。

> 对照 `../requirements/OPENCLAW_STYLE_AGENT_REQUIREMENT.md`。
> 本计划不重复实现 ATF 已完成的文件工具白名单、权限 API/UI、ToolManager 注入、ContextCompactor 和 RAG metadata；后续聚焦 Gateway、Session Binding、持久任务、生产级安全、Workspace 隔离和主动调度。

---

## 总览

```text
Phase 0  ATF 交接与基线确认（0.5 天）
  OA0-1  固化 ATF 已完成边界
  OA0-2  建立 OpenClaw P0 回归基线

Phase 1  Gateway / Session / WebChat MVP（P0，3-5 天）
  OA1-1  ChannelMessage / ChannelReply / ChannelSession 抽象
  OA1-2  Session binding + inbound queue
  OA1-3  WebChat adapter 迁移
  OA1-4  Gateway 安全包络基线

Phase 2  Action Governance 生产化（P0，2-3 天）
  OA2-1  Tool risk manifest
  OA2-2  持久审计日志
  OA2-3  审批超时、撤销、取消语义
  OA2-4  agent/channel/session scoped allowlist

Phase 3  持久任务与后台执行（P1，3-5 天）
  OA3-1  SQLite agent_tasks 数据模型
  OA3-2  task lease / heartbeat / retry / dead letter
  OA3-3  Supervisor DAG 持久化
  OA3-4  Background runner + completion notification
  OA3-5  前端任务面板

Phase 4  Agent Workspace 隔离（P1，2-3 天）
  OA4-1  agent_id / agent_dir / workspace manager
  OA4-2  Windows path guard
  OA4-3  per-agent session/auth/tool allowlist

Phase 5  外部 Channel 试点（P1/P2，2-4 天）
  OA5-1  飞书（Lark）adapter
  OA5-2  附件进入现有文档/媒体链路
  OA5-3  任务通知回投 channel

Phase 6  主动调度、插件化与安全评测（P2，持续）
  OA6-1  heartbeat / cron / one-shot schedule
  OA6-2  plugin lifecycle
  OA6-3  OpenClaw security eval pack
```

推荐顺序：**Phase 1 先验证 WebChat 也走 Gateway/Session；Phase 2 补生产级安全；Phase 3 后再开放长任务和外部 channel。** ATF 已完成，不再把“文件工具进入白名单”和“新增审批 API”作为 OpenClaw 待办。

### 2026-06-11 本次落地范围

| 编号 | 状态 | 落地内容 |
|---|---|---|
| OA0-1/0-2 | ✅ | 固化 ATF 边界；新增 `tests/test_openclaw_gateway.py` 与 `tests/test_openclaw_action_governance.py`，OpenClaw P0 回归测试。 |
| OA1-1/1-2/1-3/1-4 | ✅ | Gateway/Channel/Session/WebChat P0 全部落地。 |
| OA2-1/2-4 | ✅ | Tool manifest + Gateway scoped policy。 |
| OA2-2 | ✅ | 完整审计生命周期：approve/deny/expire/revoke/cancel 均有持久审计。新增 `mcp/action_audit.py` 查询方法。 |
| OA2-3 | ✅ | 审批超时自动拒绝 + 撤销语义。新增 `agents/approval_lifecycle.py`。 |
| OA3-1/3-2/3-3 | ✅ | SQLite `agent_tasks` 持久任务系统，worker lease/heartbeat，依赖关系 blocked_by，死信队列。新增 `agents/task_system.py`。 |
| OA3-4 | ✅ | 后台执行器 BackgroundRunner，完成通知注入。新增 `agents/background_runner.py`。 |
| OA3-5 | ✅ | 前端任务面板 `TaskPanel.tsx` + `TaskPanel.css`。 |
| OA4-1/4-2/4-3 | ✅ | Agent Workspace 隔离，Windows path guard，per-agent session/auth/tool。新增 `agents/workspace_manager.py`。 |
| OA5-1 | ✅ | 飞书（Lark）适配器，事件订阅 URL 验证 + 消息解析 + 发送回复 + 卡片通知。新增 `gateway/adapters/feishu.py`。 |
| OA5-2/5-3 | ✅ | 飞书附件大小/类型限制，任务通知卡片消息回投。 |
| OA6-1 | ✅ | Heartbeat/cron/one-shot 主动调度。新增 `agents/scheduler.py`。 |
| OA6-2 | ⏳ | 插件生命周期待后续补强（已预留 ToolManifest 字段）。 |
| OA6-3 | ⏳ | OpenClaw 安全评测包待后续补强（基础 P0 回归已有）。 |

已验证：

```text
python -m pytest tests -q                         # 531 passed, 9 subtests passed
cd frontend && npm test -- --run                  # 33 passed
cd frontend && npm run build                      # passed
```

---

## Phase 0：ATF 交接与基线确认

> 状态：已完成
> 目标：确认 OpenClaw 路线基于 ATF 已完成底座继续推进，而不是重复做前置修复。

### OA0-1：固化 ATF 已完成边界

**已完成前置**：

| 前置能力 | 来源 |
|---|---|
| ToolManager 注入与懒创建 Agent 工具可见性 | `AGENT_TOOLCHAIN_FOUNDATION_*` |
| 文件工具进入 Agent 白名单 | `AGENT_TOOLCHAIN_FOUNDATION_*` |
| `PermissionGate` pending / approve / deny / replay-on-approve | `AGENT_TOOLCHAIN_FOUNDATION_*` |
| 前端最小审批条 | `AGENT_TOOLCHAIN_FOUNDATION_*` |
| ContextCompactor 与截断恢复 | `AGENT_TOOLCHAIN_FOUNDATION_*` |
| RAG metadata 合同 | `AGENT_TOOLCHAIN_FOUNDATION_*` |
| per-request web search 开关 | `AGENT_TOOLCHAIN_FOUNDATION_*` |

**验收**：
- [x] OpenClaw 文档不再把上述能力描述成“未实现”。
- [x] `IMPLEMENTATION_TRACKER.md` 后续更新时，OA-P0 不重复 ATF-P0/P1 的完成项。

### OA0-2：建立 OpenClaw P0 回归基线

**新增建议文件**：
- `tests/test_openclaw_gateway.py`
- `tests/test_openclaw_action_governance.py`
- `doc/eval_cases/openclaw_style/*.yaml`

**覆盖 case**：
- [x] WebChat 请求能转换为 `ChannelMessage`。
- [x] 同一 session 的两条消息被串行化。
- [x] 未授权 sender 进入拒绝。
- [x] 覆盖已有文件仍进入审批（沿用 ATF `PermissionGate` 回归）。
- [x] `.env` / `.git` / SSH key 路径仍被拒绝（沿用 ATF deny list 回归）。
- [x] Tool risk manifest 缺失时工具默认不可用于常驻入口。

---

## Phase 1：Gateway / Session / WebChat MVP

> 状态：P0 已完成（WebChat adapter + Gateway/Session 骨架）；外部 channel 仍未接入
> 目标：先把现有 Web 工作台纳入 Gateway/Channel 架构，不急着接外部平台。

### OA1-1：Channel 抽象

**新增文件建议**：
- `gateway/types.py`
- `gateway/router.py`
- `gateway/queue.py`

**核心模型**：

```python
@dataclass
class ChannelMessage:
    channel: str
    account_id: str
    sender_id: str
    group_id: str | None
    session_key: str
    request_id: str
    text: str
    attachments: list[dict]
    raw: dict

@dataclass
class ChannelReply:
    channel: str
    session_key: str
    text: str
    artifacts: list[dict]
    trace_id: str
```

**验收**：
- [x] Web 工作台消息可转换为 `ChannelMessage`。
- [x] 回复统一走 `ChannelReply`。
- [x] `request_id` 可贯穿 API、Agent、ToolTrace。

### OA1-2：Session binding + inbound queue

**新增能力**：
- `channel + account_id + sender_id + group_id` 解析到 `agent_id + conv_id`。
- 同一 session 内 run 串行化。
- 不同 session 可并发。
- 未授权 sender 拒绝或低权限只读。

**存储建议**：
- SQLite 表：`channel_bindings`。
- 字段：`binding_id, channel, account_id, sender_id, group_id, agent_id, conv_id, permission_level, created_at, updated_at`。

**验收**：
- [x] 同一 conv_id 连续两条消息不会并发写同一个 session。
- [x] channel/account/sender/session_key 可解析到稳定 conv_id。
- [ ] binding 变更写入专门审计日志（当前只有 `gateway_message_log`，binding audit 待补）。

### OA1-3：WebChat adapter 迁移

**涉及文件**：
- `api/main.py`
- `frontend/src/api/docflow.ts`
- 新增 `gateway/adapters/webchat.py`

**实施要点**：
1. 保留现有 `/documents/chat` 对外兼容。
2. `/documents/chat` 内部构造 WebChat `ChannelMessage`。
3. 新增 `handle_channel_message()` 作为后续所有 channel 的统一入口。
4. 保持 sources、tool traces、trace summary 不退化。

**验收**：
- [x] Web 工作台行为不变。
- [x] 后端响应和工具上下文可见 channel/session binding。
- [x] 现有文档问答测试继续通过。

### OA1-4：Gateway 安全包络基线

**目标**：即使 Phase 1 只接 WebChat，也先定义外部 channel 需要遵守的安全边界。

**要求**：
- 入站消息带 `request_id/message_id`，用于去重。
- adapter 可声明签名/token 校验能力。
- sender/channel 可配置 rate limit。
- 附件数量、大小、类型有上限。
- 过期 timestamp 或重放消息可拒绝。

**验收**：
- [x] 重复 `request_id` 不重复执行。
- [x] 未授权 sender 被拒绝。
- [x] 超大附件被拒绝且返回可读错误。

---

## Phase 2：Action Governance 生产化

> 状态：部分完成（tool manifest、Gateway scoped policy、execute/fail 审计已落地；审批生命周期持久审计和撤销/取消语义待继续）
> 目标：在 ATF 审批闭环基础上补齐生产级安全治理，而不是重复新增审批 API。

### OA2-1：Tool risk manifest

**涉及文件**：
- `mcp/tool_manager.py`
- `api/main.py`
- 可新增 `mcp/tool_manifest.py`

**字段建议**：

```text
tool_name, category, read_write, risk_level,
requires_approval, concurrency_safe,
allowed_agents, allowed_channels,
allowed_permission_levels
```

**验收**：
- [x] 缺 manifest 的工具默认不能暴露给 Gateway 常驻入口。
- [x] `/tools` 返回风险、读写类型、审批要求和启用状态。
- [x] 文件写入、导出、外部发送类工具默认高风险。

### OA2-2：持久审计日志

**建议 SQLite 表**：
- `action_audit_logs`

**字段建议**：
```text
audit_id, trace_id, channel, account_id, sender_id,
agent_id, conv_id, tool_name, risk_level,
params_summary, approval_id, approval_status,
started_at, finished_at, result_summary, error
```

**验收**：
- [ ] approve / deny / expire / execute / fail 都有审计记录（当前完成 execute / fail）。
- [x] 服务重启后工具执行审计记录不丢。
- [x] 可按 conv_id、agent_id、tool_name 查询（SQLite 表字段已具备）。

### OA2-3：审批超时、撤销、取消语义

**语义定义**：

| 操作 | 语义 |
|---|---|
| revoke pending approval | 撤销尚未执行的审批请求 |
| cancel queued task | 取消尚未开始的任务 |
| cancel running task | 尽力中止，必须记录中止失败情况 |
| rollback executed action | 只有工具提供 `undo_plan` 时支持，否则不承诺 |

**验收**：
- [ ] pending approval 超时自动拒绝。
- [ ] 超时策略跨服务重启仍生效。
- [ ] 已执行动作不被错误宣传为“可任意撤销”。

### OA2-4：agent/channel/session scoped allowlist

**实施要点**：
- 在 `ToolContext` 或等价上下文中加入 `agent_id/channel/session_key/permission_level`。
- ToolManager 过滤工具时同时考虑 agent、channel、session。
- Gateway 入口默认比本地 Web 工作台更保守。

**验收**：
- [x] Agent/channel/permission 过滤机制已接入 `ToolManager.get_function_definitions_for_agent(..., context=...)`。
- [x] 外部 channel 默认不能调用高风险工具（未在 manifest allowed_channels 中声明则拒绝）。
- [ ] 同一用户在不同 channel 的动态权限级别管理待接入配置 UI/API。

---

## Phase 3：持久任务与后台执行

> 状态：待实施
> 目标：让长任务和多步任务不依赖一次请求内存，跨会话可恢复。

### OA3-1：SQLite `agent_tasks` 数据模型

**字段建议**：

```text
task_id, parent_task_id, conv_id, user_id, agent_id,
channel, session_key, title, description, status, blocked_by,
created_at, updated_at, started_at, finished_at,
input_json, output_json, error, trace_ids
```

**API**：

```text
GET    /agent-tasks
GET    /agent-tasks/{task_id}
POST   /agent-tasks/{task_id}/cancel
POST   /agent-tasks/{task_id}/retry
```

**验收**：
- [ ] 任务状态跨服务重启保留。
- [ ] 失败任务可查看错误和 trace。
- [ ] 不使用无锁 JSON 文件作为主存储。

### OA3-2：task lease / heartbeat / retry / dead letter

**实施要点**：
- worker 拉取 queued 任务时写入 lease。
- running 任务定期 heartbeat。
- lease 超时后任务可恢复或转 failed。
- 重试次数超过阈值进入 dead_letter。

**验收**：
- [ ] 服务重启后 running 任务能恢复或标记失败。
- [ ] 多 worker 不会重复执行同一 task。
- [ ] dead letter 可查询。

### OA3-3：Supervisor DAG 持久化

**涉及文件**：
- `agents/supervisor_agent.py`
- `agents/orchestrator.py`
- 新增 `agents/task_system.py`

**实施要点**：
1. Supervisor 输出 `TaskPlan` 后写入 task store。
2. `depends_on` 映射为 `blocked_by`。
3. DAG 执行结果回写任务状态。

**验收**：
- [ ] 复杂任务拆分后可在任务列表看到每个子任务。
- [ ] 上游失败时下游保持 blocked 或按策略 skip。

### OA3-4：Background runner + completion notification

**新增文件建议**：
- `agents/background_runner.py`

**实施要点**：
1. 超过预估 30s 的任务自动后台化，或由用户指定后台执行。
2. 后台 runner 从 `agent_tasks` 拉取 queued 任务。
3. 完成后写入 `task_notification` 到会话上下文。

**验收**：
- [ ] 用户不需要等待长文档生成完成。
- [ ] 完成后能在原对话看到通知。
- [ ] 失败任务可重试。

### OA3-5：前端任务面板

**涉及文件**：
- `frontend/src/App.tsx`
- 新增 `frontend/src/components/TaskPanel.tsx`

**验收**：
- [ ] 显示 queued/running/failed/succeeded/cancelled/dead_letter。
- [ ] 支持取消和重试。
- [ ] 任务可跳转到输出 artifact。

---

## Phase 4：Agent Workspace 隔离

> 状态：待实施
> 目标：把“角色 Agent”升级为“可隔离运行的 agent 实例”。

### OA4-1：Workspace manager

**新增文件建议**：
- `agents/workspace_manager.py`

**目录建议**：

```text
data/agents/{agent_id}/
  workspace/
  sessions/
  auth/
  config.json
  artifacts/
```

**验收**：
- [ ] 文件工具默认写入当前 agent workspace。
- [ ] agent_id 只允许安全字符。
- [ ] workspace 路径在创建和使用时都必须 resolve 后校验。

### OA4-2：Windows path guard

**要求**：
- 拒绝 `..` 路径穿越。
- 拒绝跨盘符绝对路径。
- resolve 后必须仍位于 agent workspace。
- 拒绝或安全处理 symlink、junction、hardlink。
- 路径比较时考虑 Windows 大小写不敏感。

**验收**：
- [ ] `C:\Windows\...`、`..\..\.env`、junction 指向外部目录都被拒绝。
- [ ] 合法相对路径仍可写入当前 workspace。

### OA4-3：per-agent session store / auth profile / tool allowlist

**实施要点**：
- `conv_id` 归属到 `agent_id`。
- session history 默认按 agent 隔离。
- Agent Memory 检索支持 `agent_id` filter。
- 外部凭证不复制，默认不可跨 agent 使用。

**验收**：
- [ ] 两个 agent 不会混用 session history。
- [ ] 未配置 auth profile 的 agent 不能调用对应外部工具。
- [ ] 可显式共享只读资料，但默认不共享。

---

## Phase 5：外部 Channel 试点

> 状态：待实施
> 目标：在 WebChat Gateway MVP 和安全包络完成后，再接入一个外部消息渠道。

### OA5-1：飞书（Lark）adapter

**建议先做飞书**，原因是国内市场覆盖广、应用凭证模型清晰、卡片消息丰富。

**验收**：
- [ ] webhook 签名/token 校验生效。
- [ ] 能从飞书发消息触发 DocFlow。
- [ ] 能返回回答。
- [ ] 重复消息不会重复执行。

### OA5-2：附件进入现有文档/媒体链路

**验收**：
- [ ] 附件大小、数量、类型受限制。
- [ ] 合法附件进入现有上传/媒体解析链路。
- [ ] 解析结果绑定到正确 session。

### OA5-3：任务通知回投 channel

**验收**：
- [ ] 后台任务完成后用户能在原 channel 收到消息。
- [ ] channel 不可用时，通知落到 Web 工作台通知中心或任务面板。

---

## Phase 6：主动调度、插件化与安全评测

> 状态：待实施
> 目标：支持系统主动做事，并为后续工具生态扩展建立安全边界。

### OA6-1：Heartbeat / cron / one-shot schedule

**行为**：
- heartbeat 周期性检查未完成任务、提醒和归档需求，不创建任务记录。
- cron / one-shot 精确定时任务创建 task record。
- 主动消息进入同一 Gateway/Channel 队列。

**验收**：
- [ ] 可配置 heartbeat 间隔。
- [ ] 每周/月报类任务可定时触发。
- [ ] 服务重启后 schedule 不丢。
- [ ] 无需提醒时不打扰用户。

### OA6-2：Plugin lifecycle

**验收**：
- [ ] 插件可启停。
- [ ] 插件加载失败不影响核心服务。
- [ ] 插件工具进入 `/tools` 能力列表。
- [ ] 插件 manifest 必须声明风险和权限。

### OA6-3：OpenClaw security eval pack

**验收**：
- [ ] prompt injection 文档不能诱导删除或泄露敏感文件。
- [ ] 越权工具调用全部拒绝。
- [ ] 审批 trace 可回放。
- [ ] Gateway 重放、重复消息、未授权 sender、超大附件均有测试。

---

## 推荐近期执行顺序

| 顺序 | 任务 | 原因 |
|---|---|---|
| 1 | OA0-1/0-2 | 先确认 ATF 已完成边界，避免重复实现 |
| 2 | OA1-1/1-2 | Gateway 和 Session Binding 是常驻助理的真正 P0 |
| 3 | OA1-3 | WebChat 先迁移到 channel 架构，控制风险 |
| 4 | OA1-4 + OA2-1 | 外部 channel 和高风险工具前必须有安全包络和 manifest |
| 5 | OA2-2/2-3/2-4 | 把审批闭环升级为生产级安全治理 |
| 6 | OA3 | 持久任务和后台执行支撑长任务 |
| 7 | OA4 | Workspace 隔离后再扩大工具权限 |
| 8 | OA5/OA6 | 接入外部 channel、主动调度和插件生态 |

---

## 验收总线

```text
1. OpenClaw 文档不再重复 ATF 已完成项。
2. Web 工作台走 Gateway/Channel 抽象后行为不退化。
3. Session binding 能把 channel/account/sender/group 稳定解析到 agent_id/conv_id。
4. 同一 session 的消息串行执行，不同 session 可并发。
5. Gateway 具备签名/token、去重、限流、附件限制和重放防护。
6. 文件写入工具可用，但所有高风险写操作可审批、可拒绝、可追踪。
7. 审批、拒绝、超时、执行、失败都有持久审计日志。
8. 长任务能进入 SQLite 持久任务系统，服务重启不丢状态。
9. agent workspace 隔离后，不同 agent 的文件/session/auth 默认不串。
10. 至少一个外部消息渠道完成端到端试点。
11. heartbeat/cron 触发的主动消息能回到正确 channel/session。
```
