from __future__ import annotations

import sys
from pathlib import Path

import pytest

from agents.approval_lifecycle import ApprovalLifecycleManager
from mcp.mcp_registry import MCPServerConfig, MCPServerRegistry, MCPToolPolicy
from mcp.tool_manager import MCPToolManager


FIXTURE = Path(__file__).parent / "fixtures" / "mock_mcp_server.py"


class InMemoryRegistry(MCPServerRegistry):
    def __init__(self, servers):
        self._servers = servers


def make_manager() -> MCPToolManager:
    manager = MCPToolManager.__new__(MCPToolManager)
    manager._tools = {}
    manager._cache = {}
    manager._audit_logger = None
    manager._approval_lifecycle = ApprovalLifecycleManager(default_timeout_seconds=999)
    manager._mcp_clients = {}
    manager._mcp_connections = {}
    manager._mcp_tool_index = {}
    manager._mcp_meta_registered = False
    manager._mcp_enabled = True
    manager._mcp_allow_adhoc = False
    manager._mcp_max_servers_per_session = 3
    manager._mcp_max_global_processes = 10
    manager._mcp_max_tools_per_server = 64
    manager._mcp_idle_ttl_seconds = 1800
    manager._mcp_max_result_bytes = 1048576
    manager.set_mcp_registry(InMemoryRegistry({
        "mock": MCPServerConfig(
            name="mock",
            transport="stdio",
            command=sys.executable,
            args=[str(FIXTURE)],
            allowed_agents=["general", "technical"],
            trusted=False,
            tool_policy={
                "echo": MCPToolPolicy(read_write="read", risk_level="low", requires_approval=False),
                "write_note": MCPToolPolicy(read_write="write", risk_level="medium", requires_approval=True),
            },
        )
    }))
    manager.register_mcp_meta_tools(manager._mcp_registry)
    return manager


def context(permission_level: str = "admin"):
    return {
        "request_id": "req-1",
        "user_id": "u1",
        "conv_id": "c1",
        "session_key": "c1",
        "agent_type": "general",
        "permission_level": permission_level,
        "channel": "webchat",
    }


@pytest.mark.asyncio
async def test_connect_mcp_requires_admin_permission_level():
    manager = make_manager()

    result = await manager.call(
        "connect_mcp",
        {"server_name": "mock"},
        context=context(permission_level="default"),
    )

    assert result.success is False
    assert result.error == "tool not allowed by channel/session policy"
    assert manager._approval_lifecycle.get_pending_count() == 0


@pytest.mark.asyncio
async def test_connect_mcp_requests_approval_before_starting_server():
    manager = make_manager()

    result = await manager.call("connect_mcp", {"server_name": "mock"}, context=context())

    assert result.success is False
    assert result.error == "approval_required"
    assert result.data["approval_required"] is True
    assert manager._mcp_clients == {}
    assert manager._approval_lifecycle.get_pending_count() == 1


@pytest.mark.asyncio
async def test_approval_replay_connects_server_and_external_write_tool_requires_approval():
    manager = make_manager()
    ctx = context()
    requested = await manager.call("connect_mcp", {"server_name": "mock"}, context=ctx)
    record = await manager._approval_lifecycle.approve(requested.data["approval_id"])

    replay = await manager.call(
        record.tool_name,
        record.params,
        context={**record.context, "approval_granted": True, "approval_id": record.approval_id},
        use_cache=False,
    )

    assert replay.success is True
    assert ("u1:c1", "mock") in manager._mcp_clients

    write = await manager.call("mcp__mock__write_note", {"text": "secret"}, context=ctx)
    assert write.success is False
    assert write.error == "approval_required"

    read = await manager.call("mcp__mock__echo", {"text": "ok"}, context=ctx)
    assert read.success is True

    await manager.disconnect_all_mcp_servers()


@pytest.mark.asyncio
async def test_deny_keeps_server_disconnected():
    manager = make_manager()
    requested = await manager.call("connect_mcp", {"server_name": "mock"}, context=context())

    denied = await manager._approval_lifecycle.deny(requested.data["approval_id"], reason="no")

    assert denied.status == "denied"
    assert manager._mcp_clients == {}


@pytest.mark.asyncio
async def test_full_pipeline_rejects_retired_approval_replay_without_durable_ledger():
    manager = MCPToolManager(
        api_key="test",
        base_url="http://127.0.0.1/unused",
    )
    manager._mcp_enabled = True
    manager._mcp_allow_adhoc = False
    lifecycle = ApprovalLifecycleManager(default_timeout_seconds=999)
    manager.set_approval_lifecycle(lifecycle)
    manager.set_mcp_registry(InMemoryRegistry({
        "mock": MCPServerConfig(
            name="mock",
            transport="stdio",
            command=sys.executable,
            args=[str(FIXTURE)],
            allowed_agents=["general"],
            tool_policy={
                "echo": MCPToolPolicy(read_write="read", risk_level="low", requires_approval=False),
                "write_note": MCPToolPolicy(read_write="write", risk_level="high", requires_approval=True),
            },
        )
    }))
    try:
        await manager.connect_mcp_server("mock", context=context())
        requested = await manager.call(
            "mcp__mock__write_note", {"text": "approved"}, context=context()
        )
        assert requested.success is False
        assert requested.error == "Tool requires durable HITL with a bound run_id"
        assert requested.data["approval_required"] is False

        replay = await manager.call(
            "mcp__mock__write_note",
            {"text": "approved"},
            context={**context(), "approval_granted": True, "approval_id": "retired"},
        )
        assert replay.success is False
        assert "bound HITL ledger" in replay.error
    finally:
        await manager.disconnect_all_mcp_servers()
