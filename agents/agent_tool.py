from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from mcp.tool_manifest import ToolManifest

if TYPE_CHECKING:
    from agents.base import BaseAgent, Request

logger = logging.getLogger(__name__)

MAX_AGENT_TOOL_DEPTH = 2
AGENT_TOOL_CALLERS = ("general", "technical", "review")


@dataclass
class AgentToolResult:
    """Result returned when an Agent is called as a tool."""

    content: str
    success: bool
    agent_type: str
    latency_ms: float = 0.0
    error: Optional[str] = None
    depth: int = 1
    isolated: bool = False
    steps_used: int = 0
    tools_called: List[str] = field(default_factory=list)
    interrupted: Optional[Any] = None

    def to_unified_output(self):
        """Convert AgentToolResult to UnifiedToolOutput (R-TIS01)."""
        from mcp.error_codes import ErrorCode, ErrorInfo
        from mcp.unified_output import UnifiedToolOutput

        if self.success:
            return UnifiedToolOutput.of_success(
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
            elif self.error == "missing_tool_manager_or_client":
                code = ErrorCode.INTERNAL_ERROR
            return UnifiedToolOutput.of_error(
                ErrorInfo(type=code, message=self.error or "Agent tool failed"),
                tool_name=f"agent_{self.agent_type}",
                latency_ms=self.latency_ms,
            )


class AgentTool:
    """Wrap an Agent as an MCP-compatible tool.

    Default mode preserves the original inline behavior. When ``isolated=True``,
    calls are delegated to ``agents.subagent.spawn_subagent`` with an isolated
    context, read-only permission, and subagent tool allowlist enforcement.
    """

    def __init__(
        self,
        agent: "BaseAgent",
        description: str,
        input_schema: Optional[Dict[str, Any]] = None,
        category: str = "agent",
        tags: Optional[List[str]] = None,
        max_depth: int = MAX_AGENT_TOOL_DEPTH,
        *,
        isolated: bool = False,
        subagent_profile: str = "research",
    ):
        self._agent = agent
        self._description = description
        self._input_schema = input_schema or {
            "type": "object",
            "properties": {
                "input": {
                    "type": "string",
                    "description": "Input text delegated to the target agent.",
                },
            },
            "required": ["input"],
        }
        self._category = category
        self._tags = tags or ["agent", agent.agent_type.value]
        self._max_depth = max_depth
        self._isolated = isolated
        self._subagent_profile = subagent_profile

    @property
    def name(self) -> str:
        return f"agent_{self._agent.agent_type.value}"

    @property
    def description(self) -> str:
        return self._description

    @property
    def isolated(self) -> bool:
        return self._isolated

    @property
    def subagent_profile(self) -> str:
        return self._subagent_profile

    async def call(
        self,
        params: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> AgentToolResult:
        from agents.base import Request

        input_text = params.get("input", "")
        if not input_text:
            return AgentToolResult(
                content="错误：缺少 input 参数",
                success=False,
                agent_type=self._agent.agent_type.value,
                error="missing input",
                isolated=self._isolated,
            )

        ctx = context or {}
        depth = int(ctx.get("depth", 0) or 0) + 1

        if depth > self._max_depth:
            logger.warning("AgentTool %s reached max depth %s", self.name, self._max_depth)
            return AgentToolResult(
                content=f"已达到最大调用深度 ({self._max_depth})，无法继续委托 Agent 处理。",
                success=False,
                agent_type=self._agent.agent_type.value,
                error="max_depth_exceeded",
                depth=depth,
                isolated=self._isolated,
            )

        if self._isolated:
            return await self._call_isolated(input_text, ctx, depth)

        t0 = time.monotonic()
        try:
            parent_request = self._parent_request_from_context(ctx)
            req = Request(
                message=input_text,
                user_id=ctx.get("user_id", "agent_tool"),
                conv_id=ctx.get("conv_id", "agent_tool"),
                context=ctx.get("context", ""),
                tenant_id=str(ctx.get("tenant_id", getattr(parent_request, "tenant_id", "default"))),
                run_id=str(ctx.get("run_id", getattr(parent_request, "run_id", ""))),
                parent_execution_id=str(
                    ctx.get("execution_id", getattr(parent_request, "execution_id", ""))
                ) or None,
                run_owner=False,
            )
            response = await self._agent.handle(req)
            ms = (time.monotonic() - t0) * 1000

            return AgentToolResult(
                content=response.content,
                success=response.success,
                agent_type=self._agent.agent_type.value,
                latency_ms=ms,
                error=response.error,
                depth=depth,
                interrupted=getattr(response, "interrupted", None),
            )
        except Exception as ex:
            ms = (time.monotonic() - t0) * 1000
            logger.error("AgentTool %s failed: %s", self.name, ex)
            return AgentToolResult(
                content=f"Agent 工具调用失败: {ex}",
                success=False,
                agent_type=self._agent.agent_type.value,
                latency_ms=ms,
                error=str(ex),
                depth=depth,
            )

    async def _call_isolated(
        self,
        input_text: str,
        context: Dict[str, Any],
        depth: int,
    ) -> AgentToolResult:
        from agents.subagent import spawn_subagent

        tool_manager = getattr(self._agent, "_tool_manager", None)
        client = getattr(self._agent, "_client", None)
        parent_request = self._parent_request_from_context(context)
        model = (
            getattr(parent_request, "model", None)
            or getattr(self._agent, "_model", None)
            or ""
        )

        if tool_manager is None or client is None:
            return AgentToolResult(
                content="Agent 工具隔离调用失败：缺少 tool_manager 或 LLM client。",
                success=False,
                agent_type=self._agent.agent_type.value,
                error="missing_tool_manager_or_client",
                depth=depth,
                isolated=True,
            )

        result = await spawn_subagent(
            client=client,
            model=model,
            tool_manager=tool_manager,
            task=input_text,
            parent_request=parent_request,
            parent_context=context,
            profile=self._subagent_profile,
            middleware=getattr(self._agent, "_middleware", None),
        )
        return AgentToolResult(
            content=result.content,
            success=result.success,
            agent_type=self._agent.agent_type.value,
            latency_ms=result.latency_ms,
            error=result.error,
            depth=depth,
            isolated=True,
            steps_used=result.steps_used,
            tools_called=result.tools_called,
            interrupted=getattr(result, "interrupted", None),
        )

    @staticmethod
    def _parent_request_from_context(context: Dict[str, Any]) -> Optional["Request"]:
        tool_context = context.get("_tool_context") if isinstance(context, dict) else None
        return getattr(tool_context, "request", None)

    def to_tool(self) -> Any:
        from mcp.tool_manager import Tool

        target_type = self._agent.agent_type.value
        allowed_agents = [agent for agent in AGENT_TOOL_CALLERS if agent != target_type]

        return Tool(
            name=self.name,
            description=self._description,
            handler=self._mcp_handler,
            schema=self._input_schema,
            output_schema={
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "success": {"type": "boolean"},
                    "agent_type": {"type": "string"},
                    "isolated": {"type": "boolean"},
                    "steps_used": {"type": "integer"},
                    "tools_called": {"type": "array", "items": {"type": "string"}},
                },
            },
            category=self._category,
            tags=self._tags,
            manifest=ToolManifest(
                tool_name=self.name,
                category="agent",
                read_write="read",
                risk_level="medium",
                requires_approval=False,
                concurrency_safe=False,
                allowed_agents=allowed_agents,
                allowed_channels=["webchat"],
                allowed_permission_levels=["default", "admin", "readonly"],
                gateway_exposed=True,
            ),
        )

    async def _mcp_handler(
        self,
        params: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        result = await self.call(params, context)
        return [{
            "content": result.content,
            "success": result.success,
            "agent_type": result.agent_type,
            "latency_ms": round(result.latency_ms, 1),
            "depth": result.depth,
            "error": result.error,
            "isolated": result.isolated,
            "steps_used": result.steps_used,
            "tools_called": result.tools_called,
            "approval_required": result.interrupted is not None,
            "interrupted": result.interrupted,
        }]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self._description,
            "agent_type": self._agent.agent_type.value,
            "category": self._category,
            "tags": self._tags,
            "max_depth": self._max_depth,
            "input_schema": self._input_schema,
            "isolated": self._isolated,
            "subagent_profile": self._subagent_profile,
        }
