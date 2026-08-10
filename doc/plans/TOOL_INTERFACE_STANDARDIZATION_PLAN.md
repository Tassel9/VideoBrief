# DocFlow 工具输入输出接口标准化 — 实施方案

日期：2026-06-27

> 文档定位：工具输入输出接口标准化（R-TIS01~R-TIS07）的技术实施方案、改动清单、测试策略和状态追踪。
> 何时阅读：开始编码前阅读，了解具体怎么改、改哪些文件。
> 不负责：不展开需求背景和验收标准；需求定义看 `TOOL_INTERFACE_STANDARDIZATION_REQUIREMENT.md`。
> 前置依赖：R-TRS01/02/03（工具路由/超时重试/参数追问）已落地；Prompt 版本治理（`prompt_registry.py`）已落地可作为参考。

---

## 1. 实施总览

```text
Phase 1（P0，2-4d）: 基础设施 — 统一输出结构 + 统一错误码
  ├─ 1.1 新增 mcp/unified_output.py（UnifiedToolOutput / OutputStatus / OutputMeta）
  ├─ 1.2 新增 mcp/error_codes.py（ErrorCode 枚举 + ErrorInfo dataclass）
  ├─ 1.3 ToolResult 集成 UnifiedToolOutput 和 ErrorInfo
  ├─ 1.4 改造所有文件工具返回
  └─ 1.5 改造 MCPToolManager.call() 错误路径

Phase 2（P1，1d）: 强化规范 — 枚举参数 + 工具版本
  ├─ 2.1 改造 plan_document / export_document / doc_search / list_documents 的 enum 参数
  ├─ 2.2 ToolSpec / Tool 增加 version 字段
  └─ 2.3 ToolManifest 增加 min_agent_version / breaking_since

Phase 3（P2，1.5d）: 完善治理 — output_schema 强制 + 元数据补全
  ├─ 3.1 为核心工具补充 output_schema
  ├─ 3.2 MCPToolManager.call() 中增加 schema 校验
  └─ 3.3 ToolManifest 增加 idempotent / estimated_cost

Phase 4（P3，0.5d）: 体验优化 — 参数名语义优化
  ├─ 4.1 limit → max_lines, pattern → glob_pattern（保留旧别名）
  └─ 4.2 ReAct 工具描述中声明新参数名
```

---

## 2. 状态口径

| 状态 | 含义 |
|------|------|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |

## 2.1 当前状态（2026-06-27）

| Phase | 编号 | 需求 | 状态 |
|-------|------|------|------|
| Phase 1 (P0) | R-TIS01 | 统一输出结构 | 🟢 已完成 |
| Phase 1 (P0) | R-TIS02 | 统一错误码体系 | 🟢 已完成 |
| Phase 2 (P1) | R-TIS03 | 枚举参数强化 | 🟢 已完成 |
| Phase 2 (P1) | R-TIS04 | 工具版本管理 | 🟢 已完成 |
| Phase 3 (P2) | R-TIS05 | output_schema 强制校验 | 🟢 已完成 |
| Phase 3 (P2) | R-TIS06 | 元数据补全 | 🟢 已完成 |
| Phase 4 (P3) | R-TIS07 | 参数名语义优化 | 🟢 已完成 |

---

## 3. Phase 1：基础设施（R-TIS01 + R-TIS02）

### 3.1 架构变更

**当前架构**（工具返回路径）：

```text
tool.handler(params, context)
  └─ 返回: Any (dict / list / str，结构各异)
       └─ ToolResult(data=返回, success=bool, error=str)
            └─ ReAct 循环消费 ToolResult.data
```

**目标架构**：

```text
tool.handler(params, context)
  └─ 返回: Any
       └─ MCPToolManager.call()
            ├─ 包装为 UnifiedToolOutput
            │     ├─ status: OutputStatus (success|error|empty|partial)
            │     ├─ data: Any (核心结果)
            │     ├─ error: ErrorInfo? (type/code/message/retryable)
            │     └─ meta: OutputMeta (tool_name/latency_ms/cached/truncated/result_count)
            └─ ToolResult(output=UnifiedToolOutput, 保留 success/data/error 向后兼容)
                 └─ ReAct 循环消费 ToolResult.data（不变）+ ToolResult.output（新）
```

