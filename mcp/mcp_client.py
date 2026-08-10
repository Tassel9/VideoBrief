from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_PROTOCOL_VERSION = os.getenv("MCP_PROTOCOL_VERSION", "2025-11-25")
SUPPORTED_PROTOCOL_VERSIONS = {DEFAULT_PROTOCOL_VERSION, "2025-11-25"}
DEFAULT_EMPTY_INPUT_SCHEMA = {"type": "object", "additionalProperties": False}


def _strip_surrounding_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1].strip()
    return value


def _is_path_like(command: str) -> bool:
    return any(sep and sep in command for sep in (os.sep, os.altsep)) or "/" in command or "\\" in command


def _windows_pathext_candidates(command: str, env: Dict[str, str]) -> List[str]:
    if Path(command).suffix:
        return []
    pathext = env.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
    return [f"{command}{ext}" for ext in pathext.split(";") if ext]


def resolve_stdio_command(command: str, env: Optional[Dict[str, str]] = None) -> str:
    """Resolve a stdio command to an executable path without invoking a shell."""
    env = env or os.environ
    command = _strip_surrounding_quotes(command)
    if not command:
        raise MCPProtocolError("stdio command is empty")

    if os.name == "nt":
        if _is_path_like(command):
            for candidate in _windows_pathext_candidates(command, env):
                if Path(candidate).is_file():
                    return candidate
        resolved = shutil.which(command, path=env.get("PATH"))
        if resolved:
            for candidate in _windows_pathext_candidates(resolved, env):
                if Path(candidate).is_file():
                    return candidate
            return resolved
    else:
        resolved = shutil.which(command, path=env.get("PATH"))
        if resolved:
            return resolved

    if Path(command).is_file():
        return command
    raise MCPProtocolError(f"stdio command not found: {command}")


@dataclass
class MCPToolDef:
    name: str
    description: str = ""
    input_schema: Dict[str, Any] = field(default_factory=dict)
    output_schema: Optional[Dict[str, Any]] = None
    annotations: Dict[str, Any] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class MCPToolCallResult:
    content: List[Dict[str, Any]]
    structured_content: Optional[Any] = None
    is_error: bool = False
    raw: Dict[str, Any] = field(default_factory=dict)


class MCPProtocolError(RuntimeError):
    pass


