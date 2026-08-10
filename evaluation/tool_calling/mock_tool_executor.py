from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from .failure_injector import FailureInjector


@dataclass(frozen=True)
class MockToolSpec:
    name: str
    input_schema: Mapping[str, Any]
    result: Any
    latency_ms: float = 1.0


@dataclass(frozen=True)
class MockToolResult:
    tool: str
    attempt: int
    status: str
    result: Any = None
    error_type: str = ""
    error: str = ""
    latency_ms: float = 0.0

    @property
    def success(self) -> bool:
        return self.status == "success"


class MockToolExecutor:
    """Fixture-backed executor used to isolate model/tool-use behavior from infrastructure."""

    def __init__(
        self,
        registry: Mapping[str, MockToolSpec],
        *,
        failure_injector: Optional[FailureInjector] = None,
    ) -> None:
        self.registry = dict(registry)
        self.failure_injector = failure_injector or FailureInjector()
        self._attempts: dict[str, int] = {}

    async def execute(self, tool: str, arguments: Mapping[str, Any]) -> MockToolResult:
        attempt = self._attempts.get(tool, 0) + 1
        self._attempts[tool] = attempt
        injected = self.failure_injector.before_execute(tool, attempt)
        if injected is not None:
            return MockToolResult(
                tool=tool,
                attempt=attempt,
                status=injected.status,
                result=injected.result,
                error_type=injected.error_type,
                error=injected.message,
                latency_ms=1.0,
            )
        spec = self.registry.get(tool)
        if spec is None:
            return MockToolResult(
                tool=tool,
                attempt=attempt,
                status="error",
                error_type="unknown_tool",
                error=f"mock registry does not contain tool: {tool}",
            )
        return MockToolResult(
            tool=tool,
            attempt=attempt,
            status="success",
            result=spec.result,
            latency_ms=spec.latency_ms,
        )


def load_tool_registry(path: str | Path) -> tuple[dict[str, MockToolSpec], dict[str, Any]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    specs: dict[str, MockToolSpec] = {}
    for name, item in dict(raw.get("tools") or {}).items():
        specs[str(name)] = MockToolSpec(
            name=str(name),
            input_schema=dict(item.get("input_schema") or {}),
            result=item.get("mock_result"),
            latency_ms=float(item.get("mock_latency_ms") or 1.0),
        )
    if not specs:
        raise ValueError(f"tool registry contains no tools: {path}")
    return specs, dict(raw.get("metadata") or {})
