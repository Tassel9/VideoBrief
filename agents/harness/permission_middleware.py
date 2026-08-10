"""Deterministic pre-tool permission middleware."""
from __future__ import annotations

from typing import Any, Dict, Optional

from agents.permission import PermissionGate, PermissionResult


FILE_PERMISSION_TOOLS = {
    "read_document",
    "list_documents",
    "write_document",
    "edit_document",
    "export_document",
}


def create_file_permission_middleware(permission_gate: PermissionGate):
    """Create fail-closed pre-tool middleware backed by PermissionGate."""

    async def permission_middleware(
        tool_name: str,
        params: Dict[str, Any],
        request: Any = None,
        context: Optional[Dict[str, Any]] = None,
        **_: Any,
    ) -> Optional[PermissionResult]:
        if tool_name not in FILE_PERMISSION_TOOLS:
            return None

        safe_context = dict(context or {})
        if safe_context.get("approval_granted"):
            return PermissionResult(
                allowed=False,
                denied_reason="approval_granted is retired; a bound HITL ledger is required",
            )

        permission_level = str(
            safe_context.get("permission_level")
            or getattr(request, "permission_level", "default")
            or "default"
        )
        result = permission_gate.check(tool_name, params, permission_level=permission_level)
        if not result.allowed:
            return result
        if result.requires_approval:
            return PermissionResult(
                allowed=False,
                denied_reason=f"requires durable approval: {result.approval_message}",
                requires_approval=True,
                approval_message=result.approval_message,
                matched_rule=result.matched_rule,
                approval_status="pending",
            )
        return None

    return permission_middleware
