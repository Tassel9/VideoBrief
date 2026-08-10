"""Shared principal and registry authorization checks."""

from __future__ import annotations

from collections.abc import Iterable

from agents.coordination.errors import CoordinationAuthorizationError
from agents.coordination.types import AgentRegistration, PrincipalScope, SideEffectClass, WorkItem


def validate_agent_for_work_item(
    registration: AgentRegistration,
    work_item: WorkItem | dict,
    *,
    scope: PrincipalScope,
) -> None:
    if registration.status != "enabled" or registration.health not in {"healthy", "unknown"}:
        raise CoordinationAuthorizationError("agent is disabled or unhealthy")
    required = set(
        work_item.required_capabilities
        if isinstance(work_item, WorkItem)
        else work_item.get("required_capabilities", [])
    )
    if not required.issubset(set(registration.capabilities)):
        raise CoordinationAuthorizationError("agent capability mismatch")
    side_effect = (
        work_item.side_effect_class.value
        if isinstance(work_item, WorkItem)
        else str(work_item.get("side_effect_class", SideEffectClass.READ_ONLY.value))
    )
    permissions = set(registration.permissions)
    if side_effect != SideEffectClass.READ_ONLY.value and "write" not in permissions:
        raise CoordinationAuthorizationError("agent lacks write permission")
    tenant = work_item.tenant_id if isinstance(work_item, WorkItem) else work_item.get("tenant_id")
    user = work_item.user_id if isinstance(work_item, WorkItem) else work_item.get("user_id")
    if not scope.is_admin and (tenant != scope.tenant_id or user != scope.user_id):
        raise CoordinationAuthorizationError("agent work item scope mismatch")


def require_tools_allowed(registration: AgentRegistration, tools: Iterable[str]) -> None:
    requested = set(tools)
    if not requested.issubset(set(registration.tools)):
        raise CoordinationAuthorizationError("work packet contains tools outside agent allowlist")
