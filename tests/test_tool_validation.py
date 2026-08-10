"""Unit tests for ParamValidationResult and _validate_params_soft (R-TRS03)."""
import pytest
from unittest.mock import AsyncMock
from mcp.tool_manager import MCPToolManager, Tool, ParamValidationResult


def _make_manager():
    return MCPToolManager(api_key="test_key", base_url="http://localhost:8000")


def _make_tool(required=None, properties=None, allow_extra=False):
    return Tool(
        name="test_tool",
        description="test",
        handler=AsyncMock(return_value={"ok": True}),
        schema={
            "type": "object",
            "properties": properties or {},
            "required": required or [],
            "additionalProperties": allow_extra,
        },
    )


# ── ParamValidationResult ────────────────────────────────────────────────────

def test_validation_valid():
    mgr = _make_manager()
    tool = _make_tool(required=["query"], properties={"query": {"type": "string"}})
    result = mgr._validate_params_soft(tool, {"query": "hello"})
    assert result.valid
    assert result.missing == []


def test_validation_missing_required():
    mgr = _make_manager()
    tool = _make_tool(required=["query", "doc_id"], properties={
        "query": {"type": "string"},
        "doc_id": {"type": "string"},
    })
    result = mgr._validate_params_soft(tool, {"query": "hello"})
    assert not result.valid
    assert "doc_id" in result.missing


def test_validation_type_error():
    mgr = _make_manager()
    tool = _make_tool(required=["count"], properties={"count": {"type": "integer"}})
    result = mgr._validate_params_soft(tool, {"count": "not_a_number"})
    assert not result.valid
    assert len(result.type_errors) > 0


def test_validation_extra_params():
    mgr = _make_manager()
    tool = _make_tool(
        required=["query"],
        properties={"query": {"type": "string"}},
        allow_extra=False,
    )
    result = mgr._validate_params_soft(tool, {"query": "hi", "extra_field": "bad"})
    assert not result.valid
    assert "extra_field" in result.extra_params


def test_validation_allow_extra():
    mgr = _make_manager()
    tool = _make_tool(
        required=["query"],
        properties={"query": {"type": "string"}},
        allow_extra=True,
    )
    result = mgr._validate_params_soft(tool, {"query": "hi", "extra_field": "ok"})
    assert result.valid
    assert result.extra_params == []
