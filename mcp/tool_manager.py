"""
亮点：MCP 工具调用框架

核心问题：工具调用出错（检索不全、召回不好）怎么优化？

本模块的答案：
  1. 查询改写（Query Rewriting）—— 用 LLM 把用户原始问题扩写成多个角度的子查询，
     再合并去重，解决"召回不全"问题。
  2. 结果重排（Reranking）—— 对召回结果用 LLM 打分，按相关性重新排序，
     解决"召回不好/排序差"问题。
  3. 熔断器（Circuit Breaker）—— 连续失败超阈值时自动断开，防止雪崩。
  4. 结果缓存（TTL Cache）—— 相同参数直接返回缓存，减少重复调用。
  5. 降级策略（Fallback）—— 工具不可用时返回有意义的降级结果。
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from core.llm_client import AsyncLLMClient
from mcp.action_audit import ActionAuditLogger
from agents.approval_lifecycle import ApprovalLifecycleManager
from agents.pre_execution_pipeline import PreExecutionPipeline
from mcp.mcp_client import DocFlowMCPClient, MCPToolCallResult, MCPToolDef, StdioTransport
from mcp.mcp_registry import MCPServerConfig, MCPServerRegistry
from mcp.tool_manifest import ToolManifest, manifest_for_tool, tool_allowed_by_manifest
from mcp.structured_error import StructuredToolError, SuggestedAction  # R-TRE01
from mcp.error_codes import ErrorCode, ErrorInfo
from mcp.unified_output import UnifiedToolOutput, OutputStatus
from core.tool_result_store import normalize_tool_result_text, safe_json_truncate
from core.context_optimizer import (
    ContextOptimizationMode,
    ContextOptimizer,
    context_optimizer_config,
    env_int,
    headroom_rag_enabled,
    headroom_rag_mode,
)
logger = logging.getLogger(__name__)

# ── R-TRE05: 工具错误 Prometheus 指标 ──────────────────────────────────────
try:
    from prometheus_client import Counter
    _tool_errors_total = Counter(
        "docflow_tool_errors_total",
        "Total tool call errors by error_code and tool_name",
        ["error_code", "tool_name", "phase"],
    )
except ImportError:
    _tool_errors_total = None


def _record_structured_tool_error(structured_error: Optional[StructuredToolError], tool_name: str) -> None:
    """Emit the structured error through metrics and logs when available."""
    if structured_error is None:
        return
    if _tool_errors_total is not None:
        try:
            _tool_errors_total.labels(
                error_code=structured_error.error_code,
                tool_name=tool_name,
                phase=structured_error.phase.value,
            ).inc()
        except Exception:
            logger.debug("tool.error.metric_failed tool=%s", tool_name, exc_info=True)
    logger.error(structured_error.to_log())


# ── 数据结构 ──────────────────────────────────────────────────────────────────

class CircuitState(Enum):
    CLOSED    = "closed"     # 正常
    OPEN      = "open"       # 熔断，拒绝请求
    HALF_OPEN = "half_open"  # 探测恢复


@dataclass
class ToolResult:
    success:        bool
    data:           Any
    tool_name:      str
    error:          Optional[str] = None
    cached:         bool = False
    latency_ms:     float = 0.0
    reranked:       bool = False
    output:         Optional["UnifiedToolOutput"] = None  # R-TIS01
    schema_validated: bool = False  # R-TIS05
    structured_error: Optional["StructuredToolError"] = None  # R-TRE01

    @classmethod
    def from_output(cls, output: "UnifiedToolOutput") -> "ToolResult":
        is_ok = output.status in (OutputStatus.SUCCESS, OutputStatus.EMPTY, OutputStatus.PARTIAL)
        return cls(
            success=is_ok, data=output.data, tool_name=output.meta.tool_name,
            error=output.error.message if output.error else None,
            cached=output.meta.cached, latency_ms=output.meta.latency_ms,
            reranked=output.meta.reranked, output=output, schema_validated=False,
        )


@dataclass
class ParamValidationResult:
    """Structured result for soft parameter validation (R-TRS03)."""
    valid: bool
    missing: List[str] = field(default_factory=list)
    type_errors: List[str] = field(default_factory=list)
    extra_params: List[str] = field(default_factory=list)   # 是否经过重排


@dataclass
class ToolContext:
    """工具执行上下文，在 MCPToolManager.call() 中构建并传递给工具 handler。"""
    request_id: str = ""
    run_id: str = ""
    execution_id: str = ""
    trace_id: str = ""
    user_id: str = ""
    tenant_id: str = "default"
    conv_id: str = ""
    doc_id: Optional[str] = None
    channel: str = ""
    account_id: str = ""
    sender_id: str = ""
    session_key: str = ""
    agent_id: str = ""
    repo_root: str = ""
    permission_level: str = "default"
    web_search_enabled: bool = False
    request: Optional[Any] = None  # Request 对象引用，用于 scratchpad 等

    @property
    def scratchpad(self) -> dict:
        """当前请求的草稿本，工具可写入以记录进度。"""
        if self.request and hasattr(self.request, 'scratchpad'):
            return self.request.scratchpad
        return {}


@dataclass
class ToolStats:
    """工具运行时统计，供 Monitor 读取。"""
    total:              int = 0
    success:            int = 0
    failed:             int = 0
    total_latency_ms:   float = 0.0
    consecutive_fails:  int = 0

    @property
    def success_rate(self) -> float:
        return self.success / self.total if self.total else 1.0

    @property
    def avg_latency_ms(self) -> float:
        return self.total_latency_ms / self.total if self.total else 0.0


# ── 熔断器 ────────────────────────────────────────────────────────────────────

class CircuitBreaker:
    """
    三态熔断器：CLOSED → OPEN → HALF_OPEN → CLOSED

    连续失败 failure_threshold 次后打开；
    打开 recovery_s 秒后进入 HALF_OPEN 探测；
    探测成功则关闭，失败则重新打开。
    """

    def __init__(self, failure_threshold: int = 5, recovery_s: float = 60.0):
        self.threshold   = failure_threshold
        self.recovery_s  = recovery_s
        self.state       = CircuitState.CLOSED
        self.fail_count  = 0
        self.opened_at:  Optional[float] = None

    def allow(self) -> bool:
        if self.state == CircuitState.CLOSED:
            return True
        if self.state == CircuitState.OPEN:
            if time.monotonic() - self.opened_at >= self.recovery_s:  # type: ignore
                self.state = CircuitState.HALF_OPEN
                return True
            return False
        return True  # HALF_OPEN：放行一次探测

    def record_success(self) -> None:
        self.fail_count = 0
        self.state = CircuitState.CLOSED

    def record_failure(self) -> None:
        self.fail_count += 1
        if self.fail_count >= self.threshold:
            self.state     = CircuitState.OPEN
            self.opened_at = time.monotonic()
            logger.warning(f"熔断器打开（连续失败 {self.fail_count} 次）")


# ── 工具定义 ──────────────────────────────────────────────────────────────────

@dataclass
class Tool:
    name:        str
    description: str
    handler:     Callable                    # async (params, context) -> Any
    schema:      Dict[str, Any]              # JSON Schema
    output_schema: Optional[Dict[str, Any]] = None
    input_schema: Optional[Dict[str, Any]] = None   # R-TCO01: 输入 schema（用于依赖推断）
    category:    str = "general"
    tags:        List[str] = field(default_factory=list)
    cache_ttl:   float = 0.0                 # 0 = 不缓存
    timeout_s:   float = 30.0
    max_retries: int = 1                     # R-TRS02/R-DL04: 超时/瞬时故障重试次数（1=允许一次重试）
    supports_rerank: bool = False            # 是否支持结果重排
    fallback:    Optional[Callable] = None    # sync/async (params, context, error) -> Any
    manifest:    Optional[ToolManifest] = None
    version:     str = "0.0.0"                # R-PTS03: 工具版本号（SemVer）
    deprecated:  bool = False                 # R-TIS04: 是否已废弃
    superseded_by: Optional[str] = None       # R-TIS04: 替代工具名
    depends_on: Optional[List[str]] = None     # R-TCO01: 显式依赖的工具名列表
    cost_estimate: Optional[Any] = None        # R-TCO04: 成本估算（ToolCostEstimate 或 dict）
    cache_vary: Optional[Callable[[], Dict[str, Any]]] = None  # 运行时策略/索引版本维度

    # 运行时状态（不参与构造）
    stats:   ToolStats    = field(default_factory=ToolStats, init=False)
    breaker: CircuitBreaker = field(default_factory=CircuitBreaker, init=False)

    # R-PTS02: 幂等性 — 从 manifest 派生，manifest 缺失时按只读默认幂等
    @property
    def idempotent(self) -> bool:
        if self.manifest is not None:
            return self.manifest.idempotent
        # 无 manifest 时，按 read_write 推导（默认 read → True）
        return True

    # ── Phase 1: Function Calling 支持 ──────────────────────────────────────

    def to_function_definition(self) -> Dict[str, Any]:
        """将 Tool 转换为 OpenAI/DeepSeek function calling 兼容格式。

        Returns:
            {"type": "function", "function": {"name": ..., "description": ..., "parameters": ...}}
        """
        # 确保 parameters 是合法的 JSON Schema
        params_schema = self.schema or {
            "type": "object",
            "properties": {},
            "required": [],
        }
        # 兼容：部分历史 schema 缺少 type
        if "type" not in params_schema:
            params_schema = {"type": "object", "properties": params_schema}

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description[:1024],  # 部分模型有长度限制
                "parameters": params_schema,
            },
        }




# ── R-TIS01: Handler 输出统一包装 ─────────────────────────────────────────

def _wrap_handler_output(raw, tool_name, latency_ms, cached=False, reranked=False):
    """Wrap raw handler output into UnifiedToolOutput."""
    if isinstance(raw, UnifiedToolOutput):
        raw.meta.tool_name = tool_name
        raw.meta.latency_ms = latency_ms
        raw.meta.cached = cached
        raw.meta.reranked = reranked
        return raw
    if isinstance(raw, dict) and "success" in raw:
        if raw["success"] is True:
            data = {k: v for k, v in raw.items() if k != "success"}
            return UnifiedToolOutput.of_success(data=data, tool_name=tool_name, latency_ms=latency_ms, cached=cached, reranked=reranked)
        else:
            return UnifiedToolOutput.of_error(ErrorInfo(ErrorCode.INTERNAL_ERROR, raw.get("message", "Unknown error")), tool_name=tool_name, latency_ms=latency_ms)
    return UnifiedToolOutput.of_success(data=raw, tool_name=tool_name, latency_ms=latency_ms, cached=cached, reranked=reranked)

@dataclass
class MCPConnectionRecord:
    scope_id: str
    server_name: str
    client: DocFlowMCPClient
    registry_entry: MCPServerConfig
    connected_at: float
    last_used_at: float


@dataclass
class MCPProxyRecord:
    public_name: str
    server_name: str
    original_tool_name: str
    scopes: set[str] = field(default_factory=set)
    tool_defs: Dict[str, MCPToolDef] = field(default_factory=dict)


def mcp_scope_id_from_context(context: Dict[str, Any]) -> str:
    user_id = context.get("user_id") or context.get("sender_id") or "anonymous"
    session = context.get("session_key") or context.get("conv_id")
    if not session:
        raise ValueError("MCP tool requires session_key or conv_id for scope isolation")
    return f"{user_id}:{session}"


_MCP_TOOL_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")


def normalize_mcp_public_name(server: str, tool: str, max_len: int = 64) -> str:
    server_part = _MCP_TOOL_NAME_RE.sub("_", server).strip("_") or "server"
    tool_part = _MCP_TOOL_NAME_RE.sub("_", tool).strip("_") or "tool"
    base = f"mcp__{server_part}__{tool_part}"
    if len(base) <= max_len:
        return base
    digest = hashlib.sha1(base.encode("utf-8")).hexdigest()[:10]
    prefix_len = max(8, max_len - len(digest) - 2)
    return f"{base[:prefix_len]}__{digest}"


# ── MCP 工具管理器 ────────────────────────────────────────────────────────────

class MCPToolManager:
    """
    MCP 工具调用框架。

    核心优化链路（针对检索类工具）：
      用户查询 → 查询改写（多角度子查询）→ 并行召回 → 结果重排 → 返回 Top-K
    """

    def __init__(self, api_key: str, base_url: Optional[str] = None, model: str = "deepseek-v4-flash",
                 memory_manager: Optional[Any] = None):
        kwargs: Dict[str, Any] = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        self._client = AsyncLLMClient(**kwargs)
        self._model  = model
        self._memory_manager = memory_manager  # R-MT04 依赖注入
        self._current_conv_id: str = ""        # R-MT04 当前会话 ID
        self._tools: Dict[str, Tool] = {}
        self._cache: Dict[str, tuple] = {}   # key → (result, expire_at)
        # R-PTS03: 工具版本管理 — name → {version → Tool}
        self._tool_versions: Dict[str, Dict[str, Tool]] = {}
        self._audit_logger: Optional[ActionAuditLogger] = None
        self._approval_lifecycle: Optional[ApprovalLifecycleManager] = None
        self._mcp_registry: Optional[MCPServerRegistry] = None
        self._mcp_clients: Dict[tuple[str, str], DocFlowMCPClient] = {}
        self._mcp_connections: Dict[tuple[str, str], MCPConnectionRecord] = {}
        self._mcp_tool_index: Dict[str, MCPProxyRecord] = {}
        self._mcp_meta_registered = False
        # R-PTS01: 通过 EnvProfile 读取 MCP 开关，支持 profile 驱动的默认值
        try:
            from core.env_profile import get_env_profile
            _env = get_env_profile()
            self._mcp_enabled = _env.mcp_enabled
            self._mcp_allow_adhoc = _env.mcp_allow_adhoc
        except Exception:
            self._mcp_enabled = os.getenv("MCP_ENABLED", "0").lower() in ("1", "true", "yes")
            self._mcp_allow_adhoc = os.getenv("MCP_ALLOW_ADHOC_COMMANDS", "0").lower() in ("1", "true", "yes")
        self._mcp_max_servers_per_session = int(os.getenv("MCP_MAX_SERVERS_PER_SESSION", "3"))
        self._mcp_max_global_processes = int(os.getenv("MCP_MAX_GLOBAL_PROCESSES", "10"))
        self._mcp_max_tools_per_server = int(os.getenv("MCP_MAX_TOOLS_PER_SERVER", "64"))
        self._mcp_idle_ttl_seconds = int(os.getenv("MCP_IDLE_TTL_SECONDS", "1800"))
        self._mcp_max_result_bytes = int(os.getenv("MCP_MAX_RESULT_BYTES", "1048576"))

        # ── R-STC01: 统一执行前 Pipeline ──────────────────────────────────
        self._pipeline = PreExecutionPipeline(
            tool_manager=self,
            approval_lifecycle=self._approval_lifecycle,
            permission_gate=None,   # 由 api/main.py 通过 inject_permission_gate() 注入
            middleware=None,        # 由 BaseAgent 通过 inject_middleware() 注入
            audit_logger=self._audit_logger,
        )

    # ── 注册 / 注销 ───────────────────────────────────────────────────────────

    def _ensure_tool_indexes(self) -> None:
        if not hasattr(self, "_tools"):
            self._tools = {}
        if not hasattr(self, "_tool_versions"):
            self._tool_versions = {}

    def register(self, tool: Tool) -> None:
        """注册工具，支持多版本共存。

        同名工具按 version 区分存储。默认版本（_tools[name]）始终指向最新注册的版本，
        保持向后兼容。通过 _tool_versions 可按版本精确查找。
        """
        self._ensure_tool_indexes()
        self._tools[tool.name] = tool  # 默认版本：最新注册（向后兼容）
        if tool.name not in self._tool_versions:
            self._tool_versions[tool.name] = {}
        self._tool_versions[tool.name][tool.version] = tool
        logger.info("注册工具: %s v%s", tool.name, tool.version)

    def set_audit_logger(self, audit_logger: Optional[ActionAuditLogger]) -> None:
        self._audit_logger = audit_logger

    def set_approval_lifecycle(self, approval_lifecycle: Optional[ApprovalLifecycleManager]) -> None:
        self._ensure_mcp_runtime()
        self._approval_lifecycle = approval_lifecycle
        # 同步更新 Pipeline 中的审批管理器引用
        if hasattr(self, '_pipeline') and self._pipeline is not None:
            self._pipeline._approval_lifecycle = approval_lifecycle

    def inject_permission_gate(self, gate) -> None:
        """由 api/main.py 在 lifespan 中调用，注入 PermissionGate 到 Pipeline 第3层。"""
        if hasattr(self, '_pipeline') and self._pipeline is not None:
            self._pipeline._permission_gate = gate
            logger.info("PermissionGate 已注入 PreExecutionPipeline")

    def inject_middleware(self, middleware) -> None:
        """由 BaseAgent 注入类型化 MiddlewarePipeline 到执行边界。"""
        if hasattr(self, '_pipeline') and self._pipeline is not None:
            self._pipeline._middleware = middleware

    def set_mcp_registry(self, registry: Optional[MCPServerRegistry]) -> None:
        self._ensure_mcp_runtime()
        self._mcp_registry = registry

    def _pick_probe_tool(self) -> Optional[Tool]:
        """R-PTS02: 在 HALF_OPEN 状态选择探测工具，优先幂等、只读、低风险。"""
        candidates = [
            t for t in self._tools.values()
            if t.breaker.state == CircuitState.HALF_OPEN
        ]
        if not candidates:
            return None
        # 排序：幂等 > 非幂等；只读 > 写入
        candidates.sort(key=lambda t: (
            0 if t.idempotent else 1,
            0 if (t.manifest is not None and t.manifest.read_write == "read") else 1,
        ))
        return candidates[0]

    def unregister(self, name: str, version: Optional[str] = None) -> None:
        """注销工具。若指定版本则仅删除该版本；否则删除所有版本。"""
        self._ensure_tool_indexes()
        if version is not None:
            versions = self._tool_versions.get(name, {})
            versions.pop(version, None)
            if not versions:
                self._tool_versions.pop(name, None)
                self._tools.pop(name, None)
            elif self._tools.get(name) and getattr(self._tools[name], 'version', '0.0.0') == version:
                # 默认版本被删除，切换为剩余版本中最新的
                newest = sorted(versions.keys())[-1]
                self._tools[name] = versions[newest]
        else:
            self._tools.pop(name, None)
            self._tool_versions.pop(name, None)
        logger.info("注销工具: %s version=%s", name, version or "all")

    def set_tool_version(self, name: str, version: str) -> bool:
        """R-PTS03: 热切换工具的默认版本（无需重启）。

        Args:
            name: 工具名
            version: 目标版本号

        Returns:
            True 表示切换成功，False 表示版本不存在
        """
        self._ensure_tool_indexes()
        versions = self._tool_versions.get(name, {})
        if version not in versions:
            logger.warning("工具版本不存在: %s v%s", name, version)
            return False
        self._tools[name] = versions[version]
        logger.info("工具版本热切换: %s → v%s", name, version)
        return True

    def _resolve_tool_version(self, name: str) -> str:
        """R-PTS03: 解析应使用的工具版本。

        优先级: 环境变量 TOOL_VERSION_{name} > 配置中心（预留）> 当前默认版本
        """
        env_key = f"TOOL_VERSION_{name}"
        if env_key in os.environ:
            return os.environ[env_key]
        # 配置中心预留
        tool = self._tools.get(name)
        return getattr(tool, 'version', '0.0.0') if tool else '0.0.0'

    def assign_tool_version(
        self, tool_name: str, user_id: str, versions: Dict[str, float]
    ) -> str:
        """R-PTS03: 按权重灰度分配工具版本（一致性哈希路由）。

        基于 user_id hash 做一致性路由，同一用户始终走同一版本。

        Args:
            tool_name: 工具名
            user_id: 用户标识
            versions: 版本权重映射，如 {"1.0.0": 0.8, "1.1.0": 0.2}

        Returns:
            分配的版本号
        """
        import hashlib
        h = int(hashlib.md5(f"{tool_name}:{user_id}".encode()).hexdigest()[:8], 16)
        bucket = (h % 100) / 100.0
        cumulative = 0.0
        for version, weight in versions.items():
            cumulative += weight
            if bucket <= cumulative:
                return version
        return list(versions.keys())[-1] if versions else "0.0.0"

    def _ensure_mcp_runtime(self) -> None:
        """Initialize MCP runtime fields for tests that build via __new__."""
        if not hasattr(self, "_mcp_clients"):
            self._mcp_clients = {}
        if not hasattr(self, "_mcp_connections"):
            self._mcp_connections = {}
        if not hasattr(self, "_mcp_tool_index"):
            self._mcp_tool_index = {}
        if not hasattr(self, "_approval_lifecycle"):
            self._approval_lifecycle = None
        if not hasattr(self, "_mcp_registry"):
            self._mcp_registry = None
        if not hasattr(self, "_mcp_meta_registered"):
            self._mcp_meta_registered = False
        if not hasattr(self, "_mcp_enabled"):
            try:
                from core.env_profile import get_env_profile
                self._mcp_enabled = get_env_profile().mcp_enabled
            except Exception:
                self._mcp_enabled = os.getenv("MCP_ENABLED", "0").lower() in ("1", "true", "yes")
        if not hasattr(self, "_mcp_allow_adhoc"):
            try:
                from core.env_profile import get_env_profile
                self._mcp_allow_adhoc = get_env_profile().mcp_allow_adhoc
            except Exception:
                self._mcp_allow_adhoc = os.getenv("MCP_ALLOW_ADHOC_COMMANDS", "0").lower() in ("1", "true", "yes")
        if not hasattr(self, "_mcp_max_servers_per_session"):
            self._mcp_max_servers_per_session = int(os.getenv("MCP_MAX_SERVERS_PER_SESSION", "3"))
        if not hasattr(self, "_mcp_max_global_processes"):
            self._mcp_max_global_processes = int(os.getenv("MCP_MAX_GLOBAL_PROCESSES", "10"))
        if not hasattr(self, "_mcp_max_tools_per_server"):
            self._mcp_max_tools_per_server = int(os.getenv("MCP_MAX_TOOLS_PER_SERVER", "64"))
        if not hasattr(self, "_mcp_idle_ttl_seconds"):
            self._mcp_idle_ttl_seconds = int(os.getenv("MCP_IDLE_TTL_SECONDS", "1800"))
        if not hasattr(self, "_mcp_max_result_bytes"):
            self._mcp_max_result_bytes = int(os.getenv("MCP_MAX_RESULT_BYTES", "1048576"))
        if not hasattr(self, "_mcp_startup_status"):
            self._mcp_startup_status: Dict[str, Dict[str, Any]] = {}

    def register_mcp_meta_tools(self, registry: Optional[MCPServerRegistry] = None) -> None:
        self._ensure_mcp_runtime()
        if registry is not None:
            self._mcp_registry = registry
        if not self._mcp_enabled:
            logger.info("MCP dynamic tools disabled; meta tools not registered")
            return
        if self._mcp_meta_registered:
            return

        connect_schema: Dict[str, Any] = {
            "type": "object",
            "properties": {
                "server_name": {"type": "string"},
                "transport": {"type": "string", "enum": ["stdio", "streamable_http"]},
            },
            "required": ["server_name"],
        }
        if self._mcp_allow_adhoc:
            connect_schema["properties"]["command"] = {"type": "string"}
            connect_schema["properties"]["args"] = {"type": "array", "items": {"type": "string"}}

        self.register(Tool(
            name="connect_mcp",
            description=(
                "Connect a registered MCP server to the current session, making its tools available. "
                "**ALWAYS call this FIRST before using any tool whose name starts with 'mcp__'.** "
                "Use list_mcp_servers to see which servers are registered but not yet connected. "
                "A server needs to be connected only once per session."
            ),
            handler=lambda params, context: self.connect_mcp_server(
                str(params.get("server_name") or ""),
                context=context or {},
                transport=params.get("transport"),
                command=params.get("command"),
                args=params.get("args"),
            ),
            schema=connect_schema,
            category="mcp_management",
            tags=["mcp", "management"],
            timeout_s=float(os.getenv("MCP_CONNECT_TIMEOUT_SECONDS", "15")),
        ))
        self.register(Tool(
            name="list_mcp_servers",
            description=(
                "List all registered MCP servers and their connection status. "
                "Servers with connected=false need to be connected via connect_mcp before their tools can be used. "
                "Servers with connected=true are already active in the current session."
            ),
            handler=lambda params, context: self.list_mcp_servers(context=context or {}),
            schema={"type": "object", "properties": {}},
            category="mcp_management",
            tags=["mcp", "management", "read"],
        ))
        self.register(Tool(
            name="disconnect_mcp_server",
            description="Disconnect one MCP server from the current session.",
            handler=lambda params, context: self.disconnect_mcp_server(
                str(params.get("server_name") or ""),
                context=context or {},
            ),
            schema={
                "type": "object",
                "properties": {"server_name": {"type": "string"}},
                "required": ["server_name"],
            },
            category="mcp_management",
            tags=["mcp", "management"],
            timeout_s=10.0,
        ))
        self._mcp_meta_registered = True

    def list_skills(self) -> List[Dict[str, Any]]:
        """Return registered Tool definitions as AI Skill metadata."""
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "category": tool.category,
                "tags": tool.tags,
                "schema": tool.schema,
                "output_schema": tool.output_schema,
                "cache_ttl": tool.cache_ttl,
                "timeout_s": tool.timeout_s,
                "supports_rerank": tool.supports_rerank,
                "manifest": manifest_for_tool(tool).to_dict(),
                "risk_level": manifest_for_tool(tool).risk_level,
                "read_write": manifest_for_tool(tool).read_write,
                "requires_approval": manifest_for_tool(tool).requires_approval,
                "concurrency_safe": manifest_for_tool(tool).concurrency_safe,
                "idempotent": tool.idempotent,  # R-PTS02
                "version": tool.version,  # R-PTS03
                "gateway_exposed": manifest_for_tool(tool).gateway_exposed,
                "stats": {
                    "total": tool.stats.total,
                    "success_rate": round(tool.stats.success_rate, 3),
                    "avg_latency_ms": round(tool.stats.avg_latency_ms, 1),
                    "consecutive_fails": tool.stats.consecutive_fails,
                    "circuit_state": tool.breaker.state.value,
                },
            }
            for tool in self._tools.values()
        ]

    # ── Phase 1: Function Calling 工具定义导出 ─────────────────────────────

    # Agent 类型 → 允许的工具名称集合
    # 设计原则：每个 Agent 只看到与其职责相关的工具。
    # - general: 全功能（对话式文档助手）
    # - technical: 文档分析相关，不暴露审校工具
    # - review: 文档审校相关，可搜索文档内容（需要定位待审校段落）
    # - escalation: 无工具（人工复核占位，直接 LLM 回复）
    #
    # R-SH05: 拆分为 _AGENT_SAFE_TOOLS（只读）和 _AGENT_WRITE_TOOLS（写入）
    # _AGENT_TOOL_WHITELIST 保持为主字典（向后兼容），以下两个字典从中派生
    _AGENT_TOOL_WHITELIST: Dict[str, set] = {
        # create_skill 从 general 移除（R-SH05），仅 technical 可调用
        "general":   {"doc_search", "doc_table_query", "doc_summarize", "doc_keywords", "load_skill",
                      "read_tool_result", "read_compressed_content",
                      "knowledge_search", "agent_memory_search", "web_search",
                      "write_document", "read_document", "edit_document",
                      "list_documents", "export_document",
                      "connect_mcp", "list_mcp_servers", "disconnect_mcp_server"},
        "technical": {"doc_search", "doc_table_query", "doc_summarize", "doc_keywords", "load_skill",
                      "create_skill",
                      "read_tool_result", "read_compressed_content",
                      "knowledge_search", "web_search",
                      "read_document", "list_documents",
                      "connect_mcp", "list_mcp_servers", "disconnect_mcp_server"},
        "review":    {"doc_search", "doc_table_query", "doc_proofread", "load_skill", "read_tool_result", "read_compressed_content", "knowledge_search",
                      "web_search", "read_document", "edit_document",
                      "list_documents", "list_mcp_servers"},
        "code":      {"list_files", "search_text", "read_file", "git_status", "git_diff",
                      "todo_write", "read_tool_result", "load_skill", "unload_skill"},
        # escalation 无工具
    }

    _AGENT_SAFE_TOOLS: Dict[str, set] = {
        "general":   {"doc_search", "doc_table_query", "doc_summarize", "doc_keywords", "load_skill",
                      "unload_skill",
                      "read_tool_result", "read_compressed_content",
                      "knowledge_search", "agent_memory_search", "web_search",
                      "read_document", "list_documents",
                      "connect_mcp", "list_mcp_servers", "disconnect_mcp_server"},
        "technical": {"doc_search", "doc_table_query", "doc_summarize", "doc_keywords", "load_skill",
                      "unload_skill", "create_skill",
                      "read_tool_result", "read_compressed_content",
                      "knowledge_search", "web_search",
                      "read_document", "list_documents",
                      "connect_mcp", "list_mcp_servers", "disconnect_mcp_server"},
        "review":    {"doc_search", "doc_table_query", "doc_proofread", "load_skill", "unload_skill",
                      "read_tool_result", "read_compressed_content", "knowledge_search",
                      "web_search", "read_document", "edit_document",
                      "list_documents", "list_mcp_servers"},
        "code":      {"list_files", "search_text", "read_file", "git_status", "git_diff",
                      "todo_write", "read_tool_result", "read_compressed_content", "load_skill", "unload_skill"},
    }

    _AGENT_WRITE_TOOLS: Dict[str, set] = {
        "general":   {"write_document", "edit_document", "export_document"},
        "technical": set(),
        "review":    set(),
        "code":      set(),
    }

    def get_function_definitions(
        self, names: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        """返回已注册工具的 function calling 定义列表。

        Args:
            names: 可选，只返回指定名称的工具；None 返回全部

        Returns:
            [{"type": "function", "function": {...}}, ...]
        """
        tools = self._tools.values()
        if names:
            tools = [t for t in tools if t.name in names]
        return [t.to_function_definition() for t in tools]

    def get_function_definitions_for_agent(
        self, agent_type: str, context: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """返回某个 Agent 类型可用的 function calling 定义。"""
        self._ensure_mcp_runtime()
        allowed = self._AGENT_TOOL_WHITELIST.get(agent_type, set())
        # R-WR01: 活跃 Skill 工具约束（取交集）
        active_skill = (context or {}).get("_active_skill_context")
        if active_skill is not None and hasattr(active_skill, 'is_active'):
            if active_skill.is_active and active_skill.allowed_tools:
                allowed = allowed & active_skill.allowed_tools
            # 元工具始终保留
            allowed |= {"load_skill", "unload_skill", "read_tool_result"}
        scope_id = None
        if context:
            try:
                scope_id = mcp_scope_id_from_context(context)
            except ValueError:
                scope_id = None
        result: List[Dict[str, Any]] = []
        for name, tool in self._tools.items():
            if tool.category == "mcp_external":
                record = self._mcp_tool_index.get(name)
                if (
                    record is not None
                    and tool_allowed_by_manifest(tool, context=context, agent_type=agent_type)
                    and (
                        (scope_id is not None and scope_id in record.scopes)
                        # 全局/启动作用域的连接对所有会话可见
                        or any("_global_" in s for s in record.scopes)
                    )
                ):
                    result.append(tool.to_function_definition())
                continue
            if tool.category == "agent":
                target_agent = name.removeprefix("agent_") if name.startswith("agent_") else ""
                if (
                    target_agent
                    and target_agent != agent_type
                    and tool_allowed_by_manifest(tool, context=context, agent_type=agent_type)
                ):
                    result.append(tool.to_function_definition())
                continue
            if name in allowed and tool_allowed_by_manifest(tool, context=context, agent_type=agent_type):
                result.append(tool.to_function_definition())
        # ── Phase 3: Tenant tool whitelist filter ──
        result = self._apply_tenant_tool_filter(result, context)
        return result

    def _apply_tenant_tool_filter(
        self,
        tools: List[Dict[str, Any]],
        context: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Filter tool definitions by tenant's allowed_tools whitelist.

        When strict_tools is True, unknown tools are silently dropped.
        When allowed_tools is None (not configured), all tools pass through.
        """
        if not context:
            return tools
        tenant_id = context.get("tenant_id", "default")
        try:
            from core.tenant_runtime import get_tenant_runtime
            cfg = get_tenant_runtime().get(str(tenant_id))
        except Exception:
            return tools
        allowed = cfg.allowed_tools
        if allowed is None:
            return tools  # no tenant-level restriction
        allowed_set = set(allowed)
        filtered = [t for t in tools if t.get("function", {}).get("name") in allowed_set]
        if cfg.strict_tools:
            logger.debug(
                "tenant_tool_filter: tenant=%s allowed=%d visible=%d (strict)",
                tenant_id, len(allowed_set), len(filtered),
            )
        return filtered

    def is_tool_allowed(
        self,
        name: str,
        *,
        context: Optional[Dict[str, Any]] = None,
        agent_type: Optional[str] = None,
    ) -> bool:
        tool = self._tools.get(name)
        if tool is None:
            return False
        if not tool_allowed_by_manifest(tool, context=context, agent_type=agent_type):
            return False
        # ── Phase 3: Tenant tool whitelist (call-time enforcement) ──
        if context:
            tenant_id = context.get("tenant_id", "default")
            try:
                from core.tenant_runtime import get_tenant_runtime
                cfg = get_tenant_runtime().get(str(tenant_id))
            except Exception:
                return True  # no tenant runtime → allow
            allowed = cfg.allowed_tools
            if allowed is not None and name not in allowed:
                logger.info(
                    "tenant_tool_denied: tenant=%s tool=%s (not in whitelist)",
                    tenant_id, name,
                )
                return False
        return True

    # ── Dynamic MCP server connections ─────────────────────────────────────

    async def connect_mcp_server(
        self,
        server_name: str,
        *,
        context: Dict[str, Any],
        transport: Optional[str] = None,
        command: Optional[str] = None,
        args: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        self._ensure_mcp_runtime()
        if not self._mcp_enabled:
            raise RuntimeError("MCP dynamic server access is disabled")
        if not server_name:
            raise ValueError("server_name is required")

        scope_id = mcp_scope_id_from_context(context)
        agent_type = str(context.get("agent_type") or "")
        registry = self._mcp_registry
        entry = registry.get(server_name) if registry is not None else None
        if (command or args) and not self._mcp_allow_adhoc:
            raise PermissionError("ad-hoc MCP command is disabled")
        if entry is None:
            if not self._mcp_allow_adhoc:
                raise PermissionError(f"MCP server is not in registry: {server_name}")
            entry = MCPServerConfig(
                name=server_name,
                transport=transport or "stdio",
                command=command or "",
                args=[str(item) for item in (args or [])],
                allowed_agents=["general", "technical", "review"],
            )
        elif not entry.enabled:
            raise PermissionError(f"MCP server is disabled in registry: {server_name}")
        if agent_type and entry.allowed_agents and agent_type not in entry.allowed_agents:
            raise PermissionError(f"agent {agent_type} is not allowed to connect MCP server {server_name}")
        if entry.transport != "stdio":
            raise NotImplementedError(f"MCP transport not supported for dynamic proxy yet: {entry.transport}")
        if not entry.command:
            raise ValueError(f"MCP server {server_name} has no command")

        key = (scope_id, server_name)
        if key in self._mcp_clients:
            return {
                "connected": True,
                "server_name": server_name,
                "scope_id": scope_id,
                "tools": self._mcp_tool_names_for_scope(scope_id, server_name),
                "already_connected": True,
            }

        self._enforce_mcp_connect_limits(scope_id)
        logger.info("mcp.connect.started server=%s scope=%s", server_name, scope_id)

        client: Optional[DocFlowMCPClient] = None
        try:
            client = self._create_stdio_mcp_client(server_name, entry)
            await client.connect()
            if len(client.tools) > self._mcp_max_tools_per_server:
                await client.disconnect()
                raise RuntimeError(
                    f"MCP server {server_name} exposes too many tools: {len(client.tools)}"
                )
            now = time.time()
            self._mcp_clients[key] = client
            self._mcp_connections[key] = MCPConnectionRecord(
                scope_id=scope_id,
                server_name=server_name,
                client=client,
                registry_entry=entry,
                connected_at=now,
                last_used_at=now,
            )
            tools = self._register_mcp_proxy_tools(scope_id, server_name, entry, client.tools)
            logger.info("mcp.connect.succeeded server=%s scope=%s tools=%d", server_name, scope_id, len(tools))
            return {
                "connected": True,
                "server_name": server_name,
                "scope_id": scope_id,
                "server_info": client.server_info,
                "tools": tools,
            }
        except Exception:
            logger.exception("mcp.connect.failed server=%s scope=%s", server_name, scope_id)
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass
            raise

    def _create_stdio_mcp_client(self, server_name: str, entry: MCPServerConfig) -> DocFlowMCPClient:
        async def on_notification(method: str, params: Optional[Dict[str, Any]]) -> None:
            if method == "notifications/tools/list_changed":
                await self._refresh_mcp_tools_for_server(server_name)

        transport = StdioTransport(
            command=entry.command,
            args=entry.args,
            env=entry.env_values(),
            name=server_name,
        )
        return DocFlowMCPClient(
            transport=transport,
            protocol_version=os.getenv("MCP_PROTOCOL_VERSION", "2025-11-25"),
            request_timeout_s=float(os.getenv("MCP_TOOL_TIMEOUT_SECONDS", "30")),
            on_notification=on_notification,
        )

    def _enforce_mcp_connect_limits(self, scope_id: str) -> None:
        scope_count = sum(1 for (sid, _name) in self._mcp_clients if sid == scope_id)
        if scope_count >= self._mcp_max_servers_per_session:
            raise RuntimeError("MCP per-session server limit exceeded")
        if len(self._mcp_clients) >= self._mcp_max_global_processes:
            raise RuntimeError("MCP global process limit exceeded")

    def _register_mcp_proxy_tools(
        self,
        scope_id: str,
        server_name: str,
        entry: MCPServerConfig,
        tool_defs: List[MCPToolDef],
    ) -> List[Dict[str, Any]]:
        public_tools: List[Dict[str, Any]] = []
        for tool_def in tool_defs:
            public_name = self._unique_mcp_public_name(server_name, tool_def.name)
            record = self._mcp_tool_index.get(public_name)
            if record is None:
                record = MCPProxyRecord(
                    public_name=public_name,
                    server_name=server_name,
                    original_tool_name=tool_def.name,
                )
                self._mcp_tool_index[public_name] = record
            record.scopes.add(scope_id)
            record.tool_defs[scope_id] = tool_def
            if public_name not in self._tools:
                self.register(Tool(
                    name=public_name,
                    description=tool_def.description or f"MCP tool {tool_def.name} from {server_name}",
                    handler=lambda params, context, _name=public_name: self._handle_mcp_proxy_tool(
                        _name,
                        params,
                        context or {},
                    ),
                    schema=tool_def.input_schema or {"type": "object", "properties": {}},
                    output_schema=tool_def.output_schema,
                    category="mcp_external",
                    tags=["mcp", server_name],
                    timeout_s=float(os.getenv("MCP_TOOL_TIMEOUT_SECONDS", "30")),
                    manifest=self._manifest_for_mcp_tool(entry, tool_def, public_name),
                ))
            public_tools.append({"name": public_name, "original_name": tool_def.name})
        return public_tools

    def _unique_mcp_public_name(self, server_name: str, tool_name: str) -> str:
        base = normalize_mcp_public_name(server_name, tool_name)
        existing = self._mcp_tool_index.get(base)
        if existing is None or (
            existing.server_name == server_name and existing.original_tool_name == tool_name
        ):
            return base
        digest = hashlib.sha1(f"{server_name}:{tool_name}".encode("utf-8")).hexdigest()[:10]
        max_prefix = max(8, 64 - len(digest) - 2)
        return f"{base[:max_prefix]}__{digest}"

    def _manifest_for_mcp_tool(
        self,
        entry: MCPServerConfig,
        tool_def: MCPToolDef,
        public_name: str,
    ) -> ToolManifest:
        policy = entry.tool_policy.get(tool_def.name)
        annotations = tool_def.annotations or {}
        if policy is not None:
            read_write = policy.read_write
            risk_level = policy.risk_level
            requires_approval = policy.requires_approval
        elif entry.trusted and annotations.get("readOnlyHint") is True:
            read_write = "read"
            risk_level = "low"
            requires_approval = False
        else:
            read_write = "write"
            risk_level = "high"
            requires_approval = True
        return ToolManifest(
            tool_name=public_name,
            category="mcp_external",
            read_write=read_write,
            risk_level=risk_level,
            requires_approval=requires_approval,
            concurrency_safe=False,
            allowed_agents=list(entry.allowed_agents or ["general", "technical", "review"]),
            allowed_channels=["webchat"],
            allowed_permission_levels=["default", "admin", "readonly"] if read_write == "read" else ["default", "admin"],
            gateway_exposed=True,
        )

    async def _handle_mcp_proxy_tool(
        self,
        public_name: str,
        params: Dict[str, Any],
        context: Dict[str, Any],
    ) -> Dict[str, Any]:
        self._ensure_mcp_runtime()
        scope_id = mcp_scope_id_from_context(context)
        record = self._mcp_tool_index.get(public_name)
        if record is None:
            raise PermissionError("MCP tool is not connected in current session")
        # 允许从全局/启动作用域借用连接（工具对 Agent 可见但作用域不同时）
        if scope_id not in record.scopes:
            if not any("_global_" in s for s in record.scopes):
                raise PermissionError("MCP tool is not connected in current session")
        key = (scope_id, record.server_name)
        client = self._mcp_clients.get(key)
        if client is None:
            # 回退：从全局作用域借用 client
            for (k_scope, k_name), k_client in self._mcp_clients.items():
                if k_name == record.server_name and "_global_" in k_scope:
                    key = (k_scope, k_name)
                    client = k_client
                    break
            if client is None:
                raise RuntimeError("MCP server is not connected in current session")
        connection = self._mcp_connections.get(key)
        if connection is not None:
            connection.last_used_at = time.time()
        logger.info("mcp.tool.call.started server=%s tool=%s scope=%s", record.server_name, record.original_tool_name, scope_id)
        result = await client.call_tool(record.original_tool_name, params or {})
        formatted = self._format_mcp_call_result(result)
        self._enforce_mcp_result_size(public_name, formatted)
        logger.info("mcp.tool.call.succeeded server=%s tool=%s scope=%s", record.server_name, record.original_tool_name, scope_id)
        return formatted

    @staticmethod
    def _format_mcp_call_result(result: MCPToolCallResult) -> Dict[str, Any]:
        return {
            "content": result.content,
            "structuredContent": result.structured_content,
            "isError": result.is_error,
            "raw": result.raw,
        }

    def _enforce_mcp_result_size(self, public_name: str, data: Any) -> None:
        encoded = json.dumps(data, ensure_ascii=False, default=str)
        if len(encoded.encode("utf-8")) > self._mcp_max_result_bytes:
            logger.warning("mcp.tool.call.failed tool=%s reason=result_too_large bytes=%d", public_name, len(encoded.encode("utf-8")))
            raise RuntimeError("MCP tool result exceeded maximum size")

    async def _refresh_mcp_tools_for_server(self, server_name: str) -> None:
        self._ensure_mcp_runtime()
        for (scope_id, name), client in list(self._mcp_clients.items()):
            if name != server_name:
                continue
            tools = await client.list_tools()
            entry = self._mcp_connections[(scope_id, name)].registry_entry
            self._remove_mcp_scope_tools(scope_id, server_name)
            self._register_mcp_proxy_tools(scope_id, server_name, entry, tools)

    async def list_mcp_servers(self, *, context: Dict[str, Any]) -> Dict[str, Any]:
        self._ensure_mcp_runtime()
        scope_id = mcp_scope_id_from_context(context)
        connected = [
            {
                "server_name": record.server_name,
                "scope_id": record.scope_id,
                "connected_at": record.connected_at,
                "last_used_at": record.last_used_at,
                "tools": self._mcp_tool_names_for_scope(scope_id, record.server_name),
            }
            for (sid, _name), record in self._mcp_connections.items()
            if sid == scope_id
        ]
        return {
            "enabled": self._mcp_enabled,
            "registry": self._mcp_registry.public_list() if self._mcp_registry else [],
            "connected": connected,
            "startup": dict(self._mcp_startup_status),
        }

    def record_mcp_startup_status(
        self,
        server_name: str,
        *,
        status: str,
        error: str = "",
        tool_count: int = 0,
    ) -> None:
        """Record non-secret startup state for runtime capability reporting."""
        self._ensure_mcp_runtime()
        self._mcp_startup_status[server_name] = {
            "status": status,
            "error": error[:500],
            "tool_count": int(tool_count),
        }

    def get_mcp_runtime_status(self) -> Dict[str, Any]:
        self._ensure_mcp_runtime()
        registry = self._mcp_registry.public_list() if self._mcp_registry else []
        registry_path = (
            str(self._mcp_registry.path)
            if self._mcp_registry is not None and hasattr(self._mcp_registry, "path")
            else ""
        )
        connected_names = sorted({name for (_scope, name) in self._mcp_clients})
        configured = [item for item in registry if item.get("enabled", True)]
        auto_connect = [item for item in configured if item.get("auto_connect", False)]
        failed = [
            name for name, state in self._mcp_startup_status.items()
            if state.get("status") == "degraded"
        ]
        attempted = [
            name for name, state in self._mcp_startup_status.items()
            if state.get("status") in {"connected", "degraded"}
        ]
        if not self._mcp_enabled:
            effective_status = "disabled"
        elif failed:
            effective_status = "degraded"
        elif auto_connect and len(attempted) < len(auto_connect):
            effective_status = "initializing"
        else:
            effective_status = "enabled"
        return {
            "enabled": self._mcp_enabled,
            "allow_adhoc": self._mcp_allow_adhoc,
            "configured_count": len(configured),
            "auto_connect_count": len(auto_connect),
            "connected": connected_names,
            "startup": dict(self._mcp_startup_status),
            "registry_path": registry_path,
            "status": effective_status,
            "disabled_reason": "MCP_ENABLED is false" if not self._mcp_enabled else "",
        }

    def get_mcp_servers_for_context(self, context: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        self._ensure_mcp_runtime()
        if not context:
            return []
        try:
            scope_id = mcp_scope_id_from_context(context)
        except ValueError:
            return []
        return [
            {
                "server_name": record.server_name,
                "tools": self._mcp_tool_names_for_scope(scope_id, record.server_name),
            }
            for (sid, _name), record in self._mcp_connections.items()
            if sid == scope_id
        ]

    def _mcp_tool_names_for_scope(self, scope_id: str, server_name: str) -> List[Dict[str, str]]:
        result = []
        for record in self._mcp_tool_index.values():
            if record.server_name == server_name and scope_id in record.scopes:
                result.append({"name": record.public_name, "original_name": record.original_tool_name})
        return sorted(result, key=lambda item: item["name"])

    async def disconnect_mcp_server(self, server_name: str, *, context: Dict[str, Any]) -> Dict[str, Any]:
        self._ensure_mcp_runtime()
        if not server_name:
            raise ValueError("server_name is required")
        scope_id = mcp_scope_id_from_context(context)
        key = (scope_id, server_name)
        client = self._mcp_clients.pop(key, None)
        if client is not None:
            await client.disconnect()
        removed = self._remove_mcp_scope_tools(scope_id, server_name)
        self._mcp_connections.pop(key, None)
        logger.info("mcp.disconnect.completed server=%s scope=%s removed=%d", server_name, scope_id, removed)
        return {"disconnected": client is not None, "server_name": server_name, "removed_tools": removed}

    def _remove_mcp_scope_tools(self, scope_id: str, server_name: str) -> int:
        removed = 0
        for public_name, record in list(self._mcp_tool_index.items()):
            if record.server_name != server_name:
                continue
            if scope_id in record.scopes:
                record.scopes.remove(scope_id)
                record.tool_defs.pop(scope_id, None)
                removed += 1
            if not record.scopes:
                self.unregister(public_name)
                self._mcp_tool_index.pop(public_name, None)
        return removed

    async def disconnect_all_mcp_servers(self) -> int:
        self._ensure_mcp_runtime()
        count = 0
        for key, client in list(self._mcp_clients.items()):
            try:
                await client.disconnect()
            finally:
                count += 1
                self._mcp_clients.pop(key, None)
                self._mcp_connections.pop(key, None)
        for public_name in list(self._mcp_tool_index):
            self.unregister(public_name)
        self._mcp_tool_index.clear()
        logger.info("mcp.cleanup.completed disconnected=%d", count)
        return count

    async def cleanup_idle_mcp_connections(self, now: Optional[float] = None) -> int:
        self._ensure_mcp_runtime()
        current = now or time.time()
        stale = [
            (scope_id, server_name)
            for (scope_id, server_name), record in self._mcp_connections.items()
            if current - record.last_used_at > self._mcp_idle_ttl_seconds
        ]
        for scope_id, server_name in stale:
            client = self._mcp_clients.pop((scope_id, server_name), None)
            if client is not None:
                await client.disconnect()
            self._remove_mcp_scope_tools(scope_id, server_name)
            self._mcp_connections.pop((scope_id, server_name), None)
        if stale:
            logger.info("mcp.cleanup.completed idle_disconnected=%d", len(stale))
        return len(stale)

    # ── 核心调用 ──────────────────────────────────────────────────────────────

    async def call(
        self,
        name: str,
        params: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
        *,
        use_cache: bool = True,
        rerank_top_k: int = 0,          # >0 时对结果重排，取 Top-K
        request: Any = None,            # Request 对象引用，用于 ToolContext
    ) -> ToolResult:
        """
        调用工具，完整执行链：
          缓存检查 → 熔断检查 → 参数校验 → 执行（含超时）→ 缓存写入 → 可选重排
        """
        self._ensure_tool_indexes()
        tool = self._tools.get(name)
        if not tool:
            result = ToolResult(
                success=False,
                data=None,
                tool_name=name,
                error=f"工具不存在: {name}",
                output=UnifiedToolOutput.of_error(
                    ErrorInfo(ErrorCode.RESOURCE_NOT_FOUND, f"工具不存在: {name}"),
                    tool_name=name,
                ),
                structured_error=StructuredToolError.pre_exec(
                    error_type="tool_not_found",
                    error_code="TOOL_NOT_FOUND",
                    suggested_action=SuggestedAction.ABORT,
                    detail=f"tool={name}",
                ),
            )
            _record_structured_tool_error(result.structured_error, name)
            return result
        started_at = time.time()

        # 构建 ToolContext（合并外部 context 和 Request 引用）
        merged_context: Dict[str, Any] = dict(context or {})
        if request is not None:
            if getattr(request, "permission_level", None) is not None:
                merged_context.setdefault("permission_level", getattr(request, "permission_level"))
            if getattr(request, "web_search_enabled", None) is not None:
                merged_context.setdefault("web_search_enabled", getattr(request, "web_search_enabled"))
            if getattr(request, "doc_id", None) is not None:
                merged_context.setdefault("doc_id", getattr(request, "doc_id"))
            if getattr(request, "tenant_id", None) is not None:
                merged_context.setdefault("tenant_id", getattr(request, "tenant_id"))
            for attr in (
                "user_id", "conv_id", "request_id", "run_id", "execution_id", "trace_id",
                "channel", "account_id", "sender_id", "session_key", "agent_id", "repo_root",
            ):
                if getattr(request, attr, None) is not None:
                    merged_context.setdefault(attr, getattr(request, attr))
            scratchpad = getattr(request, "scratchpad", None)
            if not merged_context.get("repo_root") and isinstance(scratchpad, dict):
                if scratchpad.get("repo_root"):
                    merged_context["repo_root"] = scratchpad["repo_root"]
            merged_context["_tool_context"] = ToolContext(
                request_id=merged_context.get("request_id", ""),
                run_id=merged_context.get("run_id", ""),
                execution_id=merged_context.get("execution_id", ""),
                trace_id=merged_context.get("trace_id", ""),
                user_id=merged_context.get("user_id", ""),
                tenant_id=str(merged_context.get("tenant_id", "default") or "default"),
                conv_id=merged_context.get("conv_id", ""),
                doc_id=merged_context.get("doc_id"),
                channel=str(merged_context.get("channel", "") or ""),
                account_id=str(merged_context.get("account_id", "") or ""),
                sender_id=str(merged_context.get("sender_id", "") or ""),
                session_key=str(merged_context.get("session_key", "") or ""),
                agent_id=str(merged_context.get("agent_id", "") or ""),
                repo_root=str(merged_context.get("repo_root", "") or ""),
                permission_level=str(merged_context.get("permission_level", "default") or "default"),
                web_search_enabled=bool(merged_context.get("web_search_enabled", False)),
                request=request,
            )

        # ── R-STC01: 统一执行前 Pipeline（替代分散的 is_tool_allowed + _requires_runtime_approval）──
        if hasattr(self, '_pipeline') and self._pipeline is not None:
            decision = await self._pipeline.evaluate(name, params, merged_context)
            if not decision.allowed:
                blocked_data = {
                    "blocked": True,
                    "reason": decision.reason,
                    "approval_required": decision.requires_approval,
                    "approval_id": decision.approval_id,
                    "approval_status": decision.approval_status,
                    "risk_snapshot": decision.risk_snapshot,
                }
                err_code = ErrorCode.APPROVAL_REQUIRED if decision.requires_approval else ErrorCode.PERMISSION_DENIED
                result = ToolResult(
                    success=False, data=blocked_data, tool_name=name,
                    error=decision.reason,
                    output=UnifiedToolOutput.of_error(ErrorInfo(err_code, decision.reason), tool_name=name),
                    structured_error=decision.structured_error,  # R-TRE02
                )
                self._record_action_audit(tool, params, merged_context, result, started_at)
                return result
            # Pipeline 可能改写了参数
            if decision.rewritten_params:
                params = decision.rewritten_params
        else:
            # 降级：Pipeline 未初始化时使用旧检查路径（测试兼容 / 渐进迁移）
            if not self.is_tool_allowed(name, context=merged_context, agent_type=merged_context.get("agent_type")):
                result = ToolResult(
                    success=False,
                    data=None,
                    tool_name=name,
                    error="tool not allowed by channel/session policy",
                    output=UnifiedToolOutput.of_error(
                        ErrorInfo(ErrorCode.PERMISSION_DENIED, "tool not allowed by channel/session policy"),
                        tool_name=name,
                    ),
                    structured_error=StructuredToolError.pre_exec(
                        error_type="permission_denied",
                        error_code="TOOL_PERMISSION_DENIED",
                        suggested_action=SuggestedAction.ABORT,
                        detail="tool not allowed by channel/session policy",
                    ),
                )
                self._record_action_audit(tool, params, merged_context, result, started_at)
                return result
            manifest = manifest_for_tool(tool)
            if self._requires_runtime_approval(tool, manifest, merged_context):
                result = await self._request_tool_approval(tool, params, merged_context, manifest)
                self._record_action_audit(tool, params, merged_context, result, started_at)
                return result

        # web_search 开关检查（简单布尔开关，保留在 call() 中）
        if name == "web_search" and not self._is_web_search_allowed(merged_context, request):
            result = ToolResult(
                success=False,
                data=None,
                tool_name=name,
                error="web_search disabled for this request",
                output=UnifiedToolOutput.of_error(
                    ErrorInfo(ErrorCode.PERMISSION_DENIED, "web_search disabled for this request"),
                    tool_name=name,
                ),
                structured_error=StructuredToolError.pre_exec(
                    error_type="permission_denied",
                    error_code="WEB_SEARCH_DISABLED",
                    suggested_action=SuggestedAction.ABORT,
                    detail="web_search disabled for this request",
                ),
            )
            self._record_action_audit(tool, params, merged_context, result, started_at)
            return result

        cache_params = self._cache_params(name, params, merged_context)
        if tool.cache_vary is not None:
            cache_params.update(tool.cache_vary())

        # 缓存命中
        if use_cache and tool.cache_ttl > 0:
            cached = self._get_cache(name, cache_params)
            if cached is not None:
                tool.stats.total += 1
                tool.stats.success += 1
                data = cached
                reranked = False
                if rerank_top_k > 0 and tool.supports_rerank and isinstance(data, list):
                    query = params.get("query", "")
                    data = await self._rerank(query, data, rerank_top_k)
                    reranked = True
                result = ToolResult(success=True, data=data, tool_name=name, cached=True, reranked=reranked, output=_wrap_handler_output(data, tool_name=name, latency_ms=0, cached=True, reranked=reranked))
                self._record_action_audit(tool, params, merged_context, result, started_at)
                return result

        # 熔断检查
        if not tool.breaker.allow():
            error_msg = f"工具熔断中: {name}，请稍后重试"
            result = ToolResult(
                success=False,
                data=None,
                tool_name=name,
                error=error_msg,
                output=UnifiedToolOutput.of_error(ErrorInfo(ErrorCode.CIRCUIT_OPEN, error_msg, retryable=True), tool_name=name),
                structured_error=StructuredToolError.exec_error(
                    error_type="circuit_open",
                    error_code="TOOL_CIRCUIT_OPEN",
                    retryable=True,
                    suggested_action=SuggestedAction.RETRY_WITH_BACKOFF,
                    detail=error_msg,
                ),
            )
            self._record_action_audit(tool, params, merged_context, result, started_at)
            return result

        t0 = time.monotonic()
        tool.stats.total += 1
        try:
            # ── 参数校验（R-TRS03: 可选软校验模式） ────────────────────
            _clarify_enabled = os.getenv("TOOL_PARAM_CLARIFY_ENABLED", "1").lower() in ("1", "true", "yes", "on")
            if _clarify_enabled:
                _vr = self._validate_params_soft(tool, params)
                if not _vr.valid:
                    from mcp.param_clarifier import generate_param_question
                    question = generate_param_question(tool.name, _vr.missing, tool.schema)
                    missing_data = {"missing_params": _vr.missing, "type_errors": _vr.type_errors, "clarification_question": question}
                    result = ToolResult(
                        success=False,
                        data=missing_data,
                        tool_name=name,
                        error="missing_params",
                        output=UnifiedToolOutput.of_error(
                            ErrorInfo(ErrorCode.MISSING_REQUIRED_PARAM, question, details={"missing": _vr.missing}),
                            tool_name=name,
                        ),
                        structured_error=StructuredToolError.pre_exec(
                            error_type="missing_params",
                            error_code="TOOL_MISSING_PARAMS",
                            suggested_action=SuggestedAction.ASK_USER,
                            detail=question,
                            context={"missing": _vr.missing, "type_errors": _vr.type_errors},
                        ),
                    )
                    self._record_action_audit(tool, params, merged_context, result, started_at)
                    return result
            else:
                self._validate_params(tool, params)

            # ── R-TRS02: 带退避重试的工具执行 ──────────────────────────
            last_error = None
            data = None
            for attempt in range(tool.max_retries + 1):
                try:
                    data = await asyncio.wait_for(
                        tool.handler(params, merged_context),
                        timeout=tool.timeout_s,
                    )
                    break  # 成功
                except Exception as exc:
                    last_error = exc
                    if attempt < tool.max_retries and MCPToolManager._is_retryable_error(exc):
                        delay = MCPToolManager._retry_delay(attempt)
                        logger.warning(
                            "工具重试: %s attempt=%d/%d delay=%.1fs",
                            name, attempt + 1, tool.max_retries + 1, delay,
                        )
                        await asyncio.sleep(delay)
                        continue
                    raise  # 重试耗尽或不可重试

            latency = (time.monotonic() - t0) * 1000

            tool.stats.success += 1
            tool.stats.consecutive_fails = 0
            tool.stats.total_latency_ms += latency
            tool.breaker.record_success()

            # 写缓存
            if tool.cache_ttl > 0:
                self._set_cache(name, cache_params, data, tool.cache_ttl)

            # 重排（针对返回列表的检索工具）
            reranked = False
            if rerank_top_k > 0 and tool.supports_rerank and isinstance(data, list):
                query = params.get("query", "")
                data, reranked = await self._rerank(query, data, rerank_top_k), True

            wrapped = _wrap_handler_output(data, tool_name=name, latency_ms=latency, cached=False, reranked=reranked)
            result = ToolResult.from_output(wrapped)
            result.cached = False
            self._record_action_audit(tool, params, merged_context, result, started_at)
            return result

        except asyncio.TimeoutError:
            tool.stats.failed += 1
            tool.stats.consecutive_fails += 1
            tool.breaker.record_failure()
            logger.error(f"工具超时: {name} ({tool.timeout_s}s)")
            latency = (time.monotonic() - t0) * 1000
            result = ToolResult.from_output(UnifiedToolOutput.of_error(ErrorInfo(ErrorCode.TIMEOUT, "执行超时", retryable=True), tool_name=name, latency_ms=latency))
            result.structured_error = StructuredToolError.exec_error(
                error_type="timeout",
                error_code="TOOL_TIMEOUT",
                retryable=True,
                suggested_action=SuggestedAction.RETRY,
                retry_attempted=tool.max_retries,
                retry_exhausted=True,
                detail=f"timeout_s={tool.timeout_s}",
            )
            self._record_action_audit(tool, params, merged_context, result, started_at)
            return result

        except Exception as ex:
            tool.stats.failed += 1
            tool.stats.consecutive_fails += 1
            tool.breaker.record_failure()
            logger.error(f"工具异常: {name} — {ex}")
            latency = (time.monotonic() - t0) * 1000
            result = ToolResult.from_output(UnifiedToolOutput.of_error(ErrorInfo(ErrorCode.INTERNAL_ERROR, str(ex)), tool_name=name, latency_ms=latency))
            retryable = MCPToolManager._is_retryable_error(ex)
            result.structured_error = StructuredToolError.exec_error(
                error_type="execution_error",
                error_code="TOOL_EXECUTION_ERROR",
                retryable=retryable,
                suggested_action=SuggestedAction.RETRY if retryable else SuggestedAction.ASK_USER,
                retry_attempted=tool.max_retries if retryable else 0,
                retry_exhausted=retryable,
                detail=str(ex),
            )
            self._record_action_audit(tool, params, merged_context, result, started_at)
            return result

    # ── R-TRS02: 重试辅助方法 ──────────────────────────────────────────────

    @staticmethod
    def _is_retryable_error(exc: Exception) -> bool:
        """按异常消息模式判断是否可重试（避免硬编码 httpx/aiohttp 具体类型）。"""
        if isinstance(exc, asyncio.TimeoutError):
            return True
        msg = str(exc).lower()
        if isinstance(exc, RuntimeError) and ("timeout" in msg or "connection" in msg):
            return True
        # ConnectionError / ConnectionRefusedError 等内置网络异常
        if isinstance(exc, (ConnectionError, ConnectionRefusedError, TimeoutError)):
            return True
        return False

    @staticmethod
    def _retry_delay(attempt: int, base: float = 1.0, max_delay: float = 8.0) -> float:
        """指数退避 + 随机抖动。"""
        import random
        delay = min(base * (2 ** attempt), max_delay)
        return delay * (0.75 + 0.5 * random.random())  # ±25% jitter

    @staticmethod
    def _is_web_search_allowed(context: Dict[str, Any], request: Any = None) -> bool:
        """Defensive request-level guard for web_search execution.

        Tool definitions are filtered before the LLM sees them, but this guard
        prevents direct model/tool calls from bypassing the request switch.
        """
        if request is not None:
            return bool(getattr(request, "web_search_enabled", False))
        if "web_search_enabled" in context:
            return bool(context.get("web_search_enabled"))
        tool_context = context.get("_tool_context")
        if tool_context is not None:
            return bool(getattr(tool_context, "web_search_enabled", False))
        return True

    def _requires_runtime_approval(
        self,
        tool: Tool,
        manifest: ToolManifest,
        context: Dict[str, Any],
    ) -> bool:
        if context.get("approval_granted"):
            return False
        if tool.category not in {"mcp_management", "mcp_external"}:
            return False
        return bool(manifest.requires_approval)

    async def _request_tool_approval(
        self,
        tool: Tool,
        params: Dict[str, Any],
        context: Dict[str, Any],
        manifest: ToolManifest,
    ) -> ToolResult:
        self._ensure_mcp_runtime()
        if self._approval_lifecycle is None:
            return ToolResult(
                success=False,
                data={
                    "approval_required": True,
                    "tool_name": tool.name,
                    "risk_level": manifest.risk_level,
                    "message": "Tool requires approval but approval lifecycle is not configured",
                },
                tool_name=tool.name,
                error="approval_required",
            )
        replay_context = self._serializable_approval_context(context)
        record = await self._approval_lifecycle.request_approval(
            tool_name=tool.name,
            risk_level=manifest.risk_level,
            params=params,
            trace_id=str(context.get("trace_id") or context.get("request_id") or ""),
            channel=str(context.get("channel") or ""),
            account_id=str(context.get("account_id") or ""),
            sender_id=str(context.get("sender_id") or context.get("user_id") or ""),
            agent_id=str(context.get("agent_id") or context.get("agent_type") or ""),
            conv_id=str(context.get("conv_id") or ""),
            approval_message=f"需要用户批准后才能执行 {tool.name}",
            context=replay_context,
        )
        logger.info("mcp.approval.requested tool=%s approval_id=%s", tool.name, record.approval_id)
        return ToolResult(
            success=False,
            data={
                "approval_required": True,
                "approval_id": record.approval_id,
                "tool_name": tool.name,
                "risk_level": manifest.risk_level,
                "message": f"需要用户批准后才能执行 {tool.name}",
            },
            tool_name=tool.name,
            error="approval_required",
        )

    @staticmethod
    def _serializable_approval_context(context: Dict[str, Any]) -> Dict[str, Any]:
        result = {
            key: value
            for key, value in context.items()
            if key != "_tool_context" and isinstance(value, (str, int, float, bool, type(None)))
        }
        tool_context = context.get("_tool_context")
        if tool_context is not None:
            for attr in (
                "request_id", "run_id", "execution_id", "trace_id",
                "user_id", "tenant_id", "conv_id", "doc_id", "channel",
                "account_id", "sender_id", "session_key", "agent_id",
                "repo_root", "permission_level", "web_search_enabled",
            ):
                result.setdefault(attr, getattr(tool_context, attr, None))
        return result

    async def _fallback_result(
        self,
        tool: Tool,
        params: Dict[str, Any],
        context: Optional[Dict[str, Any]],
        error: str,
    ) -> ToolResult:
        """工具不可用时返回降级结果，而不是把空错误直接暴露给调用方。

        R-TRE04: 支持 fallback handler 返回 ToolResult（携带 structured_error）；
        注入 _tool_manager 引用到 context 以支持跨工具链式降级。
        """
        if tool.fallback is None:
            return ToolResult(
                success=False,
                data=None,
                tool_name=tool.name,
                error=error,
                structured_error=StructuredToolError.post_exec(
                    error_type="fallback_unavailable",
                    error_code="TOOL_FALLBACK_UNAVAILABLE",
                    suggested_action=SuggestedAction.ASK_USER,
                    detail=error,
                ),
            )
        try:
            # R-TRE04: 注入 _tool_manager 引用到 context，支持 fallback 内部链式调用其他工具
            if context is not None:
                context["_tool_manager"] = self
            data = tool.fallback(params, context, error)
            if asyncio.iscoroutine(data):
                data = await data
            # R-TRE04: 若 fallback 返回 ToolResult，直接透传（保留 structured_error）
            if isinstance(data, ToolResult):
                return data
            return ToolResult(
                success=True,
                data=data,
                tool_name=tool.name,
                error=error,
            )
        except Exception as ex:
            logger.error(f"工具降级失败: {tool.name} — {ex}")
            return ToolResult(
                success=False,
                data=None,
                tool_name=tool.name,
                error=f"{error}; fallback失败: {ex}",
                structured_error=StructuredToolError.post_exec(
                    error_type="fallback_failed",
                    error_code="TOOL_DEGRADED_FAILED",
                    suggested_action=SuggestedAction.ASK_USER,
                    detail=f"{error}; fallback failed: {ex}",
                ),
            )

    # ── 查询改写（解决召回不全）────────────────────────────────────────────────

    async def rewrite_query(self, query: str, n: int = 3) -> List[str]:
        """
        用 LLM 将原始查询改写为 n 个不同角度的子查询。

        目的：单一查询往往只能召回某一角度的文档，
        多角度子查询并行检索后合并，显著提升召回率。

        示例：
          原始: "文档风险点"
          改写: ["这份文档有哪些风险点", "文档缺少哪些约束", "文档中哪些事项需要人工复核"]
        """
        prompt = f"""将以下用户查询改写为 {n} 个不同角度的搜索子查询，用于检索知识库。
要求：每个子查询角度不同，覆盖原始问题的不同方面。
原始查询: "{query}"
返回 JSON 数组，例如: ["子查询1", "子查询2", "子查询3"]"""
        prompt = self._clean_text(prompt)
        try:
            resp = await self._client.messages.create(
                model=self._model, max_tokens=256, temperature=0.3,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = resp.content[0].text
            s, e = raw.find("["), raw.rfind("]") + 1
            queries = json.loads(raw[s:e])
            # 原始查询也保留，去重
            return list(dict.fromkeys([query] + queries))
        except Exception as ex:
            logger.warning(f"查询改写失败，使用原始查询: {ex}")
            return [query]

    async def search_with_rewrite(
        self,
        tool_name: str,
        query: str,
        top_k: int = 5,
        context: Optional[Dict[str, Any]] = None,
    ) -> ToolResult:
        """
        完整的检索优化链路：查询改写 → 并行召回 → 去重 → 重排 → Top-K

        这是解决"检索不全、召回不好"的完整方案。
        """
        # ── 新增：指代消解（R-MT04）──
        original_query = query
        if os.getenv("REFERENCE_RESOLVE_ENABLED", "1") not in ("0", "false", "no"):
            try:
                from core.reference_resolver import resolve_references
                mem_mgr = self._memory_manager
                if mem_mgr is not None and hasattr(mem_mgr, '_entity_cache'):
                    conv_id = self._current_conv_id or ""
                    cache = mem_mgr._entity_cache.get(conv_id, {})
                    stack = mem_mgr._reference_stack.get(conv_id, [])
                    query, resolved = resolve_references(query, cache, stack)
                    if resolved:
                        logger.info(
                            "reference_resolved original=%s resolved=%s items=%d",
                            original_query[:80], query[:80], len(resolved),
                        )
            except Exception:
                pass  # 降级：保留原始查询

        # 1. 查询改写：生成多角度子查询
        sub_queries = await self.rewrite_query(query, n=3)
        logger.info(f"查询改写: {query!r} → {sub_queries}")

        # 2. 并行召回：所有子查询同时检索
        recall_k = max(top_k, 5)
        tasks = [
            self.call(tool_name, {"query": q, "top_k": recall_k}, context, use_cache=True)
            for q in sub_queries
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # 3. 合并去重（按内容哈希去重）
        seen, merged = set(), []
        for r in results:
            if isinstance(r, ToolResult) and r.success and isinstance(r.data, list):
                for item in r.data:
                    key = hashlib.md5(str(item).encode()).hexdigest()
                    if key not in seen:
                        seen.add(key)
                        merged.append(item)

        if not merged:
            return ToolResult(success=False, data=[], tool_name=tool_name, error="所有子查询均无结果")

        # 4. 重排：用 LLM 对合并结果按相关性打分，取 Top-K
        reranked = await self._rerank(query, merged, top_k)
        return ToolResult(success=True, data=reranked, tool_name=tool_name, reranked=True)

    # ── 结果重排（解决召回不好）──────────────────────────────────────────────

    async def _rerank(self, query: str, items: List[Any], top_k: int) -> List[Any]:
        """
        用 LLM 对召回结果重新打分排序。

        解决问题：向量检索的相似度分数不等于"对用户有用"，
        LLM 能理解语义相关性，重排后 Top-K 质量显著提升。
        """
        if len(items) <= top_k:
            return items

        # 将结果序列化为文本供 LLM 评分
        items_text = "\n".join(f"{i}. {json.dumps(item, ensure_ascii=False)[:200]}"
                               for i, item in enumerate(items))
        prompt = f"""根据用户查询，对以下检索结果按相关性打分（0-10），返回 JSON 数组。
用户查询: "{query}"
检索结果:
{items_text}

返回格式（按相关性降序排列的索引列表）: [最相关的索引, ..., 最不相关的索引]
只返回 JSON 数组，不要其他文字。"""
        prompt = self._clean_text(prompt)

        try:
            resp = await self._client.messages.create(
                model=self._model, max_tokens=256, temperature=0.0,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = resp.content[0].text
            s, e = raw.find("["), raw.rfind("]") + 1
            order: List[int] = json.loads(raw[s:e])
            reranked = [items[i] for i in order if 0 <= i < len(items)]
            return reranked[:top_k]
        except Exception as ex:
            logger.warning(f"重排失败，返回原始顺序: {ex}")
            return items[:top_k]

    # ── 缓存 ──────────────────────────────────────────────────────────────────

    def _cache_key(self, name: str, params: Dict) -> str:
        return f"{name}:{hashlib.md5(json.dumps(params, sort_keys=True).encode()).hexdigest()}"

    @staticmethod
    def _cache_params(name: str, params: Dict, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        scoped_tools = {
            "doc_search", "doc_table_query", "doc_summarize", "doc_keywords",
            "doc_proofread", "agent_memory_search",
        }
        if name not in scoped_tools:
            return params
        scoped = dict(params or {})
        context = context or {}
        tool_context = context.get("_tool_context")
        for key in ("user_id", "tenant_id", "conv_id", "doc_id", "project_id"):
            value = context.get(key)
            if value is None and tool_context is not None:
                value = getattr(tool_context, key, None)
            if value is not None and str(value) != "":
                scoped[f"_scope_{key}"] = str(value)
        for key in ("session_doc_ids", "session_media_ids"):
            value = context.get(key)
            if value is None and tool_context is not None:
                value = getattr(tool_context, key, None)
            if value:
                if isinstance(value, str):
                    normalized = sorted(part.strip() for part in value.split(",") if part.strip())
                else:
                    normalized = sorted(str(part).strip() for part in value if str(part).strip())
                scoped[f"_scope_{key}"] = normalized
        if name == "agent_memory_search":
            scoped["_scope_memory_policy_version"] = os.getenv("MEMORY_SCOPE_POLICY_VERSION", "msp_v1")
        return scoped

    def _get_cache(self, name: str, params: Dict) -> Optional[Any]:
        key = self._cache_key(name, params)
        if key in self._cache:
            data, expire_at = self._cache[key]
            if time.monotonic() < expire_at:
                return data
            del self._cache[key]
        return None

    def _set_cache(self, name: str, params: Dict, data: Any, ttl: float) -> None:
        if len(self._cache) >= 5000:
            # 清掉最旧的 1/4
            for k in list(self._cache)[:1250]:
                del self._cache[k]
        self._cache[self._cache_key(name, params)] = (data, time.monotonic() + ttl)

    def invalidate_cache(self, name: Optional[str] = None) -> int:
        """Clear all cached results, or cached results for one tool name."""
        if name is None:
            count = len(self._cache)
            self._cache.clear()
            return count

        prefix = f"{name}:"
        keys = [key for key in self._cache if key.startswith(prefix)]
        for key in keys:
            del self._cache[key]
        return len(keys)

    # ── 参数校验 ──────────────────────────────────────────────────────────────

    _TYPE_MAP = {"string": str, "number": (int, float), "integer": int, "boolean": bool, "array": list, "object": dict}

    def _validate_params(self, tool: Tool, params: Dict[str, Any]) -> None:
        """根据工具的 JSON Schema 校验参数，不合法时抛出 ValueError。"""
        schema = tool.schema
        required = schema.get("required", [])
        properties = schema.get("properties", {})
        allow_extra = bool(schema.get("additionalProperties", False))

        if not allow_extra and "properties" in schema:
            extra = sorted(set(params) - set(properties))
            if extra:
                raise ValueError(
                    f"工具 {tool.name} 包含未声明参数: {', '.join(extra)}"
                )

        for field in required:
            if field not in params:
                raise ValueError(f"工具 {tool.name} 缺少必需参数: {field}")

        for key, value in params.items():
            if key in properties:
                expected_type = properties[key].get("type")
                if expected_type and expected_type in self._TYPE_MAP:
                    if not isinstance(value, self._TYPE_MAP[expected_type]):
                        raise ValueError(
                            f"工具 {tool.name} 参数 {key} 类型错误: 期望 {expected_type}，实际 {type(value).__name__}"
                        )

    def _validate_params_soft(self, tool: Tool, params: Dict[str, Any]) -> ParamValidationResult:
        """Soft validation that returns structured result instead of raising (R-TRS03)."""
        schema = tool.schema
        required = schema.get("required", [])
        properties = schema.get("properties", {})
        allow_extra = bool(schema.get("additionalProperties", False))

        missing = [f for f in required if f not in params]
        type_errors: List[str] = []
        extra_params: List[str] = []

        if not allow_extra and "properties" in schema:
            extra_params = sorted(set(params) - set(properties))

        for key, value in params.items():
            if key in properties:
                expected_type = properties[key].get("type")
                if expected_type and expected_type in self._TYPE_MAP:
                    if not isinstance(value, self._TYPE_MAP[expected_type]):
                        type_errors.append(
                            f"{key}: 期望 {expected_type}，实际 {type(value).__name__}"
                        )

        return ParamValidationResult(
            valid=(not missing and not type_errors and not extra_params),
            missing=missing,
            type_errors=type_errors,
            extra_params=extra_params,
        )

    @staticmethod
    def _clean_text(value: Any) -> str:
        """移除 Unicode 代理字符，避免 LLM 请求编码失败。"""
        if value is None:
            return ""
        if not isinstance(value, str):
            value = str(value)
        return value.encode("utf-8", errors="ignore").decode("utf-8")

    # ── 统计 ──────────────────────────────────────────────────────────────────

    def get_stats(self) -> Dict[str, Any]:
        return {
            name: {
                "total": t.stats.total,
                "success_rate": round(t.stats.success_rate, 3),
                "avg_latency_ms": round(t.stats.avg_latency_ms, 1),
                "consecutive_fails": t.stats.consecutive_fails,
                "circuit_state": t.breaker.state.value,
            }
            for name, t in self._tools.items()
        }

    def _record_action_audit(
        self,
        tool: Tool,
        params: Dict[str, Any],
        context: Dict[str, Any],
        result: ToolResult,
        started_at: float,
    ) -> None:
        _record_structured_tool_error(
            getattr(result, "structured_error", None),
            getattr(result, "tool_name", "") or tool.name,
        )
        if getattr(self, "_audit_logger", None) is None:
            return
        manifest = manifest_for_tool(tool)
        try:
            data = result.data
            if tool.name == "load_skill" or tool.category == "skill_meta":
                skill_name = params.get("name", "")
                summary = f"skill={skill_name}, chars={len(data) if isinstance(data, str) else 0}"
            elif isinstance(data, list):
                summary = f"items={len(data)}"
            elif isinstance(data, dict):
                summary = ",".join(list(data.keys())[:6])
            else:
                summary = str(data)[:200] if data is not None else ""
            self._audit_logger.record(
                trace_id=str(context.get("trace_id") or context.get("request_id") or ""),
                channel=str(context.get("channel") or ""),
                account_id=str(context.get("account_id") or ""),
                sender_id=str(context.get("sender_id") or context.get("user_id") or ""),
                agent_id=str(context.get("agent_id") or context.get("agent_type") or ""),
                conv_id=str(context.get("conv_id") or ""),
                tool_name=tool.name,
                risk_level=manifest.risk_level,
                params=params,
                approval_id=str(context.get("approval_id") or ""),
                approval_status=str(context.get("approval_status") or ""),
                status="execute" if result.success else "fail",
                started_at=started_at,
                finished_at=time.time(),
                result_summary=summary,
                error=str(result.error or ""),
            )
        except Exception as ex:
            logger.warning("action audit write failed for %s: %s", tool.name, ex)


# ── 工具结果溢出保护（Phase 5 §7.3）─────────────────────────────────────────

import os as _os  # noqa: E402

MAX_TOOL_RESULT_CHARS = int(_os.getenv("MAX_TOOL_RESULT_CHARS", "8000"))
TOOL_RESULT_PREVIEW_CHARS = int(_os.getenv("TOOL_RESULT_PREVIEW_CHARS", "2000"))


def safe_tool_result(raw_data: Any, tool_name: str, context: dict) -> str:
    """将工具结果转为安全字符串，超限时落盘并返回预览。

    双层防护（与 R-RAG09 trim_rag_context 分工）：
      Layer 1 — 本函数：单次工具结果 > MAX_TOOL_RESULT_CHARS 时落盘 + 预览
      Layer 2 — trim_rag_context()：注入 LLM prompt 前最终压缩
    """
    result_str = normalize_tool_result_text(raw_data)
    if len(result_str) <= MAX_TOOL_RESULT_CHARS:
        return result_str

    # 尝试落盘到 scratchpad
    saved = False
    key = None
    try:
        tc = context.get("_tool_context") if context else None
        if tc and hasattr(tc, 'request') and tc.request:
            key = f"tool_result_overflow_{tool_name}_{len(result_str)}"
            tc.request.scratchpad[key] = result_str
            saved = True
    except Exception:
        pass  # 落盘失败不阻塞

    # JSON 安全截断
    preview = _safe_json_truncate(result_str, TOOL_RESULT_PREVIEW_CHARS)

    if saved:
        return (
            f"[工具结果完整保存（key={key}），"
            f"以下为前 {TOOL_RESULT_PREVIEW_CHARS} 字符预览]\n{preview}..."
        )
    else:
        logger.warning(
            "工具结果超限但 scratchpad 不可用，仅保留预览: %s (%s chars)",
            tool_name, len(result_str),
        )
        return (
            f"[工具结果超出限制（{len(result_str)}/{MAX_TOOL_RESULT_CHARS} 字符），"
            f"以下为前 {TOOL_RESULT_PREVIEW_CHARS} 字符预览]\n{preview}..."
        )


def _safe_json_truncate(text: str, max_chars: int) -> str:
    """安全截断：如果是 JSON 数组，保留前 N 个元素后截断；否则字符截断。"""
    if max_chars >= len(text):
        return text
    return safe_json_truncate(text, max_chars)


# ── RAG 上下文压缩（Phase 5 §7.3 Layer 2）───────────────────────────────────

MAX_RAG_CONTEXT_TOKENS = int(_os.getenv("MAX_RAG_CONTEXT_TOKENS", "2048"))
MAX_CHUNK_CHARS = int(_os.getenv("MAX_CHUNK_CHARS", "600"))


def _apply_headroom_rag_optimization(chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not chunks or not headroom_rag_enabled():
        return chunks
    rag_mode = headroom_rag_mode()
    cfg = context_optimizer_config()
    if rag_mode != ContextOptimizationMode.OPTIMIZE.value:
        cfg.mode = ContextOptimizationMode.AUDIT
    optimizer = ContextOptimizer(config=cfg)
    protect_top = max(0, env_int("HEADROOM_RAG_PROTECT_TOP", 5))
    min_score_raw = str(_os.getenv("HEADROOM_RAG_MIN_SCORE", "") or "").strip()
    min_score: Optional[float] = None
    if min_score_raw:
        try:
            min_score = float(min_score_raw)
        except ValueError:
            min_score = None

    optimized_chunks: List[Dict[str, Any]] = []
    for index, chunk in enumerate(chunks):
        new_chunk = dict(chunk)
        content = str(new_chunk.get("content") or "")
        score_value = new_chunk.get("raw_similarity_score", new_chunk.get("score", 0.0))
        try:
            score = float(score_value or 0.0)
        except (TypeError, ValueError):
            score = 0.0

        eligible_by_rank = index >= protect_top
        eligible_by_score = min_score is not None and score < min_score
        if not (eligible_by_rank or eligible_by_score):
            optimized_chunks.append(new_chunk)
            continue

        result = optimizer.optimize_text(
            content,
            object_type="rag",
            role="assistant",
            protect_recent=0,
            metadata={
                "rank": index + 1,
                "score": score,
                "rag_mode": rag_mode,
            },
        )
        meta = dict(new_chunk.get("metadata") or {})
        meta["rag_context_optimization"] = result.trace_metadata()
        new_chunk["metadata"] = meta
        new_chunk["rag_context_optimized"] = bool(rag_mode == "optimize" and result.used_compressed)
        if rag_mode == "optimize" and result.used_compressed:
            new_chunk["content"] = result.optimized_text
            new_chunk["_token_est"] = max(1, len(result.optimized_text) // 2)
        optimized_chunks.append(new_chunk)
    return optimized_chunks


def trim_rag_context(
    results: List[Dict[str, Any]],
    max_tokens: int = MAX_RAG_CONTEXT_TOKENS,
    max_chunk_chars: int = MAX_CHUNK_CHARS,
) -> List[Dict[str, Any]]:
    """按 raw_similarity_score 排序后压缩 RAG 检索结果。

    策略（对应 R-RAG09）：
    1. 按 raw_similarity_score 降序排序（优先高质量 chunk）
    2. 单个 chunk content 截断到 max_chunk_chars（中文友好）
    3. 用字符数/2 估算 token 预算，超预算的 chunk 丢弃
    4. 去重（相同 content hash 只保留最高分）
    5. 保留足够多的结果（最少 3 条，除非输入少于 3 条）

    Args:
        results: 检索结果列表，每项需含 content 和 raw_similarity_score
        max_tokens: 最大 token 预算（默认 2048）
        max_chunk_chars: 单 chunk 最大字符数（默认 600）

    Returns:
        压缩后的结果列表（保持 raw_similarity_score, metadata, retrieval_mode 等）
    """
    if not results:
        return []

    # 1. 按 raw_similarity_score 降序排序
    sorted_results = sorted(
        results,
        key=lambda r: r.get("raw_similarity_score", r.get("score", 0)),
        reverse=True,
    )

    # 2. 去重（相同 content[:120] hash）
    seen = set()
    deduped = []
    for r in sorted_results:
        content = r.get("content", "")
        key = str(hash(content[:120]))
        if key not in seen:
            seen.add(key)
            deduped.append(r)

    # 3. 截断 + 预算控制
    token_budget = max_tokens
    trimmed = []
    min_keep = min(3, len(deduped))  # 最少保留 3 条

    for i, chunk in enumerate(deduped):
        content = chunk.get("content", "")
        # Small-to-Big: expanded parent 不受 MAX_CHUNK_CHARS 约束，全量保留
        is_expanded = (chunk.get("metadata") or {}).get("expanded_from_sentence") is True
        if not is_expanded and len(content) > max_chunk_chars:
            content = content[:max_chunk_chars] + "…"
        # 估算 token（中文约 2 字符/token）
        estimated_tokens = max(1, len(content) // 2)

        is_last_min = (len(deduped) - i) <= min_keep - len(trimmed)
        if token_budget >= estimated_tokens or is_last_min:
            new_chunk = dict(chunk)
            new_chunk["content"] = content
            new_chunk["_token_est"] = estimated_tokens
            trimmed.append(new_chunk)
            token_budget -= estimated_tokens

    # Small-to-Big 极端情况：仅剩 1 条 expanded parent 且超预算
    if len(trimmed) == 1 and (trimmed[0].get("metadata") or {}).get("expanded_from_sentence"):
        sole_content = trimmed[0].get("content", "")
        if len(sole_content) // 2 > max_tokens:
            trimmed[0]["content"] = (
                sole_content
                + "\n\n[注：为控制上下文长度，已省略其他相关片段。"
                + "可缩小查询范围或指定文档以获取更精确的结果。]"
            )

    logger.info(
        f"trim_rag_context: {len(results)} → {len(trimmed)} chunks, "
        f"token budget: {max_tokens}（剩余 {token_budget}）"
    )
    return _apply_headroom_rag_optimization(trimmed)
