"""Tiny OpenAI-compatible server used only by the Docker SAG smoke test."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 - stdlib callback name
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        if self.path.endswith("/embeddings"):
            values = payload.get("input") or [""]
            if isinstance(values, str):
                values = [values]
            body = {
                "object": "list",
                "model": payload.get("model") or "smoke-embedding",
                "data": [
                    {"object": "embedding", "index": index, "embedding": [0.001] * 384}
                    for index, _ in enumerate(values)
                ],
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            }
            self._json(200, body)
            return
        if self.path.endswith("/chat/completions"):
            self._json(
                200,
                {
                    "id": "chatcmpl-smoke",
                    "object": "chat.completion",
                    "model": payload.get("model") or "smoke-chat",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "[]"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            )
            return
        self._json(404, {"error": "not found"})

    def log_message(self, *_args) -> None:
        return

    def _json(self, status: int, payload: dict) -> None:
        encoded = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
