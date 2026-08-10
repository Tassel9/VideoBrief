from __future__ import annotations

import json
import sys


TOOLS = [
    {
        "name": "echo",
        "description": "Echo a text value",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "write_note",
        "description": "Pretend to write a note",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        "annotations": {"destructiveHint": True},
    },
]


def send(message):
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def handle(message):
    request_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}

    if method == "initialize":
        send({
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": params.get("protocolVersion", "2025-11-25"),
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": {"name": "mock", "version": "1.0.0"},
            },
        })
        return

    if method == "notifications/initialized":
        return

    if method == "tools/list":
        cursor = params.get("cursor")
        if not cursor:
            send({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"tools": TOOLS[:1], "nextCursor": "page-2"},
            })
        else:
            send({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"tools": TOOLS[1:]},
            })
        return

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "echo":
            send({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "content": [{"type": "text", "text": args.get("text", "")}],
                    "structuredContent": {"echo": args.get("text", "")},
                    "isError": False,
                },
            })
        elif name == "write_note":
            send({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "content": [{"type": "text", "text": "written"}],
                    "isError": False,
                },
            })
        else:
            send({
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            })
        return

    send({
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": -32601, "message": f"Unknown method: {method}"},
    })


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        handle(json.loads(line))


if __name__ == "__main__":
    main()
