# DocFlow MCP 动态服务接入 — 实施方案

日期：2026-06-12

> 对照 `../requirements/MCP_DYNAMIC_SERVER_REQUIREMENT.md`。
> 本计划只描述 DocFlow 的实现路径，不照搬 learn-claude-code s19 的教学 mock，也不沿用旧 MCP transport 细节。
> 实施状态：已完成。代码、测试、配置样例和项目文档已同步；默认 `MCP_ENABLED=0`，按灰度步骤开启。

---

## 0. 本次复查修正的关键问题

旧方案里有几处会导致实现偏离规范或产生安全问题，已在本计划中修正：

1. **stdio framing 错误**：官方 MCP 2025-11-25 stdio transport 是 UTF-8 newline-delimited JSON-RPC，不是 `Content-Length` header + body。
2. **协议版本过旧**：旧方案写死 `2024-11-05`；本方案默认 `2025-11-25`，并实现版本协商失败后的断开。
3. **HTTP/SSE 过期表述**：当前规范主线是 Streamable HTTP；旧 HTTP+SSE 只作为兼容项。
4. **任意命令执行风险**：`connect_mcp` 默认不得让 Agent 传任意 `command`；必须走后端 server registry。ad-hoc command 只允许开发模式显式开启。
5. **会话隔离缺失**：MCP 连接不能只存在全局 `_mcp_clients`，否则会跨用户/会话泄漏工具。
6. **动态刷新不完整**：只把 `_tools_for_request()` 移进 ReAct 循环还不够，`BaseAgent.handle()` 也不能继续依赖注入时缓存的 `_available_tools`。
7. **审批只是元数据**：当前 `ToolManifest.requires_approval` 没有被 `MCPToolManager.call()` 通用拦截；MCP 高风险工具必须接入真实审批生命周期。
8. **工具发现不完整**：`tools/list` 必须支持分页，服务端 `tools/list_changed` 通知也要刷新代理工具。
9. **工具结果过窄**：`tools/call` 不能只拼 text content；要保留 `structuredContent`、`isError` 和非文本 content。

---

## 1. 当前代码事实

这些事实决定了实现落点：

1. `mcp/tool_manager.py`
   - `MCPToolManager` 当前持有 `_tools`、`_cache`、`_audit_logger`。
   - `get_function_definitions_for_agent()` 现在先走静态 `_AGENT_TOOL_WHITELIST`，再走 `tool_allowed_by_manifest()`。
   - `call()` 已统一执行参数校验、熔断、超时、缓存、审计，但还没有通用审批拦截。
   - `unregister()` 已存在，可用于断开 MCP 后移除代理工具。

2. `agents/base.py`
   - `inject_tool_manager()` 会把工具定义缓存到 `_available_tools`。
   - `handle()` 当前用 `_available_tools` 判断是否进入 ReAct。
   - `_tools_for_request(req)` 已能按请求上下文实时查询 `MCPToolManager`。
   - `_handle_react()` 当前循环前获取一次 `tools`，循环内复用。

3. `agents/approval_lifecycle.py`
   - 已有 `ApprovalLifecycleManager`，支持 pending / approve / deny / expire / revoke。
   - 当前 API 只补了 revoke；approve/deny/list 还没有统一暴露给该 lifecycle。
   - `ApprovalRecord` 目前缺少完整 replay context，需要扩展。

4. `agents/permission.py`
   - `PermissionGate` 是文件工具专用旧管线，不适合作为 MCP 通用审批唯一入口。

5. `agents/agent_card.py` 与 `agents/orchestrator.py`
   - AgentCard 已有 `metadata` 和 A2A API。
   - `collect_cards()` 当前无请求上下文，不能直接返回会话级 MCP 状态。

---

## 2. 实施总览

```text
Phase 0  MCP server registry + policy 基础
Phase 1  MCP stdio client（协议、分页、通知、结果模型）
Phase 2  MCPToolManager 动态代理工具 + 会话 scope 隔离
Phase 3  connect/list/disconnect 元工具 + 通用审批拦截
Phase 4  BaseAgent 动态刷新修正
Phase 5  AgentCard/API 暴露当前会话 MCP 状态
Phase 6  Streamable HTTP transport（P2）
Phase 7  生产运行保障与上线门禁
Phase 8  测试与回归
```