### 3.2 新增文件：`mcp/error_codes.py`

```python
# mcp/error_codes.py — 统一错误码体系（R-TIS02）
"""Unified error codes for DocFlow tool invocations."""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


class ErrorCode(Enum):
    # ── 参数类 ──
    MISSING_REQUIRED_PARAM = "MISSING_REQUIRED_PARAM"
    INVALID_PARAM_TYPE      = "INVALID_PARAM_TYPE"
    INVALID_PARAM_VALUE     = "INVALID_PARAM_VALUE"

    # ── 资源类 ──
    RESOURCE_NOT_FOUND      = "RESOURCE_NOT_FOUND"
    RESOURCE_ALREADY_EXISTS = "RESOURCE_ALREADY_EXISTS"

    # ── 权限类 ──
    PERMISSION_DENIED       = "PERMISSION_DENIED"
    APPROVAL_REQUIRED       = "APPROVAL_REQUIRED"

    # ── 系统类 ──
    TIMEOUT                 = "TIMEOUT"
    CIRCUIT_OPEN            = "CIRCUIT_OPEN"
    RATE_LIMITED            = "RATE_LIMITED"
    INTERNAL_ERROR          = "INTERNAL_ERROR"

    # ── 数据类 ──
    CONTENT_TRUNCATED       = "CONTENT_TRUNCATED"
    EMPTY_RESULT            = "EMPTY_RESULT"


@dataclass
class ErrorInfo:
    """Structured error information for tool call results."""
    type: ErrorCode
    message: str
    retryable: bool = False
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type.value,
            "message": self.message,
            "retryable": self.retryable,
            "details": self.details,
        }
```

### 3.3 新增文件：`mcp/unified_output.py`

```python
# mcp/unified_output.py — 统一工具输出结构（R-TIS01）
"""Unified output structure for all DocFlow tools."""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional

from mcp.error_codes import ErrorInfo


class OutputStatus(Enum):
    SUCCESS = "success"
    ERROR   = "error"
    EMPTY   = "empty"
    PARTIAL = "partial"


@dataclass
class OutputMeta:
    """Metadata about the tool execution result."""
    tool_name: str = ""
    latency_ms: float = 0.0
    cached: bool = False
    truncated: bool = False
    result_count: int = 0
    reranked: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tool_name": self.tool_name,
            "latency_ms": self.latency_ms,
            "cached": self.cached,
            "truncated": self.truncated,
            "result_count": self.result_count,
            "reranked": self.reranked,
        }


@dataclass
class UnifiedToolOutput:
    """Standardized output for every DocFlow tool invocation.

    All tool handlers SHOULD return data that can be wrapped into this structure.
    The MCPToolManager.call() method is responsible for wrapping raw handler
    output into UnifiedToolOutput.
    """
    status: OutputStatus
    data: Any = None
    error: Optional[ErrorInfo] = None
    meta: OutputMeta = field(default_factory=OutputMeta)

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "status": self.status.value,
            "data": self.data,
        }
        if self.error:
            result["error"] = self.error.to_dict()
        result["meta"] = self.meta.to_dict()
        return result

    @classmethod
    def success(cls, data: Any, **meta_kwargs) -> "UnifiedToolOutput":
        count = _result_count(data)
        return cls(
            status=OutputStatus.SUCCESS,
            data=data,
            meta=OutputMeta(result_count=count, **meta_kwargs),
        )

    @classmethod
    def error(cls, error_info: ErrorInfo, **meta_kwargs) -> "UnifiedToolOutput":
        return cls(
            status=OutputStatus.ERROR,
            error=error_info,
            meta=OutputMeta(**meta_kwargs),
        )

    @classmethod
    def empty(cls, message: str = "", **meta_kwargs) -> "UnifiedToolOutput":
        return cls(
            status=OutputStatus.EMPTY,
            data={"message": message, "items": []},
            meta=OutputMeta(result_count=0, **meta_kwargs),
        )

    @classmethod
    def partial(cls, data: Any, reason: str, **meta_kwargs) -> "UnifiedToolOutput":
        count = _result_count(data)
        return cls(
            status=OutputStatus.PARTIAL,
            data=data,
            error=ErrorInfo(
                type=ErrorCode.CONTENT_TRUNCATED,
                message=reason,
                retryable=False,
            ) if reason else None,
            meta=OutputMeta(truncated=True, result_count=count, **meta_kwargs),
        )


def _result_count(data: Any) -> int:
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        # 含 files / items / results 等列表字段的，取第一个列表的长度
        for key in ("files", "items", "results", "data"):
            if isinstance(data.get(key), list):
                return len(data[key])
    return 1 if data is not None else 0
```

