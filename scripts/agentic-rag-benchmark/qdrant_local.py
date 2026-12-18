"""Lightweight Qdrant REST API server for local reproducible benchmarking.

Implements the exact Qdrant HTTP endpoints used by both:
  - com.example.server.service.QdrantVectorStore (/collections/{c}, /points, /points/query, /points/delete)
  - com.example.server.service.rag.impl.QdrantVectorStoreService (/collections/{c}, /points, /points/search, /points/delete)

Also provides POST /_fault {"mode": "normal" | "blackhole" | "error500", "delay_s": 12}
so Module 4A can exercise QdrantVectorStore's real OkHttp read-timeout and error fallback paths.
"""

from __future__ import annotations

import argparse
import json
import math
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


def cosine_sim(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def matches_filter(payload: dict, flt: dict | None) -> bool:
    if not flt:
        return True
    for cond in flt.get("must", []):
        key = cond.get("key")
        match = cond.get("match", {})
        if "value" in match:
            if payload.get(key) != match["value"]:
                return False
    return True


class QdrantStore:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.collections: dict[str, dict] = {}
        self.fault_mode: str = "normal"
        self.blackhole_delay_s: float = 12.0

    def get_collection(self, name: str) -> dict | None:
        with self.lock:
            col = self.collections.get(name)
            if col is None:
                return None
            return {
                "status": "ok",
                "result": {
                    "status": "green",
                    "points_count": len(col["points"]),
                    "config": {
                        "params": {
                            "vectors": {
                                "size": col["size"],
                                "distance": col["distance"],
                            }
                        }
                    },
                },
            }

    def create_collection(self, name: str, size: int, distance: str = "Cosine") -> None:
        with self.lock:
            self.collections[name] = {
                "size": size,
                "distance": distance,
                "points": {},
            }

    def upsert(self, name: str, points: list[dict]) -> bool:
        with self.lock:
            col = self.collections.get(name)
            if col is None:
                return False
            for pt in points:
                col["points"][str(pt["id"])] = {
                    "id": pt["id"],
                    "vector": [float(x) for x in pt["vector"]],
                    "payload": pt.get("payload", {}),
                }
            return True

    def delete_by_filter(self, name: str, flt: dict | None) -> bool:
        with self.lock:
            col = self.collections.get(name)
            if col is None:
                return False
            to_del = [pid for pid, pt in col["points"].items() if matches_filter(pt["payload"], flt)]
            for pid in to_del:
                del col["points"][pid]
            return True

    def search(self, name: str, vec: list[float], flt: dict | None, limit: int) -> list[dict] | None:
        with self.lock:
            col = self.collections.get(name)
            if col is None:
                return None
            pts = list(col["points"].values())
        q = [float(x) for x in vec]
        scored = []
        for pt in pts:
            if not matches_filter(pt["payload"], flt):
                continue
            sc = cosine_sim(q, pt["vector"])
            scored.append({
                "id": pt["id"],
                "score": sc,
                "payload": pt["payload"],
            })
        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:limit]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=16333)
    args = parser.parse_args()

    store = QdrantStore()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *msg_args) -> None:
            pass

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _send(self, code: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _maybe_fault(self, path: str) -> bool:
            if path.startswith("/_") or path == "/healthz":
                return False
            mode = store.fault_mode
            if mode == "blackhole":
                time.sleep(store.blackhole_delay_s)
                return True
            if mode == "error500":
                self._send(500, {"status": {"error": "injected qdrant internal error"}})
                return True
            return False

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in ("/", "/healthz", "/_health"):
                self._send(200, {"status": "ok", "fault_mode": store.fault_mode})
                return
            if self._maybe_fault(path):
                return
            parts = [p for p in path.split("/") if p]
            if len(parts) == 2 and parts[0] == "collections":
                col = store.get_collection(parts[1])
                if col is None:
                    self._send(404, {"status": {"error": "Not found"}})
                else:
                    self._send(200, col)
                return
            self._send(404, {"status": {"error": "Not found"}})

        def do_PUT(self) -> None:
            path = urlparse(self.path).path
            if self._maybe_fault(path):
                return
            body = self._read_json()
            parts = [p for p in path.split("/") if p]
            if len(parts) == 2 and parts[0] == "collections":
                vec_cfg = body.get("vectors", {})
                store.create_collection(parts[1], int(vec_cfg["size"]), str(vec_cfg.get("distance", "Cosine")))
                self._send(200, {"status": "ok", "result": True})
                return
            if len(parts) == 3 and parts[0] == "collections" and parts[2] == "points":
                ok = store.upsert(parts[1], body.get("points", []))
                if not ok:
                    self._send(404, {"status": {"error": "Collection not found"}})
                else:
                    self._send(200, {"status": "ok", "result": {"status": "completed"}})
                return
            self._send(404, {"status": {"error": "Not found"}})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self._read_json()
            if path == "/_fault":
                store.fault_mode = str(body.get("mode", "normal"))
                if "delay_s" in body:
                    store.blackhole_delay_s = float(body["delay_s"])
                self._send(200, {"status": "ok", "fault_mode": store.fault_mode, "delay_s": store.blackhole_delay_s})
                return
            if self._maybe_fault(path):
                return
            parts = [p for p in path.split("/") if p]
            if len(parts) == 4 and parts[0] == "collections" and parts[2] == "points":
                col_name, action = parts[1], parts[3]
                if action == "query":
                    hits = store.search(col_name, body.get("query", []), body.get("filter"), int(body.get("limit", 10)))
                    if hits is None:
                        self._send(404, {"status": {"error": "Collection not found"}})
                    else:
                        self._send(200, {"status": "ok", "result": {"points": hits}})
                    return
                if action == "search":
                    hits = store.search(col_name, body.get("vector", []), body.get("filter"), int(body.get("limit", 10)))
                    if hits is None:
                        self._send(404, {"status": {"error": "Collection not found"}})
                    else:
                        self._send(200, {"status": "ok", "result": hits})
                    return
                if action == "delete":
                    ok = store.delete_by_filter(col_name, body.get("filter"))
                    if not ok:
                        self._send(404, {"status": {"error": "Collection not found"}})
                    else:
                        self._send(200, {"status": "ok", "result": {"status": "completed"}})
                    return
            self._send(404, {"status": {"error": "Not found"}})

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"READY http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
