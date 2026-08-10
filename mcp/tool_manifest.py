from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, Optional


@dataclass(frozen=True)
class ToolManifest:
    tool_name: str
    category: str = "general"
    read_write: str = "read"
    risk_level: str = "low"
    requires_approval: bool = False
    concurrency_safe: bool = True
    idempotent: Optional[bool] = None  # R-PTS02: None 时按 read_write 自动推导
    allowed_agents: list[str] = field(default_factory=list)
    allowed_channels: list[str] = field(default_factory=list)
    allowed_permission_levels: list[str] = field(default_factory=lambda: ["default", "admin", "readonly"])
    gateway_exposed: bool = True
    # R-PTS03: 版本兼容约束（可选）
    min_version: Optional[str] = None   # 最低兼容版本
    max_version: Optional[str] = None   # 最高兼容版本
    # R-TIS06: 成本估算
    estimated_cost: str = "low"  # low | medium | high
    # R-TCO01: I/O schema（用于依赖推断）
    input_schema: Optional[Dict[str, Any]] = None
        # {"doc_id": {"type": "string", "required": True, "description": "文档ID"}}
    output_schema: Optional[Dict[str, Any]] = None
        # {"doc_id": {"type": "string", "description": "创建的文档ID"}}
    # R-TCO01: 显式依赖声明
    depends_on: Optional[List[str]] = None
        # ["doc_search"]  ← 本工具依赖 doc_search 的输出
    # R-TCO04: 成本估算元数据
    cost_estimate: Optional[Dict[str, Any]] = None
        # {"avg_tokens": 500, "api_call_cost": 0.0, "avg_latency_ms": 200, "is_expensive": false}
    # HITL risk metadata. Optional fields preserve compatibility with external tools.
    reversibility: str = "unknown"  # reversible | compensatable | irreversible | unknown
    supports_compensation: bool = False
    data_classification: str = "unknown"  # public | internal | confidential | restricted | unknown
    default_resource_tier: str = "unknown"
    affected_resource_count_param: Optional[str] = None
    target_environment_param: Optional[str] = None
    approval_policy_key: Optional[str] = None

    def __post_init__(self):
        # R-PTS02: idempotent 默认推导 — read 操作默认幂等，write 操作默认非幂等
        if self.idempotent is None:
            object.__setattr__(self, 'idempotent', self.read_write == "read")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


