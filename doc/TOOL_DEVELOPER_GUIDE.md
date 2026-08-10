# DocFlow 工具开发指南

日期：2026-06-27

> 文档定位：面向新开发者的工具系统上手手册。覆盖工具注册的 4 种方式、ToolManifest 字段规范、工具测试模板、环境调试等。
> 何时阅读：第一次给 DocFlow 新增工具时阅读。
> 前置知识：了解 Python async/await、JSON Schema 基础。

---

## 1. 工具注册的 4 种方式

DocFlow 支持 4 种工具注册方式，按灵活性递增排列：

### 1.1 方式一：代码直接注册（适合内置工具）

最直接的方式，在 `api/main.py` 的 lifespan 中调用 `_tool_manager.register(Tool(...))`。

```python
from mcp.tool_manager import Tool

async def my_tool_handler(params: dict, context: Any) -> dict:
    name = params.get("name", "world")
    return {"success": True, "data": f"Hello, {name}!"}

_tool_manager.register(Tool(
    name="my_hello",
    description="Say hello to someone.",
    handler=my_tool_handler,
    schema={
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Name to greet"}
        },
        "required": ["name"],
    },
    category="demo",
    tags=["demo", "read"],
))
```

**适用场景**：需要访问 lifespan 中已初始化的全局组件（如 `_memory`、`_document_store`）。

### 1.2 方式二：ToolSpec 声明式注册（适合批量注册）

将工具定义抽离为 `ToolSpec`，然后批量注册。

```python
from mcp.tool_spec import ToolSpec, register_tools

specs = {
    "my_hello": ToolSpec(
        description="Say hello to someone.",
        handler=my_tool_handler,
        schema={...},
        category="demo",
        tags=["demo"],
    ),
    "my_goodbye": ToolSpec(
        description="Say goodbye.",
        handler=my_goodbye_handler,
        schema={...},
        category="demo",
    ),
}
register_tools(tool_manager, specs)
```

**适用场景**：模块化组织工具（如 `mcp/document_skills.py` 中的文档 Skill 注册）。

### 1.3 方式三：MCP 外部接入（适合第三方/远程工具）

通过 MCP（Model Context Protocol）动态接入外部工具，无需修改 DocFlow 代码。

1. 在 `config/mcp_servers.json` 中添加 server 配置：

```json
{
  "servers": {
    "my-external-tool": {
      "transport": "stdio",
      "command": "python",
      "args": ["path/to/my_mcp_server.py"],
      "env": ["MY_API_KEY"],
      "allowed_agents": ["general", "technical"],
      "trusted": true,
      "tool_policy": {
        "my_external_action": {
          "read_write": "read",
          "risk_level": "low",
          "requires_approval": false
        }
      }
    }
  }
}
```

2. 启动 DocFlow 后，Agent 可通过 `connect_mcp` 工具动态连接。

**适用场景**：接入第三方 API、远程服务、独立进程中的工具。

### 1.4 方式四：Skill 包装（适合需要 LLM 指引的操作型工具）

在 `skills/<skill_name>/SKILL.md` 中创建 Skill 定义，系统自动扫描注册。

```yaml
# skills/my_analyzer/SKILL.md
---
name: my_analyzer
display_name: 文档分析器
description: 对文档进行深度分析并生成报告
allowed_tools: [doc_search, doc_summarize, knowledge_search]
allowed_agents: [general, technical]
user_invocable: true
version: "1.0.0"
category: document
tags: [analysis, report]
---

# 文档分析器

## 使用说明
当用户请求深度文档分析时，使用此 Skill...
```

**适用场景**：为 LLM 提供操作指引的复合型工具（组合多个底层工具完成任务）。

### 选择指南

| 场景 | 推荐方式 |
|------|---------|
| 新增一个简单的内置功能 | 方式一（代码直接注册） |
| 模块化管理多个相关工具 | 方式二（ToolSpec 声明式） |
| 接入外部 API 或独立服务 | 方式三（MCP 外部接入） |
| 需要 LLM 按指引组合使用多个工具 | 方式四（Skill 包装） |

---

## 2. ToolManifest 字段填写规范

每个工具必须关联一个 `ToolManifest`，用于权限控制、元数据驱动选择。

### 2.1 必填字段