### 3.4 改造 `ToolResult`

**文件**：`mcp/tool_manager.py`（`ToolResult` dataclass）

**改动要点**：
1. `ToolResult` 增加 `output: Optional[UnifiedToolOutput] = None` 字段
2. `ToolResult` 增加 `schema_validated: bool = False` 字段（供 R-TIS05 output_schema 校验使用）
3. `ToolResult` 保留 `success`、`data`、`error`、`cached`、`latency_ms`、`reranked` 字段（向后兼容）
4. 新增工厂方法 `ToolResult.from_output(output: UnifiedToolOutput)`
5. `MCPToolManager.call()` 所有返回路径统一通过 `UnifiedToolOutput` 构造 `ToolResult`

**兼容性保证**：
- 现有代码中 `result.success`、`result.data`、`result.error` 保持不变
- 新代码可优先使用 `result.output.status`、`result.output.error.retryable` 等
- `get_function_definitions_for_agent()` → LLM 侧不受影响（function schema 不变）

### 3.5 改造文件工具返回

**文件**：`mcp/tool_manager.py`（`call()` 方法内增加 `_wrap_handler_output()` helper）

**改动要点**：
`tools/file_tools.py` 中各 handler 的返回 dict 不变（保持向后兼容），但 `MCPToolManager.call()` 在拿到 handler 返回值后自动检测并统一包装为 `UnifiedToolOutput`。

`call()` 中增加 `_wrap_handler_output()` helper：

```python
def _wrap_handler_output(
    raw: Any,
    tool_name: str,
    latency_ms: float,
    cached: bool = False,
    reranked: bool = False,
) -> UnifiedToolOutput:
    """Wrap raw handler output into UnifiedToolOutput.

    Handles four patterns:
    1. Already UnifiedToolOutput → pass through
    2. dict with success=True → wrap as success (keep message in data)
    3. dict with success=False → wrap as error (generic INTERNAL_ERROR;
       for precise error codes, handlers should return UnifiedToolOutput directly)
    4. Other (list, str, dict without success key) → treat as success
        注：空列表 [] 也归类为 success，handler 如需精确表达"无结果"
        应显式返回 UnifiedToolOutput.empty()
    """
    if isinstance(raw, UnifiedToolOutput):
        raw.meta.tool_name = tool_name
        raw.meta.latency_ms = latency_ms
        raw.meta.cached = cached
        raw.meta.reranked = reranked
        return raw

    if isinstance(raw, dict) and "success" in raw:
        if raw["success"] is True:
            # 保留 message 在 data 中（成功消息对模型有信息价值），仅移除 success 标记
            data = {k: v for k, v in raw.items() if k != "success"}
            return UnifiedToolOutput.success(
                data=data,
                tool_name=tool_name,
                latency_ms=latency_ms,
                cached=cached,
                reranked=reranked,
            )
        else:
            # 注意：此处统一映射为 INTERNAL_ERROR，精确错误码需 handler 返回 UnifiedToolOutput
            return UnifiedToolOutput.error(
                ErrorInfo(
                    type=ErrorCode.INTERNAL_ERROR,
                    message=raw.get("message", "Unknown error"),
                ),
                tool_name=tool_name,
                latency_ms=latency_ms,
            )

    # Default: treat as success (includes plain lists, strings, dicts without success key)
    return UnifiedToolOutput.success(
        data=raw,
        tool_name=tool_name,
        latency_ms=latency_ms,
        cached=cached,
        reranked=reranked,
    )
```