P0 必须完成 Phase 0 到 Phase 4 的最小闭环：受控连接 mock stdio MCP Server、发现工具、审批后连接、同一会话可见并可调用、其他会话不可见。
上线必须同时满足 Phase 7 的运行门禁。

### 2.1 当前完成状态（2026-06-12）

| Phase | 状态 | 关键落地 |
|---|---|---|
| Phase 0 | 已完成 | `mcp/mcp_registry.py`、`config/mcp_servers.example.json`、`.env.example` MCP 配置 |
| Phase 1 | 已完成 | `mcp/mcp_client.py` stdio newline JSON-RPC、分页、通知、结果模型、超时 cancellation |
| Phase 2 | 已完成 | `MCPToolManager` 会话级连接、proxy tool、scope 过滤、命名规范化 |
| Phase 3 | 已完成 | `connect_mcp` / `list_mcp_servers` / `disconnect_mcp_server`、运行时审批拦截、approve replay |
| Phase 4 | 已完成 | `BaseAgent` 请求时进入 ReAct 判断和每步工具刷新 |
| Phase 5 | 已完成 | `AgentCard` / A2A API 输出当前会话 MCP server/tool 状态 |
| Phase 6 | 已完成 | `mcp/mcp_transport_http.py` Streamable HTTP transport 基础和 JSON-RPC response 回传 |
| Phase 7 | 已完成 | `MCP_ENABLED` kill switch、资源限制、idle cleanup、shutdown 断开、结构化日志事件 |
| Phase 8 | 已完成 | 新增 5 个 MCP 测试文件和 mock stdio server；全量 `python -m pytest` 通过 |

### 2.2 最终验证

```powershell
python -m pytest tests/test_mcp_client.py tests/test_mcp_tool_manager.py tests/test_mcp_approval.py tests/test_mcp_agent_refresh.py tests/test_mcp_runtime_guards.py -q
python -m pytest
```

结果：

```text
MCP subset: 18 passed
Full backend suite: 607 passed, 9 subtests passed
```

---

## 3. Phase 0 — MCP Server Registry 与安全策略

### 3.1 新增文件

| 文件 | 作用 |
|---|---|
| `mcp/mcp_registry.py` | 读取和校验 MCP server registry |
| `config/mcp_servers.example.json` | 示例配置，不包含 secret |

建议 registry 结构：

```json
{
  "servers": {
    "github": {
      "transport": "stdio",
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": ["GITHUB_PERSONAL_ACCESS_TOKEN"],
      "allowed_agents": ["general", "technical"],
      "trusted": false,
      "tool_policy": {
        "search_issues": {
          "read_write": "read",
          "risk_level": "low",
          "requires_approval": false
        }
      }
    }
  }
}
```

环境变量：

| 变量 | 默认 | 说明 |
|---|---|---|
| `MCP_SERVER_REGISTRY` | `config/mcp_servers.json` | registry 路径 |
| `MCP_ENABLED` | `0` | MCP 动态接入总开关 |
| `MCP_ALLOW_ADHOC_COMMANDS` | `0` | 是否允许 Agent 传 `command`/`args` |
| `MCP_PROTOCOL_VERSION` | `2025-11-25` | 客户端首选协议版本 |
| `MCP_CONNECT_TIMEOUT_SECONDS` | `15` | 连接和初始化超时 |
| `MCP_TOOL_TIMEOUT_SECONDS` | `30` | 外部工具调用超时 |
| `MCP_MAX_SERVERS_PER_SESSION` | `3` | 单会话最大 MCP server 数 |
| `MCP_MAX_GLOBAL_PROCESSES` | `10` | 全局最大 MCP 子进程数 |
| `MCP_MAX_TOOLS_PER_SERVER` | `64` | 单个 server 最大导入工具数 |
| `MCP_IDLE_TTL_SECONDS` | `1800` | 空闲连接自动释放时间 |
| `MCP_MAX_RESULT_BYTES` | `1048576` | 单次 MCP 工具结果最大字节数 |

