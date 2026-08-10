"""Fail-safe baseline/candidate release decisions."""

from __future__ import annotations

from typing import Dict, List

from evaluation.harness.models import (
    EvalExecutionResult,
    EvalPlan,
    GateDecision,
    ValidationReport,
)
from evaluation.harness.registry import EvalRegistry


class GateEngine:
    def __init__(self, registry: EvalRegistry):
        self.registry = registry

    def evaluate(
        self,
        plan: EvalPlan,
        *,
        baseline: Dict[str, EvalExecutionResult],
        candidate: Dict[str, EvalExecutionResult],
        integrity_verified: bool,
    ) -> ValidationReport:
        block: List[str] = []
        insufficient: List[str] = []
        warnings: List[str] = []
        if plan.integrity_sensitive and not integrity_verified:
            block.append("evaluation surface changed without independent integrity verification")
        if plan.unknown_high_risk_files:
            warnings.append(
                "unknown high-risk mapping: " + ", ".join(plan.unknown_high_risk_files)
            )
        for selection in plan.selections:
            descriptor = self.registry.get(selection.eval_id)
            base = baseline.get(selection.eval_id)
            cand = candidate.get(selection.eval_id)
            if descriptor.required and (base is None or cand is None):
                insufficient.append(f"{selection.eval_id}: baseline/candidate result missing")
                continue
            if base is None or cand is None:
                warnings.append(f"{selection.eval_id}: optional comparison missing")
                continue
            if base.infrastructure_error or cand.infrastructure_error:
                insufficient.append(f"{selection.eval_id}: infrastructure failure")
                continue
            if base.sample_count <= 0 or cand.sample_count <= 0:
                insufficient.append(f"{selection.eval_id}: zero samples")
                continue
            if not cand.success:
                block.append(f"{selection.eval_id}: candidate evaluation failed")
                continue
            if not base.success:
                insufficient.append(f"{selection.eval_id}: invalid failing baseline")
                continue
            for metric, rule in descriptor.gates.items():
                if metric not in base.metrics or metric not in cand.metrics:
                    insufficient.append(f"{selection.eval_id}: metric {metric} missing")
                    continue
                if not isinstance(rule, dict):
                    continue
                delta = cand.metrics[metric] - base.metrics[metric]
                min_delta = rule.get("min_delta")
                max_delta = rule.get("max_delta")
                if min_delta is not None and delta < float(min_delta):
                    block.append(f"{selection.eval_id}: {metric} delta {delta:.6g} < {min_delta}")
                if max_delta is not None and delta > float(max_delta):
                    block.append(f"{selection.eval_id}: {metric} delta {delta:.6g} > {max_delta}")
        if block:
            decision = GateDecision.BLOCK
            reasons = block + insufficient + warnings
        elif insufficient:
            decision = GateDecision.INSUFFICIENT_EVIDENCE
            reasons = insufficient + warnings
        elif warnings:
            decision = GateDecision.WARN
            reasons = warnings
        else:
            decision = GateDecision.PASS
            reasons = ["all selected required evaluations passed"]
        return ValidationReport(
            plan=plan,
            baseline=baseline,
            candidate=candidate,
            decision=decision,
            reasons=reasons,
            integrity_verified=integrity_verified,
        )
