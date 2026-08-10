from __future__ import annotations

import json
import asyncio
import os
import sys
from pathlib import Path

import pytest

from mcp.mcp_client import DocFlowMCPClient, StdioTransport, resolve_stdio_command


FIXTURE = Path(__file__).parent / "fixtures" / "mock_mcp_server.py"


def test_resolve_stdio_command_keeps_exact_executable():
    assert Path(resolve_stdio_command(sys.executable)).exists()


@pytest.mark.skipif(os.name != "nt", reason="PATHEXT resolution is Windows-specific")
def test_resolve_stdio_command_uses_pathext_on_windows(tmp_path, monkeypatch):
    fake_cmd = tmp_path / "fake-npx.CMD"
    fake_cmd.write_text("@echo off\r\n", encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")

    assert resolve_stdio_command("fake-npx") == str(fake_cmd)


@pytest.mark.asyncio
async def test_stdio_client_uses_newline_jsonrpc_and_paginates_tools():
    client = DocFlowMCPClient(
        transport=StdioTransport(sys.executable, [str(FIXTURE)], name="mock"),
        request_timeout_s=5.0,
    )

    await client.connect()
    try:
        assert client.protocol_version == "2025-11-25"
        assert [tool.name for tool in client.tools] == ["echo", "write_note"]

        result = await client.call_tool("echo", {"text": "hello"})
        assert result.structured_content == {"echo": "hello"}
        assert result.content[0]["text"] == "hello"
        assert result.is_error is False
    finally:
        await client.disconnect()


class CaptureTransport:
    def __init__(self):
        self.sent = []
        self._delivered = 0

    async def start(self):
        return None

    async def send(self, message):
        self.sent.append(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")

    async def receive_line(self):
        while self._delivered >= len(self.sent):
            await asyncio.sleep(0)
        sent = json.loads(self.sent[self._delivered])
        self._delivered += 1
        if sent.get("method") == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": sent["id"],
                "result": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {"tools": {"listChanged": True}},
                    "serverInfo": {"name": "capture"},
                },
            }
        if sent.get("method") == "tools/list":
            return {"jsonrpc": "2.0", "id": sent["id"], "result": {"tools": []}}
        return await self.receive_line()

    async def close(self, timeout=5.0):
        return None


@pytest.mark.asyncio
async def test_stdio_messages_do_not_use_content_length():
    transport = CaptureTransport()
    client = DocFlowMCPClient(transport=transport, request_timeout_s=5.0)

    await client.connect()
    await client.disconnect()

    assert transport.sent
    assert all(item.endswith("\n") for item in transport.sent)
    assert all("Content-Length" not in item for item in transport.sent)
