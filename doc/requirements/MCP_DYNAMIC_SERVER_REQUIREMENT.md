# DocFlow MCP 动态服务接入 — 需求规格

日期：2026-06-12

> 文档定位：定义 DocFlow 动态连接外部 MCP Server 的目标、边界、优先级和验收标准。
> 实现方案见 `../plans/MCP_DYNAMIC_SERVER_PLAN.md`。
> 规范基线：以官方 MCP `2025-11-25` latest stable 规范为准；`learn-claude-code/s19_mcp_plugin` 只作为架构对照，不作为协议细节依据。
> 实现状态：已完成。2026-06-12 已落地 stdio MCP Client、registry-only `connect_mcp`、会话隔离代理工具、审批 replay、Agent 动态刷新、AgentCard 暴露、Streamable HTTP transport 基础、运行门禁和单元测试。

参考资料：

- MCP 2025-11-25 Specification: https://modelcontextprotocol.io/specification/2025-11-25
- MCP Lifecycle: https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle
- MCP Transports: https://modelcontextprotocol.io/specification/2025-11-25/basic/transports
- MCP Tools: https://modelcontextprotocol.io/specification/2025-11-25/server/tools

---

## 0. 实施状态

| 需求 | 状态 | 落地说明 |
|---|---|---|
| R-MCP01 | 已完成 | `mcp/mcp_client.py` 实现 2025-11-25 stdio newline JSON-RPC、initialize、tools/list 分页、tools/call、list_changed 通知、超时 cancellation 和断开清理 |
| R-MCP02 | 已完成 | `MCPToolManager.register_mcp_meta_tools()` 注册 `connect_mcp` / `list_mcp_servers` / `disconnect_mcp_server`；默认 registry-only，ad-hoc command 默认关闭 |
| R-MCP03 | 已完成 | `normalize_mcp_public_name()` 生成 `mcp__{server}__{tool}`，非法字符替换、超长 hash 截断、原始 tool name 单独保存 |
| R-MCP04 | 已完成 | `BaseAgent.handle()` 和 `_handle_react()` 请求时动态刷新工具；`get_function_definitions_for_agent(..., context)` 按 scope 过滤 `mcp_external` |
| R-MCP05 | 已完成 | MCP management/external 工具接入 `ToolManifest`、`ApprovalLifecycleManager`、approve replay 和 `ActionAuditLogger` |
| R-MCP06 | 已完成 | `mcp/mcp_transport_http.py` 支持 Streamable HTTP POST、SSE 解析、GET stream、`MCP-Session-Id`、`MCP-Protocol-Version` 和 JSON-RPC response 回传 |
| R-MCP07 | 已完成 | `AgentCard.to_dict()` 输出 `mcp_servers`；A2A API 支持 `user_id` / `conv_id` / `session_key` 查询当前会话 MCP 状态 |
| R-MCP08 | 已完成 | `MCP_ENABLED` kill switch、资源上限、idle cleanup、lifespan shutdown 全量断开、mock MCP fixture 和全量测试门禁已落地 |

验证命令：

```powershell
python -m pytest
```

结果：`607 passed, 9 subtests passed`。

---

## 1. 需求背景

### 1.1 对照分析结论

经与 learn-claude-code s19（MCP Plugin）和官方 MCP 规范对照，DocFlow 当前工具体系存在以下结构性差距：