| 字段 | 类型 | 说明 | 示例 |
|------|------|------|------|
| `tool_name` | str | 工具名，与 Tool.name 一致 | `"my_hello"` |
| `category` | str | 工具分类 | `"general"`, `"document"`, `"memory"`, `"search"` |
| `read_write` | str | 读写类型 | `"read"`（只读）, `"write"`（写入） |
| `risk_level` | str | 风险等级 | `"low"`, `"medium"`, `"high"` |

### 2.2 权限与安全字段

| 字段 | 类型 | 说明 | 默认值 |
|------|------|------|--------|
| `requires_approval` | bool | 是否需要用户审批 | `False` |
| `concurrency_safe` | bool | 是否可并发执行 | `True` |
| `idempotent` | Optional[bool] | 是否幂等（None=按 read_write 推导） | `None` |

> **幂等性推导规则**：`read_write="read"` → `idempotent=True`；`read_write="write"` → `idempotent=False`。若工具只读但有副作用（如触发外部 webhook），应显式设置 `idempotent=False`。

### 2.3 可见性控制字段

| 字段 | 类型 | 说明 |
|------|------|------|
| `allowed_agents` | list[str] | 允许使用该工具的 Agent 类型（general/technical/review/code） |
| `allowed_channels` | list[str] | 允许使用该工具的渠道（webchat/ide/feishu） |
| `allowed_permission_levels` | list[str] | 允许使用该工具的权限级别 |
| `gateway_exposed` | bool | 是否通过 Gateway 对外暴露 |

### 2.4 版本兼容约束（可选）

| 字段 | 类型 | 说明 |
|------|------|------|
| `min_version` | Optional[str] | 最低兼容版本 |
| `max_version` | Optional[str] | 最高兼容版本 |

### 完整示例

```python
from mcp.tool_manifest import ToolManifest

manifest = ToolManifest(
    tool_name="my_hello",
    category="demo",
    read_write="read",
    risk_level="low",
    requires_approval=False,
    concurrency_safe=True,
    idempotent=True,  # 显式声明，覆盖推导
    allowed_agents=["general", "technical"],
    allowed_channels=["webchat"],
    allowed_permission_levels=["default", "admin", "readonly"],
    gateway_exposed=True,
)
```

---

## 3. 工具 Schema 编写规范

### 3.1 JSON Schema 最佳实践

- **必须包含 `type: "object"`**
- **必须包含 `properties` 和 `required`**
- **每个 property 必须有 `type` 和 `description`**（LLM 依靠 description 理解参数用途）
- **嵌套对象层级不超过 2 层**（过深的嵌套导致 LLM 选错参数）
- **避免使用 `oneOf`/`anyOf`**（部分模型支持不完善）

```python
# ✅ 推荐
schema = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "搜索关键词，支持中英文",
        },
        "limit": {
            "type": "integer",
            "description": "返回结果数量，1-20，默认 5",
            "default": 5,
        },
    },
    "required": ["query"],
}

# ❌ 不推荐
schema = {
    "type": "object",
    "properties": {},  # 缺少 properties
}
```

### 3.2 Description 编写指南

工具描述是 LLM 决定是否调用这个工具的关键依据：

- **第一句说清楚工具做什么**（30 字以内）
- **说明输入输出**（"输入搜索关键词，返回匹配的文档片段"）
- **说明适用场景**（"适用于需要跨文档检索信息的场景"）
- **说明限制**（"不支持正则表达式搜索"）

```python
description = (
    "搜索文档知识库，返回匹配的文档片段及其来源。"
    "输入：query(搜索关键词), limit(返回数量, 默认5)。"
    "适用于跨文档信息检索。不支持正则表达式。"
)
```

---

## 4. 工具测试

### 4.1 单元测试模板

```python
import pytest
from mcp.tool_manager import MCPToolManager, Tool

@pytest.mark.asyncio
async def test_my_tool_basic():
    """测试工具的基本调用路径。"""
    manager = MCPToolManager(api_key="test", base_url="http://localhost")
    manager.register(Tool(
        name="my_hello",
        description="Say hello",
        handler=my_tool_handler,
        schema={
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
        version="1.0.0",
    ))
    result = await manager.call("my_hello", {"name": "World"}, context={})
    assert result.success is True
    assert "Hello, World!" in str(result.data)


@pytest.mark.asyncio
async def test_my_tool_version_routing():
    """测试版本路由。"""
    manager = MCPToolManager(api_key="test", base_url="http://localhost")
    manager.register(Tool(
        name="my_hello", description="v1", handler=handler_v1,
        schema={}, version="1.0.0",
    ))
    manager.register(Tool(
        name="my_hello", description="v2", handler=handler_v2,
        schema={}, version="1.1.0",
    ))
    # 默认走最新版本
    result = await manager.call("my_hello", {}, context={})
    assert "v2" in str(result.data)
    # 热切换到旧版本
    manager.set_tool_version("my_hello", "1.0.0")
    result = await manager.call("my_hello", {}, context={})
    assert "v1" in str(result.data)
```