### 3.2 策略规则

- `MCP_ENABLED=0` 时不注册 MCP 元工具，也不允许新建连接。
- 默认只允许连接 registry 中存在的 server。
- `connect_mcp` 的 Agent schema 默认不暴露 `command` 和 `args`。
- ad-hoc command 只在 `MCP_ALLOW_ADHOC_COMMANDS=1` 时启用，并且仍然要求审批。
- env 值不从 Agent 参数读取，只按 registry 的 env 名称白名单从后端环境读取。
- 未在 registry 中标记为 trusted/read-only 的外部工具默认 `requires_approval=True`。
- registry 中的 server key 是 DocFlow 内部唯一标识；不要用 MCP `serverInfo.name` 做命名空间隔离依据。

---

## 4. Phase 1 — `mcp/mcp_client.py`

### 4.1 数据结构

新增 dataclass：

```python
@dataclass
class MCPToolDef:
    name: str
    description: str = ""
    input_schema: Dict[str, Any] = field(default_factory=dict)
    output_schema: Optional[Dict[str, Any]] = None
    annotations: Dict[str, Any] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict)

@dataclass
class MCPToolCallResult:
    content: List[Dict[str, Any]]
    structured_content: Optional[Any] = None
    is_error: bool = False
    raw: Dict[str, Any] = field(default_factory=dict)
```

### 4.2 StdioTransport

实现要点：

- `asyncio.create_subprocess_exec(command, *args, stdin=PIPE, stdout=PIPE, stderr=PIPE)`。
- `send(message)`：`json.dumps(..., ensure_ascii=False, separators=(",", ":")) + "\n"`，UTF-8 写入 stdin。
- `receive_loop()`：逐行读取 stdout，每行解析一个 JSON-RPC message。
- stderr 单独后台读取并写 logger，不把普通 stderr 日志当失败。
- 维护 `_pending: Dict[id, Future]`；收到 response 时按 id 完成 Future。
- 收到 notification 时分发到回调，例如 `notifications/tools/list_changed`。
- 不假设响应顺序与请求顺序一致。

禁止实现：

- 不使用 `Content-Length` header。
- 不用 `readline()` 去读 header/body。
- 不把 stdout 上的非 JSON 行静默吞掉；要记录 parse error 并断开或返回协议错误。

### 4.3 DocFlowMCPClient

实现流程：

1. `connect(command, args, env)`
   - 启动 transport。
   - 发送 `initialize`，参数包含首选 `protocolVersion`、client capabilities、clientInfo。
   - 校验服务端返回的 `protocolVersion` 是否在支持列表。
   - 保存 `serverInfo`、`capabilities`、`instructions`。
   - 发送 `notifications/initialized`。
   - 调用 `list_tools()`。

2. `list_tools()`
   - 循环发送 `tools/list`。
   - 若响应含 `nextCursor`，带 cursor 继续。
   - 每个 tool 的 `inputSchema` 必须是 dict；缺失时使用 `{ "type": "object", "additionalProperties": false }`。
   - 保存原始 tool definition，供 policy 和审计使用。

3. `call_tool(tool_name, arguments)`
   - 发送 `tools/call`，参数为原始 MCP tool name，不是模型侧 `mcp__*` 名称。
   - 返回 `MCPToolCallResult`。
   - `isError=true` 不作为协议异常抛出，而是返回给 ToolManager，由 Agent 看到可恢复错误。

4. `on_tools_list_changed`
   - 收到通知后重新 `list_tools()`。
   - 回调 ToolManager 更新该 server 当前 scope 下的代理工具。

5. `disconnect()`
   - 关闭 stdin。
   - 等待进程退出。
   - 超时后 terminate，再超时 kill。

---

## 5. Phase 2 — ToolManager 动态代理与会话隔离

### 5.1 新增内部记录

在 `mcp/tool_manager.py` 中新增：