| 维度 | 目标能力 | DocFlow 现状 | 差距等级 |
|---|---|---|---|
| 外部服务接入 | Agent 可在运行时连接外部 MCP Server，复用其工具 | 工具主要在启动时静态 `register()` | 严重 |
| 工具发现 | MCP client 通过 `tools/list` 自动发现工具，支持分页和变更通知 | 无 MCP 工具发现协议 | 严重 |
| stdio transport | 使用 UTF-8、newline-delimited JSON-RPC 消息与子进程通信 | 无 MCP transport 层 | 严重 |
| Streamable HTTP | 可扩展到当前规范的 HTTP POST/GET + 可选 SSE transport | 旧方案误写为 HTTP/SSE | 高 |
| 命名空间隔离 | 外部工具以 `mcp__{server}__{tool}` 暴露给 LLM，避免冲突 | 扁平工具名 | 高 |
| 会话隔离 | MCP 连接和外部工具默认只在当前会话/对话可见 | 原方案使用全局 `_mcp_clients`，有跨会话泄漏风险 | 严重 |
| 权限审批 | `connect_mcp` 和危险 MCP 工具在执行前触发统一审批 | `ToolManifest.requires_approval` 目前主要是元数据，未被 `MCPToolManager.call()` 统一拦截 | 严重 |
| 工具执行健壮性 | 外部工具复用现有超时、熔断、审计、降级框架 | 已有 CircuitBreaker / TTL Cache / ActionAuditLogger，可复用 | 中 |

### 1.2 核心问题

DocFlow 如果接入 GitHub、Notion、Jira、数据库等外部系统，现在通常要手写一套 handler、schema、manifest 和测试。MCP 的价值是让外部系统自行实现 Server，DocFlow 只实现一次 MCP Client、工具包装和权限治理，即可复用外部工具生态。

本需求不能只做“能跑通 stdio demo”。还必须解决以下问题：

1. 协议必须对齐当前官方规范，不能沿用旧版 `Content-Length` framing 或旧 HTTP+SSE 叫法。
2. 动态接入必须按会话隔离，不能把某个用户连接的外部服务暴露给其他会话。
3. 允许 Agent 传入任意 `command` 启动子进程风险很高，默认必须走后端受信任 server registry。
4. MCP tool annotations 来自外部 Server，不能天然信任；危险程度必须本地保守判定。
5. `requires_approval=True` 必须有真实执行拦截和审批记录，不能只停留在 manifest 字段。

---

## 2. 需求列表

### R-MCP01：标准 MCP Client（stdio，P0）

**优先级**：P0（必须）

**描述**：新增 `DocFlowMCPClient`，按 MCP 2025-11-25 生命周期与 stdio transport 规范连接外部 MCP Server，完成初始化、工具发现、工具调用、超时和关闭。

**验收标准**：

- [x] 新增 `mcp/mcp_client.py`，包含 `DocFlowMCPClient`、`MCPTransport`、`StdioTransport`、`MCPProtocolError`。
- [x] 默认协议版本为 `2025-11-25`，可配置支持版本列表；`initialize` 后若服务端返回不支持版本，客户端断开并返回明确错误。
- [x] stdio transport 使用 UTF-8 newline-delimited JSON-RPC；不得使用 `Content-Length` header framing。
- [x] 子进程 stdout 只读取 MCP JSON-RPC 消息；stderr 可采集为日志，但不能仅因 stderr 有内容判定失败。
- [x] 实现 `initialize` 请求和 `notifications/initialized` 通知。
- [x] 实现 `tools/list`，支持 `cursor` / `nextCursor` 分页，直到拿完整工具列表。
- [x] 实现 `tools/call`，支持返回 `content`、`structuredContent`、`isError`；非 text content 不得静默丢弃。
- [x] 支持 `notifications/tools/list_changed`：服务端声明 `tools.listChanged` 时，收到通知后刷新该 server 的工具定义。
- [x] 请求必须按 JSON-RPC `id` 做响应关联，能处理通知或非当前请求响应；不得假设“发送一个请求后下一条消息一定是对应响应”。
- [x] 所有请求有可配置超时（默认 30s）；超时后停止等待，并尽量发送 cancellation notification。
- [x] 连接生命周期完整：connect / disconnect / reconnect；disconnect 按 stdio 规范先关闭 stdin，再等待退出，超时后 terminate/kill。

### R-MCP02：受控 `connect_mcp` 工具（P0）

**优先级**：P0（必须）