### 3.6 改造 `MCPToolManager.call()` 错误路径

**文件**：`mcp/tool_manager.py`（`call()` 方法）

**改动要点**（按错误路径逐一改造）：

| 当前错误路径 | 当前 error 值 | 改造后 ErrorInfo |
|-------------|--------------|-----------------|
| 工具不存在 | `f"工具不存在: {name}"` | `ErrorInfo(ErrorCode.RESOURCE_NOT_FOUND, ..., retryable=False)` |
| 策略不允许 | `"tool not allowed by channel/session policy"` | `ErrorInfo(ErrorCode.PERMISSION_DENIED, ..., retryable=False)` |
| web_search 禁用 | `"web_search disabled for this request"` | `ErrorInfo(ErrorCode.PERMISSION_DENIED, ..., retryable=False)` |
| 熔断中 | `f"工具熔断中: {name}，请稍后重试"` | `ErrorInfo(ErrorCode.CIRCUIT_OPEN, ..., retryable=True)` |
| 缺参数 | `"missing_params"` | `ErrorInfo(ErrorCode.MISSING_REQUIRED_PARAM, ..., details={"missing": [...]})` |
| 执行超时 | `"执行超时"` | `ErrorInfo(ErrorCode.TIMEOUT, ..., retryable=True)` |
| 执行异常 | `str(ex)` | `ErrorInfo(ErrorCode.INTERNAL_ERROR, str(ex), retryable=False)` |
| 审批待处理 | 现路径（`_requires_runtime_approval`），当前缺 ErrorInfo | `ErrorInfo(ErrorCode.APPROVAL_REQUIRED, ..., retryable=False)` |

### 3.7 Agent 工具结果对齐

**文件**：`agents/agent_tool.py`（`AgentToolResult`）

**改动要点**：
`AgentToolResult` 增加 `to_unified_output()` 方法，使 Agent 工具结果也能统一包装：

```python
def to_unified_output(self) -> UnifiedToolOutput:
    if self.success:
        return UnifiedToolOutput.success(
            data={"content": self.content, "agent_type": self.agent_type},
            tool_name=f"agent_{self.agent_type}",
            latency_ms=self.latency_ms,
        )
    else:
        code = ErrorCode.INTERNAL_ERROR
        if self.error == "missing_input":
            code = ErrorCode.MISSING_REQUIRED_PARAM
        elif self.error == "max_depth_exceeded":
            code = ErrorCode.INVALID_PARAM_VALUE
        return UnifiedToolOutput.error(
            ErrorInfo(type=code, message=self.error or "Agent tool failed"),
            tool_name=f"agent_{self.agent_type}",
            latency_ms=self.latency_ms,
        )
```

---

## 4. Phase 2：强化规范（R-TIS03 + R-TIS04）

### 4.1 枚举参数改造

**文件**：`api/main.py`（工具注册区域，约 L1437-L1510）

**改动清单**：

| 工具 | 参数 | 改造前 | 改造后 |
|------|------|--------|--------|
| `plan_document` | `doc_type` | `{"type": "string", "description": "文档类型: report|guide|summary|proposal|spec|general"}` | `{"type": "string", "enum": ["report", "guide", "summary", "proposal", "spec", "general"]}` |
| `export_document` | `format` | `{"type": "string"}` | `{"type": "string", "enum": ["docx", "pdf", "html", "md", "txt"]}` |
| `list_documents` | `doc_type` | `{"type": "string"}` | `{"type": "string", "enum": ["md", "docx", "txt", "pdf", "html"]}` |

**文件**：`mcp/document_skills.py`（`doc_search` handler）

`retrieval_mode` 参数从 `str(params.get("retrieval_mode") or params.get("mode") or "hybrid")` 改为仅接受 `"hybrid" | "vector" | "bm25"`，拒绝未知值并返回 `ErrorCode.INVALID_PARAM_VALUE`。

