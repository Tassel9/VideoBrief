# mcp/error_codes.py — 统一错误码体系（R-TIS02）
"""Unified error codes for DocFlow tool invocations."""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict


class ErrorCode(Enum):
    # ── 参数类 ──
    MISSING_REQUIRED_PARAM = "MISSING_REQUIRED_PARAM"
    INVALID_PARAM_TYPE = "INVALID_PARAM_TYPE"
    INVALID_PARAM_VALUE = "INVALID_PARAM_VALUE"

    # ── 资源类 ──
    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"
    RESOURCE_ALREADY_EXISTS = "RESOURCE_ALREADY_EXISTS"

    # ── 权限类 ──
    PERMISSION_DENIED = "PERMISSION_DENIED"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"

    # ── 系统类 ──
    TIMEOUT = "TIMEOUT"
    CIRCUIT_OPEN = "CIRCUIT_OPEN"
    RATE_LIMITED = "RATE_LIMITED"
    INTERNAL_ERROR = "INTERNAL_ERROR"

    # ── 数据类 ──
    CONTENT_TRUNCATED = "CONTENT_TRUNCATED"
    EMPTY_RESULT = "EMPTY_RESULT"


@dataclass
class ErrorInfo:
    """Structured error information for tool call results."""

    type: ErrorCode
    message: str
    retryable: bool = False
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type.value,
            "message": self.message,
            "retryable": self.retryable,
            "details": self.details,
        }
