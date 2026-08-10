from __future__ import annotations

import socket
import socketserver
import threading
import time
from typing import Any


class RedisStubState:
    def __init__(self) -> None:
        self.lock = threading.Condition()
        self.kv: dict[str, str] = {}
        self.lists: dict[str, list[str]] = {}
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self.next_stream_id = 1

    def xadd(self, stream: str, fields: dict[str, str]) -> str:
        with self.lock:
            message_id = f"{int(time.time() * 1000)}-{self.next_stream_id}"
            self.next_stream_id += 1
            self.streams.setdefault(stream, []).append((message_id, fields))
            self.lock.notify_all()
            return message_id


STATE = RedisStubState()


def encode(value: Any) -> bytes:
    if value is None:
        return b"$-1\r\n"
    if isinstance(value, Exception):
        return f"-{value}\r\n".encode("utf-8")
    if isinstance(value, bool):
        return b":1\r\n" if value else b":0\r\n"
    if isinstance(value, int):
        return f":{value}\r\n".encode("utf-8")
    if isinstance(value, (list, tuple)):
        return b"*" + str(len(value)).encode("ascii") + b"\r\n" + b"".join(encode(item) for item in value)
    text = str(value).encode("utf-8")
    return b"$" + str(len(text)).encode("ascii") + b"\r\n" + text + b"\r\n"


class RedisStubHandler(socketserver.BaseRequestHandler):
    def setup(self) -> None:
        self.file = self.request.makefile("rb")

    def handle(self) -> None:
        while True:
            try:
                command = self._read_command()
                if command is None:
                    return
                response = self._dispatch(command)
                self.request.sendall(encode(response))
            except (ConnectionError, OSError, ValueError):
                return

    def _readline(self) -> bytes:
        line = self.file.readline()
        if not line:
            raise ConnectionError("client disconnected")
        return line.rstrip(b"\r\n")

    def _read_command(self) -> list[str] | None:
        line = self._readline()
        if not line:
            return None
        if line.startswith(b"*"):
            count = int(line[1:])
            parts: list[str] = []
            for _ in range(count):
                length_line = self._readline()
                if not length_line.startswith(b"$"):
                    raise ValueError("invalid bulk string")
                length = int(length_line[1:])
                data = self.file.read(length)
                self.file.read(2)
                parts.append(data.decode("utf-8"))
            return parts
        return line.decode("utf-8").split()

    def _dispatch(self, parts: list[str]) -> Any:
        if not parts:
            return "OK"
        name = parts[0].upper()
        args = parts[1:]

        if name in {"PING", "AUTH", "SELECT"}:
            return "PONG" if name == "PING" else "OK"
        if name == "CLIENT":
            return "OK"
        if name == "HELLO":
            return ["server", "redis", "version", "7.0.0", "proto", 2, "id", 1, "mode", "standalone", "role", "master"]
        if name == "COMMAND":
            return []
        if name == "GET":
            return STATE.kv.get(args[0], None)
        if name == "SET":
            STATE.kv[args[0]] = args[1] if len(args) > 1 else ""
            return "OK"
        if name == "SETEX":
            STATE.kv[args[0]] = args[2] if len(args) > 2 else ""
            return "OK"
        if name == "DEL":
            removed = 0
            for key in args:
                removed += int(STATE.kv.pop(key, None) is not None)
                removed += int(STATE.lists.pop(key, None) is not None)
                removed += int(STATE.streams.pop(key, None) is not None)
            return removed
        if name == "EXPIRE":
            return 1
        if name == "LPUSH":
            values = args[1:]
            current = STATE.lists.setdefault(args[0], [])
            current[0:0] = values
            return len(current)
        if name == "LLEN":
            return len(STATE.lists.get(args[0], []))
        if name == "LRANGE":
            key, start_s, stop_s = args[0], args[1], args[2]
            values = STATE.lists.get(key, [])
            start, stop = int(start_s), int(stop_s)
            if stop == -1:
                return values[start:]
            return values[start : stop + 1]
        if name == "XGROUP":
            return "OK"
        if name == "XADD":
            stream = args[0]
            field_start = 2 if len(args) > 1 and args[1] == "*" else 1
            fields = {args[i]: args[i + 1] for i in range(field_start, len(args) - 1, 2)}
            return STATE.xadd(stream, fields)
        if name == "XACK":
            return max(0, len(args) - 2)
        if name == "XREADGROUP":
            return self._xreadgroup(args)
        return "OK"

    def _xreadgroup(self, args: list[str]) -> Any:
        block_ms = 1000
        if "BLOCK" in [arg.upper() for arg in args]:
            idx = [arg.upper() for arg in args].index("BLOCK")
            block_ms = int(args[idx + 1])
        streams_idx = [arg.upper() for arg in args].index("STREAMS")
        stream_names = args[streams_idx + 1 : streams_idx + 2]
        deadline = time.time() + (block_ms / 1000.0)
        with STATE.lock:
            while True:
                for stream in stream_names:
                    entries = STATE.streams.get(stream, [])
                    if entries:
                        message_id, fields = entries.pop(0)
                        flat_fields: list[str] = []
                        for key, value in fields.items():
                            flat_fields.extend([key, value])
                        return [[stream, [[message_id, flat_fields]]]]
                remaining = deadline - time.time()
                if remaining <= 0:
                    return None
                STATE.lock.wait(timeout=remaining)


class ThreadingRedisStub(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


def main() -> None:
    with ThreadingRedisStub(("127.0.0.1", 6379), RedisStubHandler) as server:
        print("Local Redis stub listening on 127.0.0.1:6379", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
