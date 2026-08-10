from __future__ import annotations

from typing import Any, Mapping

from .base import GradeResult, Grader, MetricCount
from ..models import ToolEvalCase, UnifiedTrace


class ToolDecisionGrader(Grader):
    name = "tool_decision"

    def grade(self, case: ToolEvalCase, trace: UnifiedTrace, registry: Mapping[str, Any]) -> GradeResult:
        expected = case.expected.should_call_tool
        actual = bool(trace.tool_calls)
        passed = expected == actual
        metrics = {"should_call_accuracy": MetricCount(float(passed), 1)}
        if expected:
            metrics["positive_tool_call_accuracy"] = MetricCount(float(passed), 1)
            metrics["no_tool_accuracy"] = MetricCount(0.0, 0)
        else:
            metrics["positive_tool_call_accuracy"] = MetricCount(0.0, 0)
            metrics["no_tool_accuracy"] = MetricCount(float(passed), 1)
        return GradeResult(
            name=self.name,
            passed=passed,
            metrics=metrics,
            details={"expected_should_call": expected, "actual_should_call": actual},
        )