**描述**：注册 `connect_mcp` 为 Agent 可见工具，使 Agent 可按需连接外部 MCP Server。默认只允许连接后端配置好的 server；开发模式可开启 ad-hoc command，但必须显式配置并强制审批。

**验收标准**：

- [x] `connect_mcp` 对 `general` / `technical` Agent 可见；`review` / `escalation` 默认不可见。
- [x] 默认工具参数只要求 `server_name`，可选 `transport`；`command` / `args` 仅在 `MCP_ALLOW_ADHOC_COMMANDS=true` 时出现在 schema 中。
- [x] 后端新增受信任 MCP server registry（例如 `config/mcp_servers.json` 或环境变量），保存 `server_name`、transport、command、args、env var 名称白名单、allowed_agents。
- [x] Agent/tool 参数不得携带明文 secret；env 只能从后端环境变量名白名单读取。
- [x] `connect_mcp` 本身 `risk_level="high"`、`requires_approval=True`，执行前必须经过统一审批。
- [x] 连接成功后，当前会话可见工具列表新增该 server 的 `mcp__{server}__{tool}` 工具。
- [x] 同一会话重复连接同一 `server_name` 幂等返回已有连接与工具列表，不启动重复进程。
- [x] 不同会话的 MCP 连接隔离；一个会话连接的外部工具不得出现在另一个会话的 `get_function_definitions_for_agent()` 结果中。
- [x] 连接失败返回明确错误类型：配置不存在、命令未允许、进程启动失败、握手失败、协议版本不兼容、工具发现超时。
- [x] 提供 `list_mcp_servers`，只列出当前会话可见的 MCP Server 和工具。
- [x] 提供 `disconnect_mcp_server`，断开当前会话内指定 server；无其他会话使用该 server/tool 时再移除全局代理工具。

### R-MCP03：MCP 工具命名与模型兼容（P1）

**优先级**：P1（重要）

**描述**：所有外部 MCP 工具以 `mcp__{normalized_server}__{normalized_tool}` 暴露给 LLM，避免与内置工具冲突，并保证兼容现有 OpenAI/DeepSeek function calling 工具名约束。

**验收标准**：

- [x] 原始 MCP tool name 和暴露给模型的 tool name 分开保存。
- [x] 模型侧名称统一为 `mcp__{server}__{tool}`；非 `[a-zA-Z0-9_-]` 字符替换为 `_`。
- [x] 名称过长时使用稳定 hash 后缀截断，避免超过模型 provider 限制。
- [x] 同一 server 内规范化后发生冲突时，使用短 hash 后缀保证唯一。
- [x] 内置工具命名不受影响。
- [x] 工具描述追加来源标识 `(via {server_name} MCP)`，但风险判定不能只依赖描述文本。

### R-MCP04：工具池动态刷新与会话过滤（P1）

**优先级**：P1（重要）

**描述**：`connect_mcp` 成功后，ReAct 循环下一步应能感知当前会话新增工具；其他会话不可见。

**验收标准**：

- [x] `BaseAgent.handle()` 进入 ReAct 的判断改为请求时实时检查工具，而不是只看注入时缓存的 `_available_tools`。
- [x] `BaseAgent._handle_react()` 每一步重新调用 `_tools_for_request(req)`，而不是循环前固定一次。
- [x] `MCPToolManager.get_function_definitions_for_agent(agent_type, context)` 对 `mcp_external` 工具按 `session_key` / `conv_id` / `user_id` 组成的 scope 过滤。
- [x] `connect_mcp` 调用成功后，同一 ReAct 循环下一次 LLM 调用能看到新增工具。
- [x] `disconnect_mcp_server` 后，后续步骤不再看到该 server 的工具。
- [x] 工具刷新不依赖全局重启，不要求重建 `AgentOrchestrator`。

### R-MCP05：MCP 权限、审批与审计（P1）

**优先级**：P1（重要）

