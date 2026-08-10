from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from mcp.mcp_registry import MCPServerConfig, MCPServerRegistry, MCPToolPolicy
from mcp.tool_manager import MCPToolManager, Tool, mcp_scope_id_from_context, normalize_mcp_public_name


FIXTURE = Path(__file__).parent / "fixtures" / "mock_mcp_server.py"


class InMemoryRegistry(MCPServerRegistry):
    def __init__(self, servers):
        self._servers = servers


def make_manager(monkeypatch) -> MCPToolManager:
    monkeypatch.setenv("MCP_ENABLED", "1")
    manager = MCPToolManager.__new__(MCPToolManager)
    manager._tools = {}
    manager._cache = {}
    manager._audit_logger = None
    manager._approval_lifecycle = None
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
    return manager


def registry() -> InMemoryRegistry:
    return InMemoryRegistry({
        "mock": MCPServerConfig(
            name="mock",
            transport="stdio",
            command=sys.executable,
            args=[str(FIXTURE)],
            allowed_agents=["general", "technical", "review"],
            trusted=True,
            tool_policy={
                "echo": MCPToolPolicy(read_write="read", risk_level="low", requires_approval=False),
                "write_note": MCPToolPolicy(read_write="write", risk_level="medium", requires_approval=True),
            },
        )
    })


def context(user="u1", conv="c1", agent="general"):
    return {
        "user_id": user,
        "conv_id": conv,
        "session_key": conv,
        "agent_type": agent,
        "permission_level": "default",
        "channel": "webchat",
    }


def names(definitions):
    return {item["function"]["name"] for item in definitions}


def test_scope_id_requires_session():
    with pytest.raises(ValueError):
        mcp_scope_id_from_context({"user_id": "u"})
    assert mcp_scope_id_from_context({"user_id": "u", "conv_id": "c"}) == "u:c"


def test_public_name_normalization_limits_length():
    name = normalize_mcp_public_name("server.name", "tool.with.dots/" + "x" * 100)
    assert name.startswith("mcp__server_name__")
    assert len(name) <= 64
    assert "." not in name and "/" not in name


@pytest.mark.asyncio
async def test_connect_registers_scope_filtered_proxy_tool(monkeypatch):
    manager = make_manager(monkeypatch)
    manager.set_mcp_registry(registry())

    result = await manager.connect_mcp_server("mock", context=context("u1", "c1"))
    assert result["connected"] is True
    assert "mcp__mock__echo" in {item["name"] for item in result["tools"]}

    visible_a = names(manager.get_function_definitions_for_agent("general", context=context("u1", "c1")))
    visible_b = names(manager.get_function_definitions_for_agent("general", context=context("u2", "c2")))

    assert "mcp__mock__echo" in visible_a
    assert "mcp__mock__echo" not in visible_b

    call = await manager.call("mcp__mock__echo", {"text": "hello"}, context=context("u1", "c1"))
    assert call.success is True
    assert call.data["structuredContent"] == {"echo": "hello"}

    await manager.disconnect_all_mcp_servers()


@pytest.mark.asyncio
async def test_disconnect_only_removes_current_scope(monkeypatch):
    manager = make_manager(monkeypatch)
    manager.set_mcp_registry(registry())

    await manager.connect_mcp_server("mock", context=context("u1", "c1"))
    await manager.connect_mcp_server("mock", context=context("u2", "c2"))

    await manager.disconnect_mcp_server("mock", context=context("u1", "c1"))

    assert "mcp__mock__echo" not in names(manager.get_function_definitions_for_agent("general", context=context("u1", "c1")))
    assert "mcp__mock__echo" in names(manager.get_function_definitions_for_agent("general", context=context("u2", "c2")))

    await manager.disconnect_all_mcp_servers()


@pytest.mark.asyncio
async def test_registry_only_rejects_adhoc_command(monkeypatch):
    manager = make_manager(monkeypatch)
    manager.set_mcp_registry(registry())

    with pytest.raises(PermissionError):
        await manager.connect_mcp_server(
            "mock",
            context=context("u1", "c1"),
            command=sys.executable,
            args=[str(FIXTURE)],
        )


@pytest.mark.asyncio
async def test_meta_tools_respect_mcp_enabled_kill_switch(monkeypatch):
    manager = make_manager(monkeypatch)
    manager._mcp_enabled = False
    manager.register_mcp_meta_tools(registry())
    assert "connect_mcp" not in manager._tools

    manager._mcp_enabled = True
    manager.register_mcp_meta_tools(registry())
    assert {"connect_mcp", "list_mcp_servers", "disconnect_mcp_server"} <= set(manager._tools)