### 4.2 集成测试模板（含 ToolManager mock）

```python
@pytest.mark.asyncio
async def test_tool_with_agent_integration():
    """测试工具在 Agent 上下文中被正确过滤和调用。"""
    manager = MCPToolManager(api_key="test", base_url="http://localhost")
    manager.register(Tool(
        name="my_hello", description="...", handler=my_handler,
        schema={...},
        manifest=ToolManifest(
            tool_name="my_hello",
            allowed_agents=["general"],
            allowed_channels=["webchat"],
        ),
    ))
    # 验证 Agent 过滤
    defs = manager.get_function_definitions_for_agent("general", {})
    assert any(d["function"]["name"] == "my_hello" for d in defs)
    # technical agent 不应看到
    defs_tech = manager.get_function_definitions_for_agent("technical", {})
    assert not any(d["function"]["name"] == "my_hello" for d in defs_tech)
```

### 4.3 参考

- `tests/test_mcp_agent_refresh.py` — Agent 工具刷新测试
- `tests/test_tool_manager.py` — 工具管理器单元测试
- `tests/test_tool_router.py` — 工具路由测试

---

## 5. 环境 Profile 与调试

### 5.1 DOCFLOW_ENV 的作用

通过 `DOCFLOW_ENV` 环境变量切换整套工具集：

```bash
# 开发环境：启用 MCP 动态工具、ad-hoc 命令、自定义 Skill
DOCFLOW_ENV=dev python -m api.main

# 生产环境：安全加固，关闭 ad-hoc 命令
DOCFLOW_ENV=production python -m api.main
```

| Profile | MCP 动态工具 | ad-hoc 命令 | 自定义 Skill | 适用场景 |
|---------|-------------|-------------|-------------|---------|
| `dev` | ✅ 开启 | ✅ 允许 | ✅ 允许 | 本地开发 |
| `staging` | ✅ 开启 | ✅ 允许 | ❌ 关闭 | 预发布验证 |
| `production` | ❌ 关闭 | ❌ 强制禁止 | ❌ 关闭 | 生产环境 |

### 5.2 开发环境配置

创建 `config/mcp_servers.dev.json` 添加开发专用工具：

```json
{
  "servers": {
    "mock": {
      "transport": "stdio",
      "command": "python",
      "args": ["tests/fixtures/mock_mcp_server.py"],
      "env": [],
      "allowed_agents": ["general", "technical", "review"],
      "trusted": true
    }
  }
}
```

### 5.3 本地调试 MCP 工具

1. 设置环境变量 `DOCFLOW_ENV=dev`
2. 启动 DocFlow：`python -m api.main`
3. 调用 `/skills` API 确认工具已注册：`curl http://localhost:8000/skills`
4. 调用 `/skills?source=registry` 查看 Skill registry metadata
5. 查看日志确认 MCP 连接状态：`grep "MCP" logs/*.log`

---

## 6. 常见问题

### Q: 工具注册后 Agent 看不到？

检查清单：
1. `allowed_agents` 是否包含当前 Agent 类型？
2. `_AGENT_TOOL_WHITELIST` 是否包含工具名？
3. `tool_allowed_by_manifest()` 权限是否通过？
4. 当前 Skill 激活时是否限制了 `allowed_tools`？

### Q: MCP 外部工具连接失败？

1. 确认 `config/mcp_servers.json` 中 `command` 和 `args` 正确
2. 确认所需环境变量（`env` 字段）已设置
3. 检查日志中的 MCP 启动错误信息
4. 手动执行 command 验证 server 本身可运行

### Q: 版本切换不生效？

1. 确认已注册多个版本：`list_skills()` 查看 version 字段
2. 确认环境变量 `TOOL_VERSION_<name>` 设置正确
3. 版本切换是热更新，无需重启服务

### Q: 如何为生产环境配置工具集？

1. 设置 `DOCFLOW_ENV=production`
2. 在 `config/mcp_servers.json` 中只配置经过审计的 server
3. `mcp_servers.production.json` 会覆盖默认文件（若存在）
4. ad-hoc 命令在生产环境被强制禁用，安全不可绕过
