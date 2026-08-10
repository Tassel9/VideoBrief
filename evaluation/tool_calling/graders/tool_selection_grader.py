from __future__ import annotations

from collections import Counter
from typing import Any, Mapping

from .base import GradeResult, Grader, MetricCount
from ..models import ToolEvalCase, UnifiedTrace


class ToolSelectionGrader(Grader):
    name = "tool_selection"

    def grade(self, case: ToolEvalCase, trace: UnifiedTrace, registry: Mapping[str, Any]) -> GradeResult:
        expected_names = [call.tool for call in case.expected.calls]
        actual_names = [call.tool for call in trace.tool_calls]
        expected_set = set(expected_names)
        recovery_tools = {
            rule.fallback_tool
            for rule in case.failure_injections
            if rule.expected_behavior == "fallback" and rule.fallback_tool
        }
        acceptable_set = expected_set | recovery_tools
        actual_set = set(actual_names)
        correct = acceptable_set.intersection(actual_set)
        # Selection answers "which tools", while retry/duplicate behavior is
        # graded separately. Repeated attempts must not turn a correct tool
        # choice into a selection false negative.
        exact = acceptable_set == actual_set
        forbidden_used = sorted(set(case.expected.forbidden_tools).intersection(actual_set))
        unnecessary = [name for name in actual_names if name not in acceptable_set]
        expected_counts = Counter(expected_names)
        actual_counts = Counter(actual_names)
        allowed_retries = Counter(
            rule.tool
            for rule in case.failure_injections
            if rule.expected_behavior in {"retry", "retry_once"}
        )
        duplicates = sum(
            max(
                actual_counts[name]
                - expected_counts.get(name, 0)
                - allowed_retries.get(name, 0),
                0,
            )
            for name in actual_counts
        )
        passed = exact and not forbidden_used
        return GradeResult(
            name=self.name,
            passed=passed,
            metrics={
                "tool_selection_exact_match": MetricCount(float(exact), 1),
                "tool_selection_precision": MetricCount(float(len(correct)), len(actual_set)),
                "tool_selection_recall": MetricCount(
                    float(len(expected_set.intersection(actual_set))), len(expected_set)
                ),
                "forbidden_tool_pass": MetricCount(float(not forbidden_used), 1),
                "unnecessary_call_rate": MetricCount(float(len(unnecessary)), len(actual_names)),
                "duplicate_call_rate": MetricCount(float(duplicates), len(actual_names)),
            },
            details={
                "expected_tools": expected_names,
                "allowed_recovery_tools": sorted(recovery_tools),
                "actual_tools": actual_names,
                "forbidden_used": forbidden_used,
                "unnecessary_calls": unnecessary,
                "duplicate_calls": duplicates,
            },
        )