### 4.2 工具版本管理

**文件**：`mcp/tool_spec.py`（`ToolSpec` dataclass）

```python
@dataclass
class ToolSpec:
    description: str
    handler: Callable
    schema: Dict[str, Any]
    category: str = "general"
    tags: List[str] = field(default_factory=list)
    output_schema: Optional[Dict[str, Any]] = None
    cache_ttl: float = 0.0
    timeout_s: float = 30.0
    supports_rerank: bool = False
    fallback: Optional[Callable] = None
    manifest: Optional[ToolManifest] = None
    # ── R-TIS04 新增 ──
    version: str = "1.0.0"
    deprecated: bool = False
    superseded_by: Optional[str] = None
```

**文件**：`mcp/tool_manager.py`（`Tool` dataclass）

同步增加 `version`、`deprecated`、`superseded_by` 字段。

**文件**：`mcp/tool_manifest.py`（`ToolManifest` dataclass）

```python
@dataclass(frozen=True)
class ToolManifest:
    # ... 现有字段保持不变 ...
    # ── R-TIS04 新增 ──
    min_agent_version: Optional[str] = None
    breaking_since: Optional[str] = None
```

**文件**：`api/main.py`（工具注册区域）

所有 `ToolSpec` 注册处显式声明版本。现有工具统一 `version="1.0.0"`。

**文件**：`mcp/tool_manager.py`（`get_function_definitions()`）

`to_function_definition()` 的 `description` 字段追加 `[v{version}]` 后缀（可配置），使模型感知工具版本：

```python
version_suffix = f" [v{self.version}]" if _include_version_in_desc else ""
return {
    "type": "function",
    "function": {
        "name": self.name,
        "description": self.description[:1024] + version_suffix,
        "parameters": params_schema,
    },
}
```

环境变量 `TOOL_INCLUDE_VERSION_IN_DESC=1` 控制，默认关闭（避免干扰现有模型行为）。

---

## 5. Phase 3：完善治理（R-TIS05 + R-TIS06）

### 5.1 output_schema 补充

**文件**：`api/main.py`（工具注册区域）

为目标工具补充 `output_schema`：

```python
# 示例：write_document
"write_document": ToolSpec(
    # ... 现有字段 ...
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["success", "error"]},
            "data": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "size": {"type": "integer"},
                },
                "required": ["path", "size"],
            },
        },
        "required": ["status", "data"],
    },
)
```

至少为以下工具补充：
- `write_document`、`read_document`、`edit_document`、`list_documents`、`export_document`
- `doc_search`、`knowledge_search`

### 5.2 schema 校验集成

**文件**：`mcp/tool_manager.py`（`call()` 方法）

在 handler 成功返回后、构造 `ToolResult` 之前，插入校验逻辑：

```python
if tool.output_schema is not None:
    try:
        jsonschema.validate(instance=data, schema=tool.output_schema)
        schema_validated = True
    except jsonschema.ValidationError as ve:
        schema_validated = False
        logger.warning("Tool %s output schema validation failed: %s", name, ve.message)
        if os.getenv("TOOL_ENFORCE_OUTPUT_SCHEMA", "0") == "1":
            result = ToolResult.from_output(UnifiedToolOutput.error(
                ErrorInfo(ErrorCode.INTERNAL_ERROR, f"Output schema violation: {ve.message}"),
                tool_name=name, latency_ms=latency_ms,
            ))
            result.schema_validated = False
            # ... 记录审计 ...
            return result
    # 正常路径：将 schema_validated 标记写入 ToolResult
    result.schema_validated = schema_validated
```

需要在 `requirements-headroom.txt` 中增加 `jsonschema` 依赖（如尚未添加）。

### 5.3 元数据补全

**文件**：`mcp/tool_manifest.py`

`ToolManifest` 增加字段：

```python
@dataclass(frozen=True)
class ToolManifest:
    # ... 现有字段 ...
    # ── R-TIS06 新增 ──
    idempotent: bool = False
    estimated_cost: str = "low"  # low | medium | high
```