```python
@dataclass
class MCPConnectionRecord:
    scope_id: str
    server_name: str
    client: DocFlowMCPClient
    registry_entry: MCPServerConfig
    connected_at: float

@dataclass
class MCPProxyRecord:
    public_name: str
    server_name: str
    original_tool_name: str
    scopes: set[str] = field(default_factory=set)
    tool_defs: Dict[str, MCPToolDef] = field(default_factory=dict)  # scope_id -> def
```

成员字段：

```python
self._mcp_clients: Dict[tuple[str, str], DocFlowMCPClient] = {}
self._mcp_connections: Dict[tuple[str, str], MCPConnectionRecord] = {}
self._mcp_tool_index: Dict[str, MCPProxyRecord] = {}
self._approval_lifecycle: Optional[ApprovalLifecycleManager] = None
self._mcp_registry: Optional[MCPServerRegistry] = None
```

连接 key 为 `(scope_id, server_name)`，不是单独 `server_name`。

### 5.2 Scope 生成

新增 helper：

```python
def mcp_scope_id_from_context(context: Dict[str, Any]) -> str:
    user_id = context.get("user_id") or context.get("sender_id") or "anonymous"
    session = context.get("session_key") or context.get("conv_id")
    if not session:
        raise ValueError("MCP tool requires session_key or conv_id for scope isolation")
    return f"{user_id}:{session}"
```

规则：

- `connect_mcp` / `list_mcp_servers` / `disconnect_mcp_server` 没有 scope 时返回错误。
- `get_function_definitions_for_agent(..., context=None)` 不返回任何 `mcp_external` 工具。
- 只有当前 `scope_id` 已连接的 `mcp_external` 工具会出现在当前 Agent 工具列表。

### 5.3 名称规范化

新增：

```python
def normalize_mcp_public_name(server: str, tool: str, max_len: int = 64) -> str:
    # 1. 非 [a-zA-Z0-9_-] -> _
    # 2. 拼接 mcp__{server}__{tool}
    # 3. 超长时保留前缀 + hash suffix
    # 4. 冲突时追加 hash suffix
```

保存两套名称：

- `public_name`：给 LLM/function calling 使用。
- `original_tool_name`：发给 MCP Server 的 `tools/call` 使用。

### 5.4 代理 Tool 注册

不要为每个 scope 创建一个闭包捕获 client 的 Tool。应注册“代理 Tool”，在 handler 里按当前请求上下文找到对应 scope client：

```python
async def _handle_mcp_proxy_tool(public_name, params, context):
    scope_id = mcp_scope_id_from_context(context)
    record = self._mcp_tool_index[public_name]
    if scope_id not in record.scopes:
        raise PermissionError("MCP tool is not connected in current session")
    client = self._mcp_clients[(scope_id, record.server_name)]
    result = await client.call_tool(record.original_tool_name, params)
    return self._format_mcp_result_for_tool_manager(result)
```

这样可以避免不同会话连接同名 server/tool 时互相覆盖 handler。

### 5.5 `connect_mcp_server()`

签名：

```python
async def connect_mcp_server(
    self,
    server_name: str,
    *,
    context: Dict[str, Any],
    transport: Optional[str] = None,
    command: Optional[str] = None,
    args: Optional[List[str]] = None,
) -> Dict[str, Any]:
```

流程：

1. 从 context 生成 `scope_id`。
2. 从 registry 读取 server 配置；ad-hoc 模式关闭时拒绝 `command/args`。
3. 检查 `agent_type` 是否在 registry 的 `allowed_agents` 内。
4. 如果 `(scope_id, server_name)` 已连接，直接返回已有工具列表。
5. 创建 client 并连接。
6. 对每个 `MCPToolDef` 生成 public name、manifest、proxy record。
7. 若 public name 尚未注册为 Tool，则注册代理 Tool。
8. 将 scope 加入 proxy record。
9. 返回 `{"connected": true, "server_name": ..., "tools": [...]}`。

### 5.6 `disconnect_mcp_server()`

流程：

1. 只断开当前 scope 下的 `(scope_id, server_name)`。
2. 从该 server 所有 proxy record 的 `scopes` 中移除当前 scope。
3. 如果某个 proxy record 没有任何 scopes，调用 `unregister(public_name)` 并删除 index。
4. disconnect client。
5. 返回移除数量和剩余 scope 数。

