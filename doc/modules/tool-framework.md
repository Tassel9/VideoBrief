# MCP 工具框架

日期：2026-06-25

本文档详解 DocFlow 的 MCP 工具框架（`mcp/tool_manager.py`），包括工具注册、Schema 校验、缓存、熔断、Skill 扫描和 Agent 工具白名单。

---

## 一、模块职责

`mcp/tool_manager.py` 是 DocFlow 中所有 AI Skill 和 Tool 的统一管理中心。核心职责：工具注册、Schema 校验、调用缓存、故障熔断和统计追踪。

---

## 二、核心数据结构

### 2.1. Tool

```python
@dataclass
class Tool:
    name: str                           # 工具唯一名称
    description: str                    # LLM 可见的描述
    handler: Callable                   # 实际执行函数（async (params, context) -> Any）
    schema: Dict[str, Any]             # 输入 JSON Schema
    output_schema: Optional[Dict[str, Any]] = None  # 输出 JSON Schema
    category: str = "general"           # 分类（system / document / media / skill_meta 等）
    tags: List[str] = field(default_factory=list)   # 标签（read / write / search / admin）
    cache_ttl: float = 0.0             # 缓存 TTL（0=不缓存）
    timeout_s: float = 30.0            # 执行超时
    max_retries: int = 0               # 超时/瞬时故障重试次数（0=不重试）
    supports_rerank: bool = False      # 是否支持结果重排
    fallback: Optional[Callable] = None # 降级回调
    manifest: Optional[ToolManifest] = None  # 工具元数据声明
    # 运行时状态（不参与构造）：
    #   stats: ToolStats               # 调用统计
    #   breaker: CircuitBreaker        # 熔断器（自动创建）
```

### 2.2. ToolResult

```python
@dataclass
class ToolResult:
    success: bool
    data: Any                           # 工具返回值
    tool_name: str                      # 工具名称
    error: Optional[str] = None         # 错误信息
    cached: bool = False                # 是否来自缓存
    latency_ms: float = 0.0            # 执行耗时（秒）
    reranked: bool = False             # 是否经过重排
```

---

## 三、工具注册

### 3.1. 注册接口

```python
# mcp/tool_manager.py
class MCPToolManager:
    def register(self, tool: Tool) -> None
    def unregister(self, name: str) -> None
    def get(self, name: str) -> Optional[Tool]
    def list_all(self) -> List[Tool]
    def list_by_category(self, category: str) -> List[Tool]
```

### 3.2. 注册示例

```python
_tool_manager.register(Tool(
    name="doc_search",
    description="搜索文档知识库，返回最相关的文档片段",
    category="document",
    tags=["read", "search"],
    handler=_doc_search_handler,
    schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "搜索查询"},
            "doc_id": {"type": "string", "description": "限定文档 ID"},
            "top_k": {"type": "integer", "description": "返回结果数"},
        },
        "required": ["query"],
    },
    output_schema={"type": "object"},
    cache_ttl=300.0,
))
```

### 3.3. Schema 校验

工具调用前自动校验参数是否符合 `schema` 定义。非法参数返回明确错误，不执行 handler。

---

## 四、缓存机制

### 4.1. 缓存策略

工具结果缓存由 `cache_ttl` 控制：

- `cache_ttl = 0`：不缓存
- `cache_ttl > 0`：按 `(tool_name, hash(params))` 缓存，TTL 后过期

### 4.2. 缓存命中

工具调用时先查缓存，命中则跳过 handler 执行，标记 `cached=True`。

### 4.3. 缓存排除

以下工具不缓存：

- `load_skill` — 内容可能动态变化
- `read_tool_result` — 每次可能读不同 offset
- `read_compressed_content` — 同上
- 所有 `cache_ttl=0` 的工具

---

## 五、熔断器

### 5.1. 熔断策略

```python
class CircuitBreaker:
    """三态熔断器：CLOSED → OPEN → HALF_OPEN → CLOSED"""

    def __init__(self, failure_threshold: int = 5, recovery_s: float = 60.0):
        self.threshold   = failure_threshold  # 连续失败次数阈值
        self.recovery_s  = recovery_s          # 熔断恢复时间（秒）
        self.state       = CircuitState.CLOSED # 当前状态
        self.fail_count  = 0                   # 连续失败计数
        self.opened_at: Optional[float] = None # 熔断打开时间戳
```

