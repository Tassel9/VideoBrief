"""Deterministic HITL risk scoring with last-known-good policy loading."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from agents.hitl.types import RiskAction, RiskSnapshot, canonical_hash

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RiskEvaluation:
    snapshot: RiskSnapshot
    should_interrupt: bool
    policy_valid: bool


class RiskPolicyError(ValueError):
    pass


class RiskEngine:
    SIGNALS = ("operation", "data", "scope", "uncertainty")

    def __init__(self, policy_path: str | None = None, *, mode: str | None = None):
        self.policy_path = Path(
            policy_path or os.getenv("HITL_RISK_POLICY_PATH", "config/hitl_risk_policy.yaml")
        )
        self.mode = (mode or os.getenv("HITL_RISK_MODE", "disabled")).strip().lower()
        if self.mode not in {"disabled", "shadow", "enforce"}:
            raise RiskPolicyError("HITL_RISK_MODE must be disabled, shadow, or enforce")
        self._policy: dict[str, Any] | None = None
        self._policy_hash = ""
        self.reload()

    @property
    def policy_hash(self) -> str:
        return self._policy_hash

    @property
    def policy_version(self) -> str:
        return str(self._policy.get("version", "invalid")) if self._policy else "invalid"

    def reload(self) -> bool:
        try:
            loaded = yaml.safe_load(self.policy_path.read_text(encoding="utf-8-sig"))
            policy = self._validate(loaded)
        except Exception as exc:
            logger.error("hitl risk policy rejected; retaining last-known-good: %s", exc)
            if self._policy is None and self.mode == "enforce":
                raise RiskPolicyError("no valid HITL risk policy available in enforce mode") from exc
            return False
        self._policy = policy
        self._policy_hash = canonical_hash(policy)
        return True

    @classmethod
    def _validate(cls, loaded: Any) -> dict[str, Any]:
        if not isinstance(loaded, dict):
            raise RiskPolicyError("policy root must be an object")
        version = str(loaded.get("version", "")).strip()
        weights = loaded.get("weights")
        thresholds = loaded.get("thresholds")
        if not version or not isinstance(weights, dict) or not isinstance(thresholds, dict):
            raise RiskPolicyError("version, weights and thresholds are required")
        normalized: dict[str, float] = {}
        for signal in cls.SIGNALS:
            value = float(weights.get(signal, -1))
            if value < 0:
                raise RiskPolicyError(f"weight {signal} must be non-negative")
            normalized[signal] = value
        if sum(normalized.values()) <= 0:
            raise RiskPolicyError("risk weights must have a positive sum")
        approval = float(thresholds.get("approval", -1))
        deny = float(thresholds.get("deny", -1))
        if not 0 <= approval <= deny <= 1:
            raise RiskPolicyError("thresholds must satisfy 0 <= approval <= deny <= 1")
        conservative = float(loaded.get("unknown_signal", 0.7))
        if not 0 <= conservative <= 1:
            raise RiskPolicyError("unknown_signal must be within [0,1]")
        return {
            "version": version,
            "weights": normalized,
            "thresholds": {"approval": approval, "deny": deny},
            "unknown_signal": conservative,
            "rules": loaded.get("rules", {}),
        }

    def evaluate(self, manifest: object, params: Mapping[str, Any], context: Mapping[str, Any]) -> RiskEvaluation:
        if self._policy is None:
            snapshot = RiskSnapshot(
                action=RiskAction.ALLOW,
                score=0,
                rule_id="policy_invalid",
                policy_version="unknown",
                policy_hash="",
                breakdown={},
                mode=self.mode,
                reason_code="policy_invalid",
            )
            return RiskEvaluation(snapshot, False, False)
        policy = self._policy
        unknown = policy["unknown_signal"]
        read_write = str(getattr(manifest, "read_write", "unknown"))
        reversibility = str(getattr(manifest, "reversibility", "unknown"))
        classification = str(getattr(manifest, "data_classification", "unknown"))
        # Environment, tenant tier and sensitivity come only from server-populated keys.
        trusted = context.get("trusted_risk_context")
        trusted = trusted if isinstance(trusted, Mapping) else {}
        environment = str(trusted.get("environment", "unknown"))
        resource_tier = str(trusted.get("resource_tier", getattr(manifest, "default_resource_tier", "unknown")))
        sensitivity = str(trusted.get("data_classification", classification))
        count_param = getattr(manifest, "affected_resource_count_param", None)
        try:
            count = max(1, int(params.get(count_param, 1))) if count_param else 1
        except (TypeError, ValueError):
            count = 1

        operation = {
            "read": 0.1,
            "write": 0.65,
            "delete": 0.9,
        }.get(read_write, unknown)
        if reversibility == "irreversible":
            operation = max(operation, 0.95)
        elif reversibility == "reversible":
            operation = min(operation, 0.45)
        data = {
            "public": 0.05,
            "internal": 0.3,
            "confidential": 0.7,
            "restricted": 1.0,
        }.get(sensitivity, unknown)
        scope = min(1.0, 0.15 + (count - 1) / 20)
        if resource_tier in {"production", "critical"} or environment in {"production", "prod"}:
            scope = max(scope, 0.85)
        completeness = float(context.get("parameter_completeness", 1.0))
        evidence = float(context.get("evidence_coverage", 1.0))
        disagreement = float(context.get("verifier_disagreement", 0.0))
        failures = float(context.get("tool_failure_rate", 0.0))
        uncertainty = max(0.0, min(1.0, (1 - completeness + 1 - evidence + disagreement + failures) / 4))
        breakdown = {
            "operation": max(0.0, min(1.0, operation)),
            "data": max(0.0, min(1.0, data)),
            "scope": max(0.0, min(1.0, scope)),
            "uncertainty": uncertainty,
        }
        weights = policy["weights"]
        total_weight = sum(weights.values())
        score = sum(breakdown[key] * weights[key] for key in self.SIGNALS) / total_weight
        static_approval = bool(getattr(manifest, "requires_approval", False))
        if score >= policy["thresholds"]["deny"]:
            action, rule_id = RiskAction.DENY, "score_deny"
        elif static_approval or score >= policy["thresholds"]["approval"]:
            action, rule_id = RiskAction.REQUIRE_APPROVAL, "static_approval" if static_approval else "score_approval"
        else:
            action, rule_id = RiskAction.ALLOW, "score_allow"
        snapshot = RiskSnapshot(
            action=action,
            score=round(score, 6),
            rule_id=rule_id,
            policy_version=policy["version"],
            policy_hash=self._policy_hash,
            breakdown=breakdown,
            mode=self.mode,
            reason_code=rule_id,
        )
        return RiskEvaluation(snapshot, self.mode == "enforce" and action != RiskAction.ALLOW, True)