### 5.7 `get_function_definitions_for_agent()` 修改

保留内置工具白名单逻辑，对 MCP 工具增加 scope 过滤：

```python
for name, tool in self._tools.items():
    if tool.category == "mcp_external":
        if not context:
            continue
        scope_id = try_scope_id(context)
        record = self._mcp_tool_index.get(name)
        if record and scope_id in record.scopes and tool_allowed_by_manifest(...):
            result.append(tool.to_function_definition())
    elif name in allowed and tool_allowed_by_manifest(...):
        result.append(tool.to_function_definition())
```

`connect_mcp` / `list_mcp_servers` / `disconnect_mcp_server` 仍走静态 whitelist。

---

## 6. Phase 3 — 元工具与通用审批

### 6.1 元工具注册

新增 `MCPToolManager._register_meta_tools()`：

- `connect_mcp`
- `list_mcp_servers`
- `disconnect_mcp_server`

`connect_mcp` schema 默认：

```json
{
  "type": "object",
  "properties": {
    "server_name": {"type": "string"},
    "transport": {"type": "string", "enum": ["stdio"]}
  },
  "required": ["server_name"]
}
```

当 `MCP_ALLOW_ADHOC_COMMANDS=1` 时才追加：

```json
{
  "command": {"type": "string"},
  "args": {"type": "array", "items": {"type": "string"}}
}
```

### 6.2 Manifest 策略

`connect_mcp`：

```python
ToolManifest(
    tool_name="connect_mcp",
    category="mcp_management",
    read_write="write",
    risk_level="high",
    requires_approval=True,
    allowed_agents=["general", "technical"],
    allowed_channels=["webchat"],
)
```

外部工具：

- 默认 `category="mcp_external"`。
- 默认 `risk_level="medium"`、`requires_approval=True`。
- 读取 `ToolAnnotations` 的具体字段：`readOnlyHint`、`destructiveHint`、`idempotentHint`、`openWorldHint`。
- registry 中明确 trusted + read-only 的工具才可降到 `risk_level="low"`、`requires_approval=False`。
- MCP annotations 和描述只参与提示，不作为唯一授权依据。
- `connect_mcp` 审批通过后，表示用户同意本会话暴露该 server 的工具；但写入类、高风险或 registry 未标记可信的工具仍按 manifest 逐次审批。

### 6.3 ToolManager 通用审批拦截

在 `MCPToolManager.call()` 参数校验和 handler 执行前插入：

```python
manifest = manifest_for_tool(tool)
if self._requires_runtime_approval(tool, manifest, merged_context):
    if not merged_context.get("approval_granted"):
        return await self._request_tool_approval(tool, params, merged_context, manifest)
```

适用范围：

- `tool.category in {"mcp_management", "mcp_external"}`。
- 后续可推广到所有 manifest `requires_approval=True` 的工具，但本任务只要求 MCP 相关工具。

返回给 Agent 的 ToolResult 形态：

```json
{
  "approval_required": true,
  "approval_id": "appr_xxx",
  "tool_name": "connect_mcp",
  "risk_level": "high",
  "message": "需要用户批准后才能连接 MCP Server"
}
```

### 6.4 ApprovalLifecycle 扩展

修改 `agents/approval_lifecycle.py`：

- `ApprovalRecord` 增加 `context: Dict[str, Any]`。
- `request_approval()` 接收 `context`。
- approve 后保留 record，或返回足够信息给 API 层 replay。

修改 `api/main.py`：

- 初始化 `_approval_lifecycle` 后调用 `_tool_manager.set_approval_lifecycle(_approval_lifecycle)`。
- 新增：
  - `GET /approvals/pending`
  - `POST /approvals/{approval_id}/approve`
  - `POST /approvals/{approval_id}/deny`
  - 保留已有 revoke

approve replay 流程：

1. `record = await _approval_lifecycle.approve(approval_id)`
2. `context = {**record.context, "approval_granted": True, "approval_id": approval_id, "approval_status": "approved"}`
3. `result = await _tool_manager.call(record.tool_name, record.params, context=context, use_cache=False)`
4. 返回 replay result。

