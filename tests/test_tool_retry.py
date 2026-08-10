"""Unit tests for tool retry logic (R-TRS02)."""
import asyncio
import pytest
from unittest.mock import MagicMock, AsyncMock, patch
from mcp.tool_manager import MCPToolManager, Tool, ToolResult


# ── helpers ──────────────────────────────────────────────────────────────────

def _make_tool(name: str = "test_tool", max_retries: int = 0, timeout_s: float = 30.0):
    return Tool(
        name=name,
        description="test tool",
        handler=AsyncMock(return_value={"result": "ok"}),
        schema={"type": "object", "properties": {}, "required": []},
        max_retries=max_retries,
        timeout_s=timeout_s,
    )


# ── _is_retryable_error ──────────────────────────────────────────────────────

def test_is_retryable_timeout_error():
    assert MCPToolManager._is_retryable_error(asyncio.TimeoutError())


def test_is_retryable_connection_refused_error():
    assert MCPToolManager._is_retryable_error(ConnectionRefusedError())


def test_is_retryable_connection_error():
    assert MCPToolManager._is_retryable_error(ConnectionError())


def test_is_retryable_runtime_timeout():
    assert MCPToolManager._is_retryable_error(RuntimeError("connection timeout"))


def test_is_retryable_runtime_connection():
    assert MCPToolManager._is_retryable_error(RuntimeError("remote connection refused"))


def test_is_not_retryable_value_error():
    assert not MCPToolManager._is_retryable_error(ValueError("参数错误"))


def test_is_not_retryable_permission_error():
    assert not MCPToolManager._is_retryable_error(PermissionError())


def test_is_not_retryable_generic_runtime():
    assert not MCPToolManager._is_retryable_error(RuntimeError("something else"))


# ── _retry_delay ─────────────────────────────────────────────────────────────

def test_retry_delay_increases():
    d0 = MCPToolManager._retry_delay(0)
    d1 = MCPToolManager._retry_delay(1)
    d2 = MCPToolManager._retry_delay(2)
    assert d0 >= 0.75  # base * jitter
    assert d1 >= d0
    assert d2 >= d1


def test_retry_delay_capped():
    d10 = MCPToolManager._retry_delay(10, max_delay=8.0)
    # After jitter, delay may exceed max slightly; cap should be ~max*1.25
    assert d10 <= 10.0


# ── Tool dataclass ────────────────────────────────────────────────────────────

def test_tool_default_max_retries():
    tool = Tool(name="t", description="d", handler=AsyncMock(), schema={})
    assert tool.max_retries == 1  # R-DL04: 默认从 0 改为 1，允许一次瞬时故障重试


def test_tool_custom_max_retries():
    tool = Tool(name="t", description="d", handler=AsyncMock(), schema={}, max_retries=3)
    assert tool.max_retries == 3