class StdioTransport:
    """Newline-delimited JSON-RPC transport for MCP stdio servers."""

    def __init__(
        self,
        command: str,
        args: Optional[List[str]] = None,
        env: Optional[Dict[str, str]] = None,
        *,
        name: str = "",
    ):
        self.command = command
        self.args = args or []
        self.env = env or {}
        self.name = name or command
        self.process: Optional[asyncio.subprocess.Process] = None
        self._stderr_task: Optional[asyncio.Task] = None
        self._stderr_tail: List[str] = []

    async def start(self) -> None:
        merged_env = dict(os.environ)
        merged_env.update(self.env)
        executable = resolve_stdio_command(self.command, merged_env)
        try:
            self.process = await asyncio.create_subprocess_exec(
                executable,
                *self.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=merged_env,
            )
        except NotImplementedError:
            # Windows: uvicorn --reload 模式下 event loop 可能不支持子进程
            # （WindowsSelectorEventLoopPolicy），此时回退到线程池 subprocess.Popen。
            if os.name != "nt":
                raise
            self.process = await self._start_fallback(executable, merged_env)
        except OSError as exc:
            raise MCPProtocolError(f"failed to start stdio command {self.command!r}: {exc}") from exc
        self._stderr_task = asyncio.create_task(self._read_stderr())

    async def _start_fallback(self, executable: str, merged_env: dict) -> "asyncio.subprocess.Process":
        """在线程池中用 subprocess.Popen 启动进程并包装为 asyncio 兼容接口。"""
        import subprocess
        loop = asyncio.get_running_loop()

        def _popen() -> subprocess.Popen:
            return subprocess.Popen(
                [executable] + list(self.args),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=merged_env,
            )

        popen = await loop.run_in_executor(None, _popen)

        # 用 asyncio 的 connect_read_pipe / connect_write_pipe 包装 stdio
        stdin_proto = _WriteProto()
        await loop.connect_write_pipe(lambda: stdin_proto, os.fdopen(popen.stdin.fileno(), "wb", buffering=0))  # type: ignore[arg-type]

        stdout_proto = _ReadProto()
        stdout_transport, _ = await loop.connect_read_pipe(lambda: stdout_proto, os.fdopen(popen.stdout.fileno(), "rb", buffering=0))  # type: ignore[arg-type]

        stderr_proto = _ReadProto()
        stderr_transport, _ = await loop.connect_read_pipe(lambda: stderr_proto, os.fdopen(popen.stderr.fileno(), "rb", buffering=0))  # type: ignore[arg-type]

        # 构造兼容 asyncio.subprocess.Process 接口的对象
        proc = _FallbackProcess(popen, stdin_proto, stdout_proto, stdout_transport, stderr_proto, stderr_transport)
        return proc  # type: ignore[return-value]

    async def send(self, message: Dict[str, Any]) -> None:
        if self.process is None or self.process.stdin is None:
            raise MCPProtocolError("stdio transport is not started")
        payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
        self.process.stdin.write(payload.encode("utf-8"))
        await self.process.stdin.drain()

    async def receive_line(self) -> Optional[Dict[str, Any]]:
        if self.process is None or self.process.stdout is None:
            raise MCPProtocolError("stdio transport is not started")
        line = await self.process.stdout.readline()
        if not line:
            return None
        try:
            return json.loads(line.decode("utf-8"))
        except Exception as exc:
            text = line.decode("utf-8", errors="replace").strip()
            raise MCPProtocolError(f"invalid JSON-RPC message on stdout: {text}") from exc

    async def _read_stderr(self) -> None:
        if self.process is None or self.process.stderr is None:
            return
        while True:
            line = await self.process.stderr.readline()
            if not line:
                return
            text = line.decode("utf-8", errors="replace").rstrip()
            self._stderr_tail.append(text)
            self._stderr_tail = self._stderr_tail[-20:]
            logger.info("mcp.stderr server=%s %s", self.name, text)

    def stderr_tail(self, *, max_chars: int = 2000) -> str:
        text = "\n".join(self._stderr_tail).strip()
        if len(text) <= max_chars:
            return text
        return text[-max_chars:]

    async def close(self, *, timeout: float = 5.0) -> None:
        proc = self.process
        if proc is None:
            return
        if proc.stdin is not None:
            try:
                proc.stdin.close()
                await proc.stdin.wait_closed()
            except Exception:
                pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        if self._stderr_task:
            self._stderr_task.cancel()
            try:
                await self._stderr_task
            except asyncio.CancelledError:
                pass
        self.process = None


NotificationCallback = Callable[[str, Optional[Dict[str, Any]]], Optional[Awaitable[None]]]


