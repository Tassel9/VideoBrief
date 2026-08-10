# mcp/unified_output.py — 统一工具输出结构（R-TIS01）
"""Unified output structure for all DocFlow tools."""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional

from mcp.error_codes import ErrorCode, ErrorInfo


class OutputStatus(Enum):
    SUCCESS = "success"
    ERROR = "error"
    EMPTY = "empty"
    PARTIAL = "partial"


@dataclass
class OutputMeta:
    """Metadata about the tool execution result."""

    tool_name: str = ""
    latency_ms: float = 0.0
    cached: bool = False
    truncated: bool = False
    result_count: int = 0
    reranked: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tool_name": self.tool_name,
            "latency_ms": self.latency_ms,
            "cached": self.cached,
            "truncated": self.truncated,
            "result_count": self.result_count,
            "reranked": self.reranked,
        }


@dataclass
class UnifiedToolOutput:
    """Standardized output for every DocFlow tool invocation.

    All tool handlers SHOULD return data that can be wrapped into this structure.
    The MCPToolManager.call() method is responsible for wrapping raw handler
    output into UnifiedToolOutput.
    """

    status: OutputStatus
    data: Any = None
    error: Optional[ErrorInfo] = None
    meta: OutputMeta = field(default_factory=OutputMeta)

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "status": self.status.value,
            "data": self.data,
        }
        if self.error:
            result["error"] = self.error.to_dict()
        result["meta"] = self.meta.to_dict()
        return result

    @classmethod
    def of_success(cls, data: Any, **meta_kwargs) -> "UnifiedToolOutput":
        count = _result_count(data)
        return cls(
            status=OutputStatus.SUCCESS,
            data=data,
            meta=OutputMeta(result_count=count, **meta_kwargs),
        )

    @classmethod
    def of_error(cls, error_info: ErrorInfo, **meta_kwargs) -> "UnifiedToolOutput":
        return cls(
            status=OutputStatus.ERROR,
            error=error_info,
            meta=OutputMeta(**meta_kwargs),
        )

    @classmethod
    def of_empty(cls, message: str = "", **meta_kwargs) -> "UnifiedToolOutput":
        return cls(
            status=OutputStatus.EMPTY,
            data={"message": message, "items": []},
            meta=OutputMeta(result_count=0, **meta_kwargs),
        )

    @classmethod
    def of_partial(cls, data: Any, reason: str, **meta_kwargs) -> "UnifiedToolOutput":
        count = _result_count(data)
        return cls(
            status=OutputStatus.PARTIAL,
            data=data,
            error=ErrorInfo(
                type=ErrorCode.CONTENT_TRUNCATED,
                message=reason,
                retryable=False,
            ) if reason else None,
            meta=OutputMeta(truncated=True, result_count=count, **meta_kwargs),
        )


def _result_count(data: Any) -> int:
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        for key in ("files", "items", "results", "data"):
            if isinstance(data.get(key), list):
                return len(data[key])
    return 1 if data is not None else 0