DEFAULT_TOOL_MANIFESTS: Dict[str, ToolManifest] = {
    "agent_memory_search": ToolManifest(
        tool_name="agent_memory_search",
        category="memory",
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
    ),
    "knowledge_search": ToolManifest(
        tool_name="knowledge_search",
        category="rag",
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
    ),
    "doc_search": ToolManifest(
        tool_name="doc_search",
        category="document",
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
    ),
    "doc_summarize": ToolManifest(
        tool_name="doc_summarize",
        category="document",
        risk_level="medium",
        allowed_agents=["general", "technical"],
        allowed_channels=["webchat"],
        estimated_cost="high",
    ),
    "doc_keywords": ToolManifest(
        tool_name="doc_keywords",
        category="document",
        allowed_agents=["general", "technical"],
        allowed_channels=["webchat"],
        estimated_cost="high",
    ),
    "doc_proofread": ToolManifest(
        tool_name="doc_proofread",
        category="document",
        risk_level="medium",
        allowed_agents=["review"],
        allowed_channels=["webchat"],
        estimated_cost="high",
    ),
    "load_skill": ToolManifest(
        tool_name="load_skill",
        category="skill_meta",
        read_write="read",
        risk_level="low",
        requires_approval=False,
        concurrency_safe=False,
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
    ),
    "unload_skill": ToolManifest(
        tool_name="unload_skill",
        category="skill_meta",
        read_write="read",
        risk_level="low",
        requires_approval=False,
        concurrency_safe=True,
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
    ),
    "read_tool_result": ToolManifest(
        tool_name="read_tool_result",
        category="system",
        read_write="read",
        risk_level="low",
        requires_approval=False,
        concurrency_safe=True,
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
        allowed_permission_levels=["default", "admin", "readonly"],
        gateway_exposed=True,
    ),
    "read_compressed_content": ToolManifest(
        tool_name="read_compressed_content",
        category="system",
        read_write="read",
        risk_level="low",
        requires_approval=False,
        concurrency_safe=True,
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
        allowed_permission_levels=["default", "admin", "readonly"],
        gateway_exposed=True,
    ),
    "web_search": ToolManifest(
        tool_name="web_search",
        category="search",
        risk_level="medium",
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
    ),
    "read_document": ToolManifest(
        tool_name="read_document",
        category="file",
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
    ),
    "list_documents": ToolManifest(
        tool_name="list_documents",
        category="file",
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
    ),
    "write_document": ToolManifest(
        tool_name="write_document",
        category="file",
        read_write="write",
        risk_level="high",
        requires_approval=True,
        concurrency_safe=False,
        allowed_agents=["general"],
        allowed_channels=["webchat"],
        allowed_permission_levels=["default", "admin"],
    ),
    "edit_document": ToolManifest(
        tool_name="edit_document",
        category="file",
        read_write="write",
        risk_level="high",
        requires_approval=True,
        concurrency_safe=False,
        allowed_agents=["general", "review"],
        allowed_channels=["webchat"],
        allowed_permission_levels=["default", "admin"],
    ),
    "export_document": ToolManifest(
        tool_name="export_document",
        category="file",
        read_write="write",
        risk_level="high",
        requires_approval=True,
        concurrency_safe=False,
        allowed_agents=["general"],
        allowed_channels=["webchat"],
        allowed_permission_levels=["default", "admin"],
    ),
    "connect_mcp": ToolManifest(
        tool_name="connect_mcp",
        category="mcp_management",
        read_write="write",
        risk_level="medium",
        requires_approval=True,
        concurrency_safe=False,
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
        allowed_permission_levels=["admin"],
    ),
    "list_mcp_servers": ToolManifest(
        tool_name="list_mcp_servers",
        category="mcp_management",
        read_write="read",
        risk_level="low",
        requires_approval=False,
        concurrency_safe=True,
        allowed_agents=["general", "technical", "review"],
        allowed_channels=["webchat"],
    ),
    "disconnect_mcp_server": ToolManifest(
        tool_name="disconnect_mcp_server",
        category="mcp_management",
        read_write="write",
        risk_level="medium",
        requires_approval=True,
        concurrency_safe=False,
        allowed_agents=["general", "technical"],
        allowed_channels=["webchat"],
        allowed_permission_levels=["admin"],
    ),
    "create_skill": ToolManifest(
        tool_name="create_skill",
        category="skill_meta",
        read_write="write",
        risk_level="high",
        requires_approval=True,
        concurrency_safe=False,
        allowed_agents=["general", "technical"],
        allowed_channels=["webchat"],
    ),
}


def manifest_for_tool(tool: Any) -> ToolManifest:
    explicit = getattr(tool, "manifest", None)
    if explicit is not None:
        return explicit
    default = DEFAULT_TOOL_MANIFESTS.get(getattr(tool, "name", ""))
    if default is not None:
        return default
    return ToolManifest(
        tool_name=getattr(tool, "name", "unknown"),
        category=getattr(tool, "category", "general"),
        risk_level="unknown",
        gateway_exposed=False,
        allowed_permission_levels=[],
    )


def tool_allowed_by_manifest(
    tool: Any,
    *,
    context: Optional[Dict[str, Any]] = None,
    agent_type: Optional[str] = None,
) -> bool:
    manifest = manifest_for_tool(tool)
    context = context or {}
    tool_context = context.get("_tool_context")

    gateway_entry = bool(context.get("gateway_entry"))
    channel = context.get("channel") or getattr(tool_context, "channel", "")
    permission_level = str(
        context.get("permission_level")
        or getattr(tool_context, "permission_level", "")
        or "default"
    )

    if gateway_entry and not manifest.gateway_exposed:
        return False
    if agent_type and manifest.allowed_agents and agent_type not in manifest.allowed_agents:
        return False
    if gateway_entry and manifest.allowed_channels and channel not in manifest.allowed_channels:
        return False
    if manifest.allowed_permission_levels and permission_level not in manifest.allowed_permission_levels:
        return False
    if permission_level == "readonly" and manifest.read_write != "read":
        return False
    return True
