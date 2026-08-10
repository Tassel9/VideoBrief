"""Resource-level reviewer policy for human gates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from agents.hitl.types import AuthorizationError, GATE_POLICIES, GateType


@dataclass(frozen=True)
class ReviewerPrincipal:
    user_id: str
    tenant_id: str
    roles: tuple[str, ...]

    @classmethod
    def from_principal(cls, principal: object) -> "ReviewerPrincipal":
        return cls(
            user_id=str(getattr(principal, "user_id", "")),
            tenant_id=str(getattr(principal, "tenant_id", "")),
            roles=tuple(str(role).lower() for role in getattr(principal, "roles", ())),
        )


class GateAuthorizationPolicy:
    def can_view(self, principal: ReviewerPrincipal, gate: dict) -> bool:
        return principal.tenant_id == gate["tenant_id"] and (
            principal.user_id == gate["user_id"] or self._has_reviewer_role(principal.roles, gate)
        )

    def authorize_view(self, principal: ReviewerPrincipal, gate: dict) -> None:
        if not self.can_view(principal, gate):
            raise AuthorizationError("gate is not visible to this principal")

    def authorize_decision(self, principal: ReviewerPrincipal, gate: dict) -> None:
        if principal.tenant_id != gate["tenant_id"]:
            raise AuthorizationError("cross-tenant gate decision is forbidden")
        if not self._has_reviewer_role(principal.roles, gate):
            raise AuthorizationError("reviewer role is required for this gate")

    @staticmethod
    def _has_reviewer_role(roles: Iterable[str], gate: dict) -> bool:
        role_set = {str(role).lower() for role in roles}
        if "admin" in role_set:
            return True
        configured = gate.get("reviewer_policy")
        required = (
            tuple(configured.get("roles", ()))
            if isinstance(configured, dict)
            else GATE_POLICIES[GateType(gate["gate_type"])].reviewer_roles
        )
        return bool(role_set.intersection(str(role).lower() for role in required))