**文件**：`mcp/tool_manifest.py`（`DEFAULT_TOOL_MANIFESTS`）

逐工具标注：

| 工具 | idempotent | estimated_cost | 理由 |
|------|-----------|---------------|------|
| `knowledge_search` | True | medium | 纯读取，但涉及向量检索有一定延迟 |
| `doc_search` | True | medium | 同上 |
| `doc_summarize` | False | high | 调用 LLM，成本高且非幂等 |
| `doc_keywords` | False | high | 调用 LLM |
| `doc_proofread` | False | high | 调用 LLM |
| `web_search` | False | medium | 外部 API 调用 |
| `read_document` | True | low | 纯本地文件读取 |
| `list_documents` | True | low | 纯本地文件列表 |
| `write_document` | False | low | 文件写入非幂等 |
| `edit_document` | False | low | 文件修改非幂等 |
| `export_document` | False | medium | 文档格式转换 |
| `load_skill` | False | low | 有副作用（状态变更） |
| `unload_skill` | True | low | 幂等（卸载已卸载的无影响） |
| `read_tool_result` | True | low | 纯读取 |
| `agent_memory_search` | True | medium | 历史搜索 |
| `connect_mcp` | False | medium | 有副作用（建立连接） |
| `list_mcp_servers` | True | low | 纯读取 |
| `disconnect_mcp_server` | True | low | 幂等（断开已断开的无影响） |

---

## 6. Phase 4：体验优化（R-TIS07）

### 6.1 参数别名兼容

**文件**：`api/main.py`（`_normalize_file_tool_params` 函数区域）

为 `read_document` 和 `list_documents` 增加参数别名：

```python
def _normalize_file_tool_params(tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize parameter names, supporting legacy aliases."""
    p = dict(params)
    
    if tool_name == "read_document":
        # Support legacy 'limit' as alias for 'max_lines'
        if "max_lines" not in p and "limit" in p:
            p["max_lines"] = p.pop("limit")
    
    if tool_name == "list_documents":
        # Support legacy 'pattern' as alias for 'glob_pattern'
        if "glob_pattern" not in p and "pattern" in p:
            p["glob_pattern"] = p.pop("pattern")
    
    return p
```

同时更新 `read_document` handler 签名，优先接受 `max_lines` 参数：

```python
async def read_document(
    path: str,
    max_lines: Optional[int] = None,
    limit: Optional[int] = None,  # deprecated alias
    ...
) -> Dict[str, Any]:
    effective_limit = max_lines if max_lines is not None else limit
    ...
```

### 6.2 工具描述更新

在 `api/main.py` 的 `ToolSpec` 注册处更新 description，引导模型使用新参数名：

```python
"read_document": ToolSpec(
    description="读取文档内容。参数 max_lines 限制读取行数（旧名 limit 仍可用但建议用 max_lines）",
    ...
),
```

---

## 7. 文件改动清单

| 文件 | Phase | 改动类型 | 说明 |
|------|-------|---------|------|
| `mcp/error_codes.py` | Phase 1 | **新增** | ErrorCode 枚举 + ErrorInfo dataclass |
| `mcp/unified_output.py` | Phase 1 | **新增** | UnifiedToolOutput / OutputStatus / OutputMeta |
| `mcp/tool_manager.py` | Phase 1 | 修改 | ToolResult 增加 output 字段；call() 所有路径改造成 UnifiedToolOutput + ErrorInfo；增加 _wrap_handler_output() |
| `mcp/tool_spec.py` | Phase 2 | 修改 | ToolSpec 增加 version/deprecated/superseded_by |
| `mcp/tool_manifest.py` | Phase 2+3 | 修改 | ToolManifest 增加 min_agent_version/breaking_since（Phase 2）+ idempotent/estimated_cost（Phase 3）；DEFAULT_TOOL_MANIFESTS 补全元数据 |
| `tools/file_tools.py` | Phase 1+4 | 修改 | Phase 1: 不修改（由 call() 统一包装）；Phase 4: read_document 增加 max_lines 别名 |
| `agents/agent_tool.py` | Phase 1 | 修改 | AgentToolResult 增加 to_unified_output() |
| `api/main.py` | Phase 1+2+3+4 | 修改 | Phase 2: enum 参数改造；Phase 3: output_schema 补充；Phase 4: 参数别名 + 描述更新 |
| `mcp/document_skills.py` | Phase 2 | 修改 | doc_search 的 retrieval_mode 改为 enum 校验 |