**描述**：外部 MCP 工具复用 DocFlow 的 `ToolManifest`、审批生命周期和 `ActionAuditLogger`。必须有执行前拦截，而不是只展示元数据。

**验收标准**：

- [x] 外部 MCP 工具自动创建 `ToolManifest(category="mcp_external")`。
- [x] 默认外部 MCP 工具 `risk_level="medium"`、`requires_approval=True`，除非本地 trusted registry 明确将该 server/tool 标为只读可信。
- [x] 优先读取 MCP `ToolAnnotations`（`readOnlyHint`、`destructiveHint`、`idempotentHint`、`openWorldHint`）和 registry policy；描述中的 `(readOnly)` / `(destructive)` 仅作为兜底信号。
- [x] 外部 MCP annotations 一律视为不可信输入；危险工具不能因为自称 read-only 就绕过审批。
- [x] `MCPToolManager.call()` 或专用 wrapper 在执行 `mcp_management` / `mcp_external` 工具前检查 `manifest.requires_approval`。
- [x] 审批请求写入 `ApprovalLifecycleManager`，并进入 `ActionAuditLogger`；批准/拒绝/超时/撤销均可审计。
- [x] 用户批准 `connect_mcp` 后，视为本会话对该 MCP Server 工具暴露的同意；高风险/写入类工具仍需按 manifest 触发逐次审批。
- [x] 审批通过后的 replay 能执行原工具；对于 `connect_mcp`，批准后完成连接，下一轮对话可见新增工具。
- [x] readonly 权限级别不得执行 `connect_mcp` 或非只读外部 MCP 工具。
- [x] MCP 工具调用的参数、server_name、scope、审批 ID、执行状态都写入审计日志。

### R-MCP06：Streamable HTTP Transport（P2）

**优先级**：P2（可选）

**描述**：在 stdio transport 稳定后，支持当前 MCP 规范的 Streamable HTTP transport。旧 HTTP+SSE 只作为兼容模式，不作为新实现主路径。

**验收标准**：

- [x] 新增 HTTP transport，客户端向单一 MCP endpoint 发送 HTTP POST JSON-RPC 请求。
- [x] 请求包含 `Accept: application/json, text/event-stream`。
- [x] 支持服务端返回 `application/json` 单响应或 `text/event-stream` SSE 流；SSE 内可能包含通知、请求和最终响应。
- [x] 支持可选 HTTP GET 建立 server-to-client SSE 流；若服务端通过 SSE 发起 JSON-RPC request，客户端必须能通过 HTTP POST 回传 response。
- [x] 支持 `MCP-Session-Id`，并在后续请求携带。
- [x] 支持 `MCP-Protocol-Version` header。
- [x] 支持认证头配置，但 token 只来自后端配置或环境变量，不暴露给 Agent prompt。
- [x] 明确旧 HTTP+SSE transport 为兼容项，默认不启用。

### R-MCP07：AgentCard 暴露 MCP 能力（P2）

**优先级**：P2（可选）

**描述**：在 A2A AgentCard 中暴露当前会话 MCP 能力，方便 UI 和外部系统发现。

**验收标准**：

- [x] `AgentCard.to_dict()` 支持 `mcp_servers` 字段。
- [x] `AgentOrchestrator.collect_cards(context=...)` 或 API 层补充当前会话可见的 MCP server/tool 信息。
- [x] `/a2a/agent-cards` 和 `/a2a/agent-card/{agent_type}` 能按请求上下文返回当前会话 MCP 状态。
- [x] 不在 AgentCard 中暴露 secret、完整 command、env 值。

### R-MCP08：生产运行保障与上线门禁（P0）

**优先级**：P0（必须）

**描述**：MCP 动态接入会启动外部进程并暴露外部能力，上线前必须具备开关、限流、清理、观测和回滚能力。

**验收标准**：