对于 `connect_mcp`，replay 成功后 MCP 工具已注册到原 scope。原 ReAct turn 不强制自动恢复；下一轮对话可看到工具。

---

## 7. Phase 4 — BaseAgent 动态刷新

### 7.1 `handle()` 修正

当前逻辑：

```python
if self._tool_manager is None or not self._available_tools:
    return await self._handle_direct(req)
```

改为请求时实时查询：

```python
request_tools = self._tools_for_request(req) if self._tool_manager is not None else []
if not request_tools:
    return await self._handle_direct(req)
return await self._handle_react_with_fallback(req)
```

`_available_tools` 仍可保留作为兼容缓存，但不能作为 ReAct 入口唯一判断。

### 7.2 `_handle_react()` 每步刷新

把 `tools = self._tools_for_request(req)` 移入循环：

```python
for step in range(self._max_react_steps):
    tools = self._tools_for_request(req)
    if not tools:
        return await self._handle_direct(req)
    ...
    response = await self._call_llm_with_tools(..., tools=tools)
```

这样 `connect_mcp` replay 或同 turn 成功后，下一步可见新增工具。

### 7.3 并发执行

`mcp__*` 工具默认不在 `CONCURRENCY_SAFE_TOOLS` 中，因此会串行执行。后续若 registry 明确某个外部工具只读且并发安全，再考虑把 `partition_tool_calls()` 改成接受 ToolManager 查询回调。

---

## 8. Phase 5 — AgentCard 与 API

### 8.1 AgentCard

修改 `agents/agent_card.py::AgentCard.to_dict()`：

```python
"mcp_servers": self.metadata.get("mcp_servers", [])
```

### 8.2 Orchestrator

修改 `AgentOrchestrator.collect_cards(context: Optional[dict] = None)`：

- 调用默认卡片 `to_dict()`。
- 如果 `_tool_manager` 存在且 context 有 scope，则向每张卡片 metadata 注入当前会话可见 MCP server 列表。
- `_orchestrator` 卡片只显示计数和 server 名，不显示 command/env/secret。

### 8.3 API

`/a2a/agent-cards` 和 `/a2a/agent-card/{agent_type}` 增加可选查询参数：

- `user_id`
- `conv_id`
- `session_key`

如果没有这些上下文，则返回空 `mcp_servers`，避免跨会话泄漏。

---

## 9. Phase 6 — Streamable HTTP Transport（P2）

新增 `mcp/mcp_transport_http.py`，实现当前稳定规范 `2025-11-25` 的 Streamable HTTP。实施前再次确认 `/specification` 是否仍指向 `2025-11-25`；若稳定版已更新，先更新本计划再编码。

- 所有 JSON-RPC 请求以 HTTP POST 发送到单一 MCP endpoint。
- `Accept` 包含 `application/json, text/event-stream`。
- 支持 `application/json` 响应。
- 支持 `text/event-stream` 响应，解析 SSE 中的 JSON-RPC message。
- 支持可选 HTTP GET 打开 server-to-client SSE stream。
- 支持服务端通过 SSE 发起 JSON-RPC request，并通过 HTTP POST 回传 JSON-RPC response。
- 初始化响应若带 `MCP-Session-Id`，后续请求必须携带。
- 后续请求携带 `MCP-Protocol-Version`。
- 认证头只从 registry/env 读取。

旧 HTTP+SSE 兼容逻辑只在明确配置 `transport="legacy_sse"` 时实现，不作为 P2 默认路径。

---

## 10. Phase 7 — 生产运行保障与上线门禁

### 10.1 资源限制

在 `MCPToolManager.connect_mcp_server()` 前置检查：

- 当前 scope 已连接 server 数是否超过 `MCP_MAX_SERVERS_PER_SESSION`。
- 当前全局 MCP process 数是否超过 `MCP_MAX_GLOBAL_PROCESSES`。
- `tools/list` 返回工具数是否超过 `MCP_MAX_TOOLS_PER_SERVER`；超出时拒绝导入该 server，并断开连接。
- `tools/call` 返回结果序列化后是否超过 `MCP_MAX_RESULT_BYTES`；超出时返回错误摘要并写审计，不把完整结果注入 ReAct messages。

