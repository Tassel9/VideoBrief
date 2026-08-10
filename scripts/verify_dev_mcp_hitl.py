"""Exercise the development MCP read path and HITL-approved write replay."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from agents.approval_lifecycle import ApprovalLifecycleManager
from mcp.mcp_registry import MCPServerRegistry
from mcp.tool_manager import MCPToolManager


def _require_dev_runtime() -> None:
    if os.getenv("DOCFLOW_ENV", "").strip().lower() not in {"dev", "development"}:
        raise RuntimeError("This verifier may run only with DOCFLOW_ENV=dev/development")
    if os.getenv("MCP_ENABLED", "0").strip().lower() not in {"1", "true", "yes", "on"}:
        raise RuntimeError("MCP_ENABLED must be true")


def _context() -> dict[str, Any]:
    return {
        "request_id": "dev-mcp-hitl-acceptance",
        "trace_id": "dev-mcp-hitl-acceptance",
        "user_id": "dev-acceptance-admin",
        "tenant_id": "dev",
        "conv_id": "dev-mcp-hitl-acceptance",
        "session_key": "dev-mcp-hitl-acceptance",
        "agent_type": "general",
        "permission_level": "admin",
        "channel": "webchat",
    }


async def verify() -> dict[str, Any]:
    _require_dev_runtime()
    registry = MCPServerRegistry.from_env()
    mysql_server = registry.get("toolbox-mysql")
    if mysql_server is None or not mysql_server.enabled or not mysql_server.auto_connect:
        raise RuntimeError("development toolbox-mysql MCP server must be enabled and auto_connect=true")

    manager = MCPToolManager(
        api_key="dev-runtime-verifier",
        base_url="http://127.0.0.1/dev-runtime-verifier-unused",
    )
    manager._mcp_enabled = True
    manager._mcp_allow_adhoc = False
    manager.set_mcp_registry(registry)
    lifecycle = ApprovalLifecycleManager(default_timeout_seconds=300)
    manager.set_approval_lifecycle(lifecycle)
    manager.register_mcp_meta_tools(registry)
    context = _context()

    try:
        connection = await manager.connect_mcp_server("toolbox-mysql", context=context)
        tools_by_original_name = {
            item["original_name"]: item["name"] for item in connection.get("tools") or []
        }
        read_tool = tools_by_original_name.get("list_tables", "")
        write_tool = tools_by_original_name.get("execute_sql", "")
        if not read_tool or not write_tool:
            raise RuntimeError("toolbox-mysql MCP tools list_tables/execute_sql are required")

        read = await manager.call(
            read_tool,
            {"output_format": "simple"},
            context=context,
            use_cache=False,
        )
        if not read.success:
            raise RuntimeError(f"MCP read failed: {read.error}")

        requested = await manager.call(
            write_tool,
            {
                "sql": (
                    "CREATE TABLE IF NOT EXISTS dev_feature_acceptance "
                    "(id BIGINT PRIMARY KEY, verified_at VARCHAR(128) NOT NULL)"
                )
            },
            context=context,
            use_cache=False,
        )
        if not requested.data.get("approval_required") or not requested.data.get("approval_id"):
            raise RuntimeError("MCP write did not pause for HITL approval")

        approval_id = str(requested.data["approval_id"])
        record = await lifecycle.approve(approval_id, decided_by=context["user_id"])
        if record is None:
            raise RuntimeError("HITL approval record disappeared before replay")
        replay = await manager.call(
            record.tool_name,
            record.params,
            context={
                **record.context,
                "approval_granted": True,
                "approval_id": approval_id,
                "approval_status": "approved",
            },
            use_cache=False,
        )
        if not replay.success:
            raise RuntimeError(f"approved MCP write replay failed: {replay.error}")

        return {
            "registry": str(registry.path),
            "server": "toolbox-mysql",
            "read": {"success": read.success, "tool": read.tool_name},
            "write": {
                "paused_for_approval": True,
                "approval_id": approval_id,
                "decision": record.status,
                "replay_success": replay.success,
                "tool": replay.tool_name,
            },
        }
    finally:
        await manager.disconnect_all_mcp_servers()


def main() -> None:
    print(json.dumps(asyncio.run(verify()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