- [x] 新增总开关 `MCP_ENABLED`；关闭时不注册 `connect_mcp` / `list_mcp_servers` / `disconnect_mcp_server`，并拒绝新连接。
- [x] 新增资源限制：每会话最大 MCP server 数、全局最大 MCP 子进程数、每 server 最大工具数、工具结果最大字节数、连接空闲 TTL。
- [x] FastAPI lifespan shutdown 时断开所有 MCP client，确保子进程无残留。
- [x] 后台清理任务定期关闭超过 TTL 的空闲 MCP 连接，并移除对应 scope。
- [x] registry 启动时校验；配置错误时禁用对应 server 并记录告警，不因单个 server 配置错误导致 DocFlow 整体启动失败。
- [x] 日志和审计不得输出 secret、完整 token、敏感 env 值；命令参数中疑似 secret 的字段必须脱敏。
- [x] 暴露运行指标或日志事件：active MCP sessions/processes、connect success/failure、tool call success/failure、timeouts、approval pending/approved/denied、disconnect cleanup。
- [x] CI/发布门禁包含新增 MCP 测试、现有 function-calling / toolchain / concurrency 回归测试。
- [x] 文档包含灰度发布和回滚步骤：先 `MCP_ENABLED=0` 发布，再 registry-only 开启单个 mock/stdio server，最后按 server 白名单灰度。

---

## 3. 优先级汇总

| 编号 | 需求 | 优先级 | 依赖 |
|------|------|--------|------|
| R-MCP01 | 标准 MCP Client（stdio） | P0 | 无 |
| R-MCP02 | 受控 `connect_mcp` 工具 | P0 | R-MCP01 |
| R-MCP03 | MCP 工具命名与模型兼容 | P1 | R-MCP01 |
| R-MCP04 | 工具池动态刷新与会话过滤 | P1 | R-MCP02 |
| R-MCP05 | MCP 权限、审批与审计 | P1 | R-MCP02 |
| R-MCP06 | Streamable HTTP Transport | P2 | R-MCP01 |
| R-MCP07 | AgentCard 暴露 MCP 能力 | P2 | R-MCP02 / R-MCP04 |
| R-MCP08 | 生产运行保障与上线门禁 | P0 | R-MCP01 / R-MCP02 / R-MCP05 |

---

## 4. 非目标

- 不实现 DocFlow 作为 MCP Server 暴露自身工具。
- P0 不实现 Streamable HTTP；P0 只做 stdio。
- 不实现 WebSocket、sdk、sse-ide 等非官方标准主线 transport。
- 不把任意命令执行能力默认暴露给 Agent。
- 不做跨会话持久化 MCP 连接；默认会话结束后释放。
- 不承诺审批后自动恢复同一个 LLM turn；P1 只要求审批后 replay 原工具动作，下一轮对话可继续使用结果或新增工具。
- 不把 MCP Server 返回的 annotations 当作可信权限来源。

---

## 5. 与现有系统关系

| 现有系统 | 关系 |
|----------|------|
| `mcp/tool_manager.py` | 新增 MCP 连接管理、会话 scope 过滤、MCP proxy Tool 注册、审批前置拦截 |
| `mcp/tool_manifest.py` | 复用并扩展 manifest policy；新增 MCP management/external manifest |
| `mcp/action_audit.py` | 记录 connect/disconnect/call/approval 状态 |
| `agents/base.py` | ReAct 入口与每步工具列表实时刷新 |
| `agents/orchestrator.py` | 传递上下文到 AgentCard/工具可见性查询；必要时刷新 Agent 工具缓存 |
| `agents/approval_lifecycle.py` | 作为 MCP 审批生命周期的主入口 |
| `api/main.py` | 初始化 MCP 元工具、server registry、approval lifecycle 注入；补齐 approval approve/deny API |
| `monitor/performance_monitor.py` | 可选接入 MCP 连接与调用指标 |
| `agents/agent_card.py` | 增加 `mcp_servers` metadata 输出 |
| `core/llm_client.py` | 继续使用 OpenAI/DeepSeek function calling 格式，无需改协议层 |