### 10.2 连接清理

新增或集成以下能力：

- `MCPToolManager.disconnect_all_mcp_servers()`：FastAPI lifespan shutdown 调用，确保关闭所有 stdio 子进程。
- `MCPToolManager.cleanup_idle_mcp_connections(now=None)`：关闭空闲超过 `MCP_IDLE_TTL_SECONDS` 的连接。
- 每次 MCP tool call 更新 connection 的 `last_used_at`。
- cleanup 后同步移除 proxy record 中的 scope；无 scope 的 proxy tool 要 unregister。

### 10.3 观测与告警

至少输出结构化日志事件：

- `mcp.connect.started`
- `mcp.connect.succeeded`
- `mcp.connect.failed`
- `mcp.tool.call.started`
- `mcp.tool.call.succeeded`
- `mcp.tool.call.failed`
- `mcp.approval.requested`
- `mcp.disconnect.completed`
- `mcp.cleanup.completed`

如果 `monitor/performance_monitor.py` 当前接入成本低，则补充指标：

- active MCP sessions
- active MCP processes
- connect failure count
- tool timeout count
- pending approval count

### 10.4 发布步骤

上线顺序：

1. 发布代码但保持 `MCP_ENABLED=0`，确认旧功能回归通过。
2. 在测试环境启用 registry-only，连接 `tests/fixtures/mock_mcp_server.py` 或受控本地 server。
3. 灰度启用单个只读 server，观察 connect/call/approval/cleanup 指标。
4. 确认无子进程残留、无跨会话工具泄漏、无 secret 日志后扩大 server 白名单。
5. 回滚方式：设置 `MCP_ENABLED=0` 并重启；必要时调用 `disconnect_all_mcp_servers()` 清理残留进程。

### 10.5 上线前必须通过的门禁

- 新增 MCP 测试全绿。
- 现有 function-calling、agent toolchain、tool concurrency 回归测试全绿。
- 手工验证 `MCP_ENABLED=0` 时 Agent 看不到 MCP 元工具。
- 手工验证 scope A 连接 server 后 scope B 看不到 `mcp__*` 工具。
- 手工验证 shutdown 后没有 mock MCP 子进程残留。
- 日志抽样确认 env/token/secret 已脱敏。

---

## 11. 文件改动清单

| 文件 | 操作 | Phase |
|---|---|---|
| `mcp/mcp_registry.py` | 新建 registry loader 和 policy model | 0 |
| `config/mcp_servers.example.json` | 新建示例配置 | 0 |
| `.env.example` | 增加 MCP 配置项 | 0 |
| `mcp/mcp_client.py` | 新建 MCP stdio client | 1 |
| `mcp/tool_manager.py` | 增加 MCP 连接、scope、proxy tool、审批拦截 | 2/3 |
| `mcp/tool_manifest.py` | 增加 MCP 默认 manifest 或 helper | 3 |
| `agents/approval_lifecycle.py` | 增加 replay context | 3 |
| `api/main.py` | 初始化 registry/meta tools/lifecycle 注入；补 approve/deny/list API | 3 |
| `agents/base.py` | 修正 ReAct 入口判断和每步工具刷新 | 4 |
| `agents/agent_card.py` | 增加 `mcp_servers` 输出 | 5 |
| `agents/orchestrator.py` | `collect_cards(context=...)` 支持会话 MCP 状态 | 5 |
| `mcp/mcp_transport_http.py` | 新建 Streamable HTTP transport | 6 |
| `monitor/performance_monitor.py` | 可选增加 MCP 指标 | 7 |
| `tests/fixtures/mock_mcp_server.py` | 新建 newline-delimited MCP stdio fixture | 8 |
| `tests/test_mcp_client.py` | 新建 client 单元测试 | 8 |
| `tests/test_mcp_tool_manager.py` | 新建 ToolManager MCP 集成测试 | 8 |
| `tests/test_mcp_approval.py` | 新建 MCP 审批测试 | 8 |
| `tests/test_mcp_agent_refresh.py` | 新建 Agent 动态刷新测试 | 8 |
| `tests/test_mcp_runtime_guards.py` | 新建资源限制、cleanup、kill switch 测试 | 8 |