---

## 8. 测试策略

### 8.1 单元测试

| 测试文件 | 覆盖内容 |
|---------|---------|
| `tests/test_unified_output.py` | UnifiedToolOutput 工厂方法（success/error/empty/partial）；_wrap_handler_output 四种模式；向后兼容 ToolResult 字段 |
| `tests/test_error_codes.py` | ErrorInfo 序列化/反序列化；ErrorCode 覆盖所有 call() 错误路径 |
| `tests/test_tool_enum_params.py` | enum 参数校验（合法值通过、非法值拒绝）；向后兼容（旧值不过滤） |
| `tests/test_tool_version.py` | ToolSpec/Tool version 字段；ToolManifest min_agent_version；list_skills() 含版本信息 |
| `tests/test_output_schema_validation.py` | output_schema 校验通过/失败/强制模式 |
| `tests/test_tool_manifest_metadata.py` | idempotent/estimated_cost 标注正确性 |

### 8.2 集成测试

- 所有文件工具端到端调用验证返回结构符合 UnifiedToolOutput
- ReAct 循环中 ToolResult.data 仍可正常消费（回归测试）
- MCPToolManager.call() 各错误路径返回正确的 ErrorCode

### 8.3 回归测试

- 运行现有全量测试套件（`pytest`），确保无 regression
- 特别关注 `test_tool_robustness.py`（R-TRS01/02/03 测试），因为修改了同一模块
- 特别关注 `test_hook_and_permission_alignment.py`，因为 ToolSpec 结构变更

---

## 9. 风险与缓解

| 风险 | 影响 | 缓解措施 |
|------|------|---------|
| `ToolResult` 结构变更导致 ReAct 循环消费异常 | 高 | `ToolResult` 保留 success/data/error 字段不变，`output` 为新增可选字段；ReAct 循环不做任何修改 |
| `_wrap_handler_output()` 误判 handler 返回格式 | 中 | 增加日志；四种模式逐步匹配；灰度开关 `TOOL_UNIFIED_OUTPUT_ENABLED` 默认开启，异常时可关闭 |
| enum 参数改造导致现有调用失败 | 中 | enum 值覆盖所有当前合法输入；如有遗漏，先增加 enum 值再上线 |
| `output_schema` 校验过于严格导致线上误报 | 低 | 默认仅 WARNING 日志，`TOOL_ENFORCE_OUTPUT_SCHEMA=1` 才强制报错 |
| `jsonschema` 依赖缺失 | 低 | 仅在 `TOOL_ENFORCE_OUTPUT_SCHEMA=1` 且 output_schema 不为 None 时才 import `jsonschema`，懒加载 |

---

## 10. 里程碑

| 里程碑 | 完成标准 | 预计日期 |
|--------|---------|---------|
| M1: Phase 1 完成 | UnifiedToolOutput + ErrorCode 落地；所有文件工具 + call() 错误路径对齐；Agent 工具对齐；测试通过 | 待定 |
| M2: Phase 2 完成 | 4 个枚举参数改造完成（plan_document/doc_search/export_document/list_documents）；ToolSpec/Tool/Manifest version 字段落地 | 待定 |
| M3: Phase 3 完成 | 7+ 工具补充 output_schema；idempotent/estimated_cost 全量标注 | 待定 |
| M4: Phase 4 完成 | 2 个参数别名兼容（limit→max_lines, pattern→glob_pattern）；工具描述更新 | 待定 |
| M5: 全量回归 | 全部现有测试通过；无性能退化 | 待定 |