### 5.2. 状态机

```text
CLOSED（正常）
  → 连续失败 > failure_threshold → OPEN（熔断）
  → recovery_s 后 → HALF_OPEN（半开）
  → 试探请求成功 → CLOSED
  → 试探请求失败 → OPEN
```

熔断时直接返回熔断错误，不执行 handler。

---

## 六、Agent 工具白名单

### 6.1. 白名单定义

不同 Agent 类型有各自的工具白名单：

```python
# _AGENT_SAFE_TOOLS: 只读安全工具
# _AGENT_WRITE_TOOLS: 写操作工具
# GeneralAgent 可调用: _AGENT_SAFE_TOOLS["general"] + _AGENT_WRITE_TOOLS["general"]
```

### 6.2. 可见工具过滤

Agent 请求工具列表时，按以下规则过滤：

1. Agent 类型白名单
2. manifest 注册状态
3. ActiveSkill 激活状态
4. 租户白名单（待实施）

---

## 七、Skill 扫描

### 7.1. Skill 定义文件

Skill 以 `SKILL.md` 文件形式存放在 `skills/` 和 `data/skills/` 目录：

```markdown
---
name: doc_summarize
description: 生成文档摘要
when_to_use: 用户要求对文档进行概述或总结时
allowed_tools: [doc_search]
allowed_agents: [general, technical]
---

# 文档摘要 Skill

## 步骤
1. 使用 doc_search 获取文档内容
2. 提取关键段落
3. 生成结构化摘要
...
```

### 7.2. L1 目录注入

所有 Skill 的名称和描述在 system prompt 中以 L1 目录形式注入。完整 Skill 内容通过 `load_skill` 工具按需加载。

### 7.3. 自动激活

高置信匹配到 Skill 时，`_maybe_auto_activate_skill()` 自动将 Skill 内容注入 system prompt。空闲 `SKILL_AUTO_UNLOAD_IDLE_ROUNDS` 轮后自动卸载。

---

## 八、工具调用流程

```text
LLM 请求 tool_call
  → MCPToolManager.call(name, params, context)
      ├─ Schema 校验
      ├─ 熔断状态检查
      ├─ 缓存命中检查
      ├─ before_tool_call hook（可阻断）
      ├─ handler 执行（计时）
      ├─ after_tool_call hook
      └─ 写入缓存（如果 cache_ttl > 0）
  → 返回 ToolResult
```

---

## 九、已注册工具速览

| 工具 | 分类 | 说明 |
|---|---|---|
| `doc_search` | document | 文档语义+关键词混合检索 |
| `doc_summarize` | document | 文档摘要生成 |
| `doc_keywords` | document | 关键词抽取 |
| `doc_proofread` | document | 文档纠错 |
| `web_search` | search | DuckDuckGo 联网搜索 |
| `load_skill` | skill_meta | 按需加载 Skill 完整内容 |
| `create_skill` | skill_meta | 创建自定义 Skill（需 admin） |
| `read_tool_result` | system | 读取持久化工具结果 |
| `read_compressed_content` | system | 读取压缩原文 |
| `compact` | system | Agent 主动压缩历史 |
| `connect_mcp` | mcp | 连接外部 MCP 服务器 |

---

## 十、关键环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `SKILL_AUTO_UNLOAD_IDLE_ROUNDS` | 5 | Skill 自动卸载轮数 |
| `TOOL_RESULT_PERSIST_ENABLED` | 0 | 工具结果持久化 |
| `CACHE_DEFAULT_TTL` | 300 | 缓存默认 TTL（秒） |

---

## 十一、相关文档

| 文档 | 说明 |
|---|---|
| [SKILL_LOADING_REQUIREMENT.md](../requirements/SKILL_LOADING_REQUIREMENT.md) | Skill 加载需求 |
| [SKILL_CONFLICT_RESOLUTION_REQUIREMENT.md](../requirements/SKILL_CONFLICT_RESOLUTION_REQUIREMENT.md) | Skill 冲突仲裁 |
| [MCP_DYNAMIC_SERVER_REQUIREMENT.md](../requirements/MCP_DYNAMIC_SERVER_REQUIREMENT.md) | MCP 动态服务 |
| [agent-framework.md](agent-framework.md) | Agent 框架 |