class DocFlowMCPClient:
    """Small MCP client for DocFlow dynamic tool connections."""

    def __init__(
        self,
        *,
        transport: StdioTransport,
        protocol_version: str = DEFAULT_PROTOCOL_VERSION,
        request_timeout_s: float = 30.0,
        on_notification: Optional[NotificationCallback] = None,
    ):
        self.transport = transport
        self.protocol_version = protocol_version
        self.request_timeout_s = request_timeout_s
        self.on_notification = on_notification
        self.server_info: Dict[str, Any] = {}
        self.capabilities: Dict[str, Any] = {}
        self.instructions: str = ""
        self.tools: List[MCPToolDef] = []
        self.connected_at: float = 0.0
        self.last_used_at: float = 0.0
        self._next_id = 1
        self._pending: Dict[int, asyncio.Future] = {}
        self._receive_task: Optional[asyncio.Task] = None

    async def connect(self) -> None:
        await self.transport.start()
        self._receive_task = asyncio.create_task(self._receive_loop())
        init_result = await self.request(
            "initialize",
            {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "DocFlow", "version": "2.1.0"},
            },
        )
        negotiated = str(init_result.get("protocolVersion") or self.protocol_version)
        if negotiated not in SUPPORTED_PROTOCOL_VERSIONS:
            await self.disconnect()
            raise MCPProtocolError(f"unsupported MCP protocol version: {negotiated}")
        self.protocol_version = negotiated
        self.server_info = dict(init_result.get("serverInfo") or {})
        self.capabilities = dict(init_result.get("capabilities") or {})
        self.instructions = str(init_result.get("instructions") or "")
        await self.notify("notifications/initialized")
        self.tools = await self.list_tools()
        now = time.time()
        self.connected_at = now
        self.last_used_at = now

    async def request(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        request_id = self._next_id
        self._next_id += 1
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        self._pending[request_id] = future
        message: Dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        await self.transport.send(message)
        try:
            response = await asyncio.wait_for(future, timeout=self.request_timeout_s)
        except asyncio.TimeoutError as exc:
            try:
                await self.notify(
                    "notifications/cancelled",
                    {"requestId": request_id, "reason": f"{method} timed out"},
                )
            except Exception:
                pass
            message = f"{method} timed out after {self.request_timeout_s:.1f}s"
            stderr_tail = self._transport_stderr_tail()
            if stderr_tail:
                message = f"{message}; stderr: {stderr_tail}"
            raise asyncio.TimeoutError(message) from exc
        finally:
            self._pending.pop(request_id, None)
        if "error" in response:
            raise MCPProtocolError(f"{method} failed: {response['error']}")
        result = response.get("result")
        return result if isinstance(result, dict) else {}

    async def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        message: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        await self.transport.send(message)

    async def _receive_loop(self) -> None:
        try:
            while True:
                message = await self.transport.receive_line()
                if message is None:
                    error = "MCP server stdout closed"
                    stderr_tail = self._transport_stderr_tail()
                    if stderr_tail:
                        error = f"{error}; stderr: {stderr_tail}"
                    self._fail_pending(MCPProtocolError(error))
                    return
                if "id" in message and ("result" in message or "error" in message):
                    future = self._pending.get(message["id"])
                    if future is not None and not future.done():
                        future.set_result(message)
                    continue
                method = message.get("method")
                if isinstance(method, str):
                    await self._handle_notification(method, message.get("params"))
        except Exception as exc:
            self._fail_pending(exc)

    async def _handle_notification(self, method: str, params: Any) -> None:
        if self.on_notification is None:
            return
        maybe = self.on_notification(method, params if isinstance(params, dict) else None)
        if inspect.isawaitable(maybe):
            await maybe

    def _fail_pending(self, exc: Exception) -> None:
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(exc)
        self._pending.clear()

    def _transport_stderr_tail(self) -> str:
        tail = getattr(self.transport, "stderr_tail", None)
        if callable(tail):
            try:
                return str(tail()).strip()
            except Exception:
                return ""
        return ""

    async def list_tools(self) -> List[MCPToolDef]:
        tools: List[MCPToolDef] = []
        cursor: Optional[str] = None
        while True:
            params = {"cursor": cursor} if cursor else {}
            result = await self.request("tools/list", params)
            for raw_tool in result.get("tools") or []:
                if not isinstance(raw_tool, dict):
                    continue
                schema = raw_tool.get("inputSchema")
                if not isinstance(schema, dict):
                    schema = dict(DEFAULT_EMPTY_INPUT_SCHEMA)
                tools.append(MCPToolDef(
                    name=str(raw_tool.get("name") or ""),
                    description=str(raw_tool.get("description") or ""),
                    input_schema=schema,
                    output_schema=raw_tool.get("outputSchema") if isinstance(raw_tool.get("outputSchema"), dict) else None,
                    annotations=raw_tool.get("annotations") if isinstance(raw_tool.get("annotations"), dict) else {},
                    raw=dict(raw_tool),
                ))
            cursor = result.get("nextCursor")
            if not cursor:
                break
        self.tools = tools
        return tools

    async def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> MCPToolCallResult:
        self.last_used_at = time.time()
        result = await self.request("tools/call", {"name": tool_name, "arguments": arguments or {}})
        content = result.get("content") if isinstance(result.get("content"), list) else []
        return MCPToolCallResult(
            content=[item for item in content if isinstance(item, dict)],
            structured_content=result.get("structuredContent"),
            is_error=bool(result.get("isError", False)),
            raw=dict(result),
        )

    async def disconnect(self) -> None:
        if self._receive_task:
            self._receive_task.cancel()
            try:
                await self._receive_task
            except asyncio.CancelledError:
                pass
            self._receive_task = None
        self._fail_pending(MCPProtocolError("MCP client disconnected"))
        await self.transport.close()


# ── Windows fallback helpers（当 event loop 不支持 create_subprocess_exec 时）─

class _ReadProto(asyncio.Protocol):
    """收集读取到的数据到 bytes buffer。"""

    def __init__(self) -> None:
        self.buffer = bytearray()
        self._data_events: list[asyncio.Event] = []
        self._closed = False

    def data_received(self, data: bytes) -> None:
        self.buffer.extend(data)
        # 唤醒等待者
        for ev in self._data_events:
            if not ev.is_set():
                ev.set()
        self._data_events = [ev for ev in self._data_events if not ev.is_set()]

    def connection_lost(self, exc: Optional[Exception]) -> None:
        self._closed = True
        for ev in self._data_events:
            if not ev.is_set():
                ev.set()


class _WriteProto(asyncio.Protocol):
    """收集写入 transport 引用。"""

    def __init__(self) -> None:
        self.transport: Optional[asyncio.WriteTransport] = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]


