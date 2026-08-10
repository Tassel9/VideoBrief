from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from agents.permission import PermissionGate
from agents.permission import PermissionResult
from agents.approval_lifecycle import ApprovalLifecycleManager
from mcp.tool_manager import MCPToolManager, Tool
from tools.file_tools import _resolve_path, write_document


def test_dockerignore_excludes_env_files():
    dockerignore = Path(__file__).resolve().parents[1] / ".dockerignore"
    lines = {
        line.strip()
        for line in dockerignore.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }

    assert ".env" in lines
    assert ".env.*" in lines
    assert "!.env.example" in lines


def test_resolve_path_rejects_prefix_collision_escape():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "output"
        root.mkdir()

        with pytest.raises(ValueError):
            _resolve_path("../output_evil/owned.txt", output_dir=str(root))


@pytest.mark.asyncio
async def test_write_document_cannot_escape_to_prefix_sibling():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "output"
        root.mkdir()
        evil = Path(tmp) / "output_evil" / "owned.txt"

        result = await write_document(
            "../output_evil/owned.txt",
            "owned",
            output_dir=str(root),
        )

        assert result["success"] is False
        assert not evil.exists()


def test_permission_gate_rejects_public_output_dir_override():
    gate = PermissionGate()

    result = gate.check(
        "write_document",
        {"path": "report.md", "content": "x", "output_dir": "C:/Windows/Temp"},
        permission_level="default",
    )

    assert result.allowed is False
    assert "输出目录" in result.denied_reason


def test_permission_gate_detects_prefix_collision_escape():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "output"
        root.mkdir()
        gate = PermissionGate(output_dir=str(root))

        result = gate.check(
            "write_document",
            {"path": "../output_evil/report.md", "content": "x"},
            permission_level="default",
        )

        assert result.requires_approval is True
        assert "输出目录外" in result.approval_message


def test_permission_gate_filters_pending_approvals_by_owner_and_tenant():
    gate = PermissionGate()
    approval_id = gate.request_approval(
        PermissionResult(
            allowed=True,
            requires_approval=True,
            approval_message="needs approval",
        ),
        tool_name="write_document",
        params={"path": "report.md", "content": "x"},
        context={"user_id": "user-a", "tenant_id": "tenant-a", "conv_id": "conv-a"},
    )

    assert gate.pending_for(user_id="user-a", tenant_id="tenant-a")
    assert gate.pending_for(user_id="user-b", tenant_id="tenant-a") == []
    assert gate.pending_for(user_id="user-a", tenant_id="tenant-b") == []
    assert gate.approve_for(approval_id, user_id="user-b", tenant_id="tenant-a") is None

    approved = gate.approve_for(approval_id, user_id="admin", tenant_id="tenant-x", is_admin=True)
    assert approved is not None
    assert approved.status == "approved"


def test_tool_manager_rejects_schema_extra_parameters_by_default():
    manager = MCPToolManager.__new__(MCPToolManager)
    tool = Tool(
        name="write_document",
        description="write",
        handler=lambda params, context: {"ok": True},
        schema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
    )

    with pytest.raises(ValueError, match="未声明参数"):
        manager._validate_params(
            tool,
            {"path": "report.md", "content": "x", "output_dir": "C:/Temp"},
        )


def test_tool_manager_can_explicitly_allow_extra_parameters():
    manager = MCPToolManager.__new__(MCPToolManager)
    tool = Tool(
        name="debug_tool",
        description="debug",
        handler=lambda params, context: {"ok": True},
        schema={
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "additionalProperties": True,
        },
    )

    manager._validate_params(tool, {"name": "x", "extra": "allowed"})


@pytest.mark.asyncio
async def test_approval_lifecycle_filters_pending_by_owner_and_tenant():
    manager = ApprovalLifecycleManager(default_timeout_seconds=999)
    record = await manager.request_approval(
        tool_name="connect_mcp",
        risk_level="high",
        params={"server_name": "mock"},
        sender_id="user-a",
        conv_id="conv-a",
        context={"user_id": "user-a", "tenant_id": "tenant-a"},
    )

    assert manager.get_pending_for(user_id="user-a", tenant_id="tenant-a")
    assert manager.get_pending_for(user_id="user-b", tenant_id="tenant-a") == []
    assert manager.get_pending_for(user_id="user-a", tenant_id="tenant-b") == []
    assert await manager.approve_for(record.approval_id, user_id="user-b", tenant_id="tenant-a") is None

    approved = await manager.approve_for(
        record.approval_id,
        user_id="admin",
        tenant_id="tenant-x",
        is_admin=True,
        decided_by="admin",
    )
    assert approved is not None
    assert approved.status == "approved"
    assert approved.decided_by == "admin"
