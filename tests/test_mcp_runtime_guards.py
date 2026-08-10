from __future__ import annotations

import sys
from pathlib import Path

import pytest

from mcp.mcp_registry import MCPServerConfig, MCPServerRegistry, MCPToolPolicy
from mcp.mcp_transport_http import StreamableHTTPTransport
from mcp.tool_manager import MCPToolManager


FIXTURE = Path(__file__).parent / "fixtures" / "mock_mcp_server.py"


class InMemoryRegistry(MCPServerRegistry):
    def __init__(self, servers):
        self._servers = servers


def manager(max_tools=64, max_servers=3, max_result=1048576, idle_ttl=1800) -> MCPToolManager:
    m = MCPToolManager.__new__(MCPToolManager)
    m._tools = {}
    m._cache = {}
    m._audit_logger = None
    m._approval_lifecycle = None
    m._mcp_clients = {}
    m._mcp_connections = {}
    m._mcp_tool_index = {}
    m._mcp_meta_registered = False
    m._mcp_enabled = True
    m._mcp_allow_adhoc = False
    m._mcp_max_servers_per_session = max_servers
    m._mcp_max_global_processes = 10
    m._mcp_max_tools_per_server = max_tools
    m._mcp_idle_ttl_seconds = idle_ttl
    m._mcp_max_result_bytes = max_result
    m.set_mcp_registry(InMemoryRegistry({
        "mock": MCPServerConfig(
            name="mock",
            transport="stdio",
            command=sys.executable,
            args=[str(FIXTURE)],
            allowed_agents=["general"],
            trusted=True,
            tool_policy={
                "echo": MCPToolPolicy(read_write="read", risk_level="low", requires_approval=False),
                "write_note": MCPToolPolicy(read_write="write", risk_level="medium", requires_approval=True),
            },
        )
    }))
    return m


def ctx(conv="c1"):
    return {
        "user_id": "u",
        "conv_id": conv,
        "session_key": conv,
        "agent_type": "general",
        "permission_level": "default",
        "channel": "webchat",
    }


@pytest.mark.asyncio
async def test_too_many_tools_disconnects_server():
    m = manager(max_tools=1)

    with pytest.raises(RuntimeError):
        await m.connect_mcp_server("mock", context=ctx())

    assert m._mcp_clients == {}
    assert m._mcp_tool_index == {}


@pytest.mark.asyncio
async def test_per_session_limit_blocks_second_server_connection():
    m = manager(max_servers=1)
    m.set_mcp_registry(InMemoryRegistry({
        "mock1": MCPServerConfig(name="mock1", transport="stdio", command=sys.executable, args=[str(FIXTURE)], allowed_agents=["general"], trusted=True),
        "mock2": MCPServerConfig(name="mock2", transport="stdio", command=sys.executable, args=[str(FIXTURE)], allowed_agents=["general"], trusted=True),
    }))

    await m.connect_mcp_server("mock1", context=ctx())
    with pytest.raises(RuntimeError):
        await m.connect_mcp_server("mock2", context=ctx())

    await m.disconnect_all_mcp_servers()


@pytest.mark.asyncio
async def test_disabled_registry_server_cannot_connect():
    m = manager()
    m.set_mcp_registry(InMemoryRegistry({
        "mock": MCPServerConfig(
            name="mock",
            enabled=False,
            auto_connect=True,
            transport="stdio",
            command=sys.executable,
            args=[str(FIXTURE)],
        )
    }))

    with pytest.raises(PermissionError, match="disabled in registry"):
        await m.connect_mcp_server("mock", context=ctx())


@pytest.mark.asyncio
async def test_idle_cleanup_closes_connection_and_unregisters_tools():
    m = manager(idle_ttl=10)
    await m.connect_mcp_server("mock", context=ctx())

    for record in m._mcp_connections.values():
        record.last_used_at = 0

    cleaned = await m.cleanup_idle_mcp_connections(now=100)

    assert cleaned == 1
    assert m._mcp_clients == {}
    assert "mcp__mock__echo" not in m._tools


@pytest.mark.asyncio
async def test_result_size_limit_returns_tool_error():
    m = manager(max_result=20)
    await m.connect_mcp_server("mock", context=ctx())

    result = await m.call("mcp__mock__echo", {"text": "x" * 100}, context=ctx())

    assert result.success is False
    assert "maximum size" in result.error

    await m.disconnect_all_mcp_servers()


def test_streamable_http_headers_include_current_mcp_headers():
    transport = StreamableHTTPTransport(
        "https://example.com/mcp",
        headers={"Authorization": "Bearer token"},
    )
    transport.session_id = "session-1"

    headers = transport.request_headers()

    assert headers["Accept"] == "application/json, text/event-stream"
    assert headers["MCP-Protocol-Version"] == "2025-11-25"
    assert headers["MCP-Session-Id"] == "session-1"
    assert headers["Authorization"] == "Bearer token"