class _FallbackProcess:
    """模拟 asyncio.subprocess.Process 的最小接口，供 StdioTransport 使用。"""

    def __init__(
        self,
        popen: "subprocess.Popen[bytes]",
        stdin_proto: _WriteProto,
        stdout_proto: _ReadProto,
        stdout_transport: asyncio.ReadTransport,
        stderr_proto: _ReadProto,
        stderr_transport: asyncio.ReadTransport,
    ) -> None:
        import subprocess
        self._popen: subprocess.Popen[bytes] = popen
        self._stdin_proto = stdin_proto
        self._stdout_proto = stdout_proto
        self._stdout_transport = stdout_transport
        self._stderr_proto = stderr_proto
        self._stderr_transport = stderr_transport
        self.pid: int = popen.pid
        self.returncode: Optional[int] = None

    @property
    def stdin(self) -> Optional[asyncio.WriteTransport]:
        return self._stdin_proto.transport

    @property
    def stdout(self) -> Optional["_FallbackStreamReader"]:
        return _FallbackStreamReader(self._stdout_proto, self._stdout_transport)

    @property
    def stderr(self) -> Optional["_FallbackStreamReader"]:
        return _FallbackStreamReader(self._stderr_proto, self._stderr_transport)


class _FallbackStreamReader:
    """为 _ReadProto buffer 提供类似 StreamReader 的 readline 接口。"""

    def __init__(self, proto: _ReadProto, transport: asyncio.ReadTransport) -> None:
        self._proto = proto
        self._transport = transport
        self._pos = 0

    async def readline(self) -> bytes:
        while True:
            buf = self._proto.buffer
            # 在 buffer 中查找换行
            for i in range(self._pos, len(buf)):
                if buf[i] == 10:  # \n
                    line = bytes(buf[self._pos : i + 1])
                    self._pos = i + 1
                    return line
            # 没有完整行，等待更多数据
            if self._proto._closed and self._pos >= len(buf):
                remaining = bytes(buf[self._pos:])
                self._pos = len(buf)
                return remaining
            ev = asyncio.Event()
            self._proto._data_events.append(ev)
            await ev.wait()