---

## 12. 测试策略

### 12.1 Client 协议测试

- stdio 发送消息以 `\n` 结尾，不包含 `Content-Length`。
- `initialize` -> `notifications/initialized` 顺序正确。
- `tools/list` 支持 `nextCursor` 分页。
- `tools/call` 支持 text、structuredContent、isError。
- 服务端发 `notifications/tools/list_changed` 后 client 触发刷新回调。
- 请求超时后 pending future 清理，不影响后续请求。
- stderr 日志不会导致连接失败。

### 12.2 ToolManager 集成测试

- registry server 可连接并注册 `mcp__test__echo`。
- 同一 scope 重复连接幂等。
- scope A 连接后 scope B 看不到 `mcp__*` 工具。
- disconnect scope A 后，该 scope 工具不可见；其他 scope 仍可见。
- 规范化冲突和超长名称会生成唯一 public name。
- 外部工具 handler 使用原始 MCP tool name 调用 server。

### 12.3 审批测试

- `connect_mcp` 未审批时不启动子进程，只返回 approval required。
- approve 后 replay 才启动 MCP Server。
- deny 后不启动 server。
- readonly permission_level 下拒绝 `connect_mcp`。
- trusted read-only registry tool 可配置为无需审批。
- MCP annotations 自称 read-only 但 registry 不 trusted 时仍需审批。
- 审批请求、批准、执行结果进入 audit log。

### 12.4 Agent 刷新测试

- `BaseAgent.handle()` 在 `_available_tools` 为空但请求时 ToolManager 有工具时仍进入 ReAct。
- `_handle_react()` 第一轮调用 `connect_mcp` 后，下一轮 tools 参数包含新增 `mcp__*`。
- `web_search_enabled=False` 仍能过滤 web_search，不影响 MCP scope 过滤。

### 12.5 运行保障测试

- `MCP_ENABLED=0` 时不注册 MCP 元工具。
- 超过每会话 server 限制时连接失败且不启动子进程。
- 超过全局进程限制时连接失败且返回明确错误。
- 工具数量超过限制时断开 server，不注册部分工具。
- idle cleanup 会关闭进程并移除 scope。
- `disconnect_all_mcp_servers()` 后没有连接记录残留。
- 日志脱敏 helper 能遮蔽 token/env/secret。

### 12.6 回归

- `pytest tests/test_function_calling.py`
- `pytest tests/test_agent_toolchain_foundation.py`
- `pytest tests/test_tool_concurrency.py`
- 新增 MCP 测试全量通过。

---

## 13. 风险与缓解

| 风险 | 等级 | 缓解 |
|---|---|---|
| 任意命令执行 | 高 | 默认 registry-only；ad-hoc command 显式开关 + 审批 |
| 跨会话工具泄漏 | 高 | `(scope_id, server_name)` 连接 key；导出工具定义按 scope 过滤 |
| 恶意 MCP Server 注入危险工具 | 高 | annotations 不可信；默认 requires_approval；registry trust policy |
| stdio 子进程卡死 | 中 | per-request timeout；disconnect terminate/kill；stderr 单独读取 |
| 工具列表变化后代理不同步 | 中 | `notifications/tools/list_changed` 刷新；disconnect 清理 proxy scopes |
| 审批 replay 丢上下文 | 中 | ApprovalRecord 保存 context；approve API 用 `approval_granted` replay |
| 模型工具名不兼容 | 中 | 规范化 + hash 截断 + 冲突测试 |
| 非文本 MCP 结果丢失 | 中 | `MCPToolCallResult` 保留 raw/content/structuredContent |
| 子进程资源泄漏 | 高 | lifespan shutdown + idle cleanup + 全局进程数限制 |
| 灰度后影响旧工具链 | 中 | `MCP_ENABLED` kill switch；默认关闭；回归测试覆盖旧 function-calling 路径 |
