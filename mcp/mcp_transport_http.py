from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, Optional

import httpx

logger = logging.getLogger(__name__)


@dataclass
class StreamableHTTPResponse:
    message: Dict[str, Any]
    session_id: Optional[str] = None
    content_type: str = ""
    sse_messages: list[Dict[str, Any]] = field(default_factory=list)


class StreamableHTTPTransport:
    """MCP 2025-11-25 Streamable HTTP transport.

    This class is intentionally transport-only. The JSON-RPC client can build
    on it later, while tests can verify the current protocol headers and
    session handling without starting a remote server.
    """

    def __init__(
        self,
        endpoint: str,
        *,
        protocol_version: str = "2025-11-25",
        headers: Optional[Dict[str, str]] = None,
        timeout_s: float = 30.0,
    ):
        self.endpoint = endpoint
        self.protocol_version = protocol_version
        self.headers = dict(headers or {})
        self.timeout_s = timeout_s
        self.session_id: Optional[str] = None

    def request_headers(self, *, accept_sse: bool = True) -> Dict[str, str]:
        accept = "application/json, text/event-stream" if accept_sse else "application/json"
        headers = {
            "Accept": accept,
            "Content-Type": "application/json",
            "MCP-Protocol-Version": self.protocol_version,
            **self.headers,
        }
        if self.session_id:
            headers["MCP-Session-Id"] = self.session_id
        return headers

    async def post_jsonrpc(self, message: Dict[str, Any]) -> StreamableHTTPResponse:
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            response = await client.post(
                self.endpoint,
                headers=self.request_headers(accept_sse=True),
                json=message,
            )
            if response.headers.get("MCP-Session-Id"):
                self.session_id = response.headers["MCP-Session-Id"]
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "")
            if "text/event-stream" in content_type:
                messages = _parse_sse_messages(response.text)
                final = messages[-1] if messages else {}
                return StreamableHTTPResponse(
                    message=final,
                    session_id=self.session_id,
                    content_type=content_type,
                    sse_messages=messages,
                )
            return StreamableHTTPResponse(
                message=response.json() if response.content else {},
                session_id=self.session_id,
                content_type=content_type,
            )

    async def post_jsonrpc_response(
        self,
        request_id: Any,
        *,
        result: Optional[Any] = None,
        error: Optional[Dict[str, Any]] = None,
    ) -> StreamableHTTPResponse:
        message: Dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result if result is not None else {}
        return await self.post_jsonrpc(message)

    async def open_server_stream(self) -> AsyncIterator[Dict[str, Any]]:
        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream(
                "GET",
                self.endpoint,
                headers={
                    "Accept": "text/event-stream",
                    "MCP-Protocol-Version": self.protocol_version,
                    **({"MCP-Session-Id": self.session_id} if self.session_id else {}),
                    **self.headers,
                },
            ) as response:
                response.raise_for_status()
                async for message in _aiter_sse_messages(response):
                    yield message


def _parse_sse_messages(text: str) -> list[Dict[str, Any]]:
    messages: list[Dict[str, Any]] = []
    data_lines: list[str] = []
    for line in text.splitlines():
        if not line:
            if data_lines:
                data = "\n".join(data_lines)
                try:
                    messages.append(json.loads(data))
                except json.JSONDecodeError:
                    logger.warning("Invalid MCP SSE data ignored: %s", data[:200])
                data_lines = []
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    if data_lines:
        data = "\n".join(data_lines)
        try:
            messages.append(json.loads(data))
        except json.JSONDecodeError:
            logger.warning("Invalid MCP SSE data ignored: %s", data[:200])
    return messages


async def _aiter_sse_messages(response: httpx.Response) -> AsyncIterator[Dict[str, Any]]:
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if not line:
            if data_lines:
                data = "\n".join(data_lines)
                try:
                    yield json.loads(data)
                except json.JSONDecodeError:
                    logger.warning("Invalid MCP SSE data ignored: %s", data[:200])
                data_lines = []
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
