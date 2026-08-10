# BUGFIX: MCP Session Scope 隔离导致用户会话看不到已连接的工具

Date: 2026-06-15

## Symptom

- `bilibili-search` MCP 服务器在启动时成功连接（`_startup_:_global_` 作用域）
- 但用户通过 `/chat/stream` 对话时，Agent 无法使用 MCP 工具
- 前端显示 `connected: false`（对用户会话而言）

## Root Cause

### 1. uvicorn `--reload` 模式的 event loop bug（`mcp/mcp_client.py`）

uvicorn 在 reload 模式下调用 `asyncio_setup(use_subprocess=True)`，强制设置
`WindowsSelectorEventLoopPolicy`。但 `_WindowsSelectorEventLoop` 不 override 
`_make_subprocess_transport`，导致 `asyncio.create_subprocess_exec()` 抛出
`NotImplementedError`。

### 2. `/chat/stream` 端点缺少 MCP 自动连接（`api/main.py`）

只有 `/documents/chat` 端点（`_document_chat_impl`）有会话级 MCP 自动连接逻辑，
`/chat/stream` 端点（`_stream_chat`）没有。用户通过前端聊天时走 `/chat/stream`，
因此 MCP 永远不会在用户会话作用域中连接。

### 3. MCP 工具作用域隔离过于严格（`mcp/tool_manager.py`）

`get_function_definitions_for_agent()` 只返回当前 `scope_id` 已连接的 MCP 工具。
即使用户会话已自动连接，若自动连接未触发（问题2），工具也不可见。
且全局/启动作用域的工具不应被会话隔离阻挡。

## Fix

### api/main.py

1. `load_dotenv()` → `load_dotenv(override=True)` — 确保 `.env` 优先生效
2. 添加 `WindowsProactorEventLoopPolicy` — 为非 reload 模式设置正确的 event loop
3. 在 `_stream_chat` 中添加 MCP 自动连接逻辑（与 `_document_chat_impl` 一致）

### mcp/mcp_client.py

`StdioTransport.start()` 中捕获 `NotImplementedError`，当 Windows event loop
不支持子进程时，回退到线程池 + `subprocess.Popen` 方式：

- 新增 `_ReadProto` / `_WriteProto` — asyncio Protocol 适配器
- 新增 `_FallbackProcess` — 模拟 `asyncio.subprocess.Process` 接口
- 新增 `_FallbackStreamReader` — 为 bytes buffer 提供 `readline()` 接口

### mcp/tool_manager.py

修改 `get_function_definitions_for_agent()` 的 MCP 工具过滤逻辑：
- 原逻辑：仅当 `scope_id in record.scopes` 时返回工具
- 新逻辑：同时接受包含 `_global_` 的任意作用域（如 `_startup_:_global_`）
- 这确保启动时连接的 MCP 工具对所有会话可见

## Verification

- `python -m pytest tests/test_mcp_client.py tests/test_mcp_tool_manager.py` → **10 passed**
- `GET /mcp/servers` → `connected: true`, 3 tools active
- `GET /skills?source=tools&agent_type=general` → 3 MCP tools visible
- `POST /mcp/servers/test` → success, 3 tools discovered
- 启动日志显示：`mcp.connect.succeeded server=bilibili-search scope=_startup_:_global_ tools=3`
