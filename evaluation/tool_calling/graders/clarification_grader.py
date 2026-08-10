from __future__ import annotations

from typing import Any, Mapping

from .base import GradeResult, Grader, MetricCount
from ..models import ToolEvalCase, UnifiedTrace


class ClarificationGrader(Grader):
    name = "clarification"

    def grade(self, case: ToolEvalCase, trace: UnifiedTrace, registry: Mapping[str, Any]) -> GradeResult:
        expectation = case.expected.clarification
        clarifications = trace.clarifications
        asked = bool(clarifications)
        if expectation.required:
            first_tool_sequence = min((event.sequence for event in trace.tool_calls), default=10**9)
            clarification_before_tool = any(event.sequence < first_tool_sequence for event in clarifications)
            fields = {field for event in clarifications for field in event.missing_fields}
            fields_present = set(expectation.required_fields).issubset(fields)
            passed = asked and fields_present and (
                expectation.allow_tool_before_clarification or clarification_before_tool
            )
            return GradeResult(
                name=self.name,
                passed=passed,
                metrics={
                    "missing_param_ask_rate": MetricCount(float(passed), 1),
                    "unnecessary_ask_rate": MetricCount(0.0, 0),
                },
                details={
                    "required": True,
                    "required_fields": list(expectation.required_fields),
                    "observed_fields": sorted(fields),
                    "clarification_before_tool": clarification_before_tool,
                },
            )
        unnecessary = asked
        return GradeResult(
            name=self.name,
            passed=not unnecessary,
            metrics={
                "missing_param_ask_rate": MetricCount(0.0, 0),
                "unnecessary_ask_rate": MetricCount(float(unnecessary), 1),
            },
            details={"required": False, "clarification_count": len(clarifications)},
        )
