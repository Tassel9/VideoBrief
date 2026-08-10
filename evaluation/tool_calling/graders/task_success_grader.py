from __future__ import annotations

from typing import Any, Mapping

from .base import GradeResult, Grader, MetricCount, pair_expected_calls, result_for_call
from ..models import ToolEvalCase, UnifiedTrace


class TaskSuccessGrader(Grader):
    name = "task_success"

    def grade(self, case: ToolEvalCase, trace: UnifiedTrace, registry: Mapping[str, Any]) -> GradeResult:
        expectation = case.expected.final_answer
        final = trace.final_answer
        content = final.content if final is not None else ""
        content_lower = content.lower()
        final_present = bool(content.strip())
        contains_all = all(item.lower() in content_lower for item in expectation.contains_all)
        contains_any = not expectation.contains_any or any(
            item.lower() in content_lower for item in expectation.contains_any
        )
        pairs = pair_expected_calls(case.expected.calls, trace.tool_calls)
        expected_results_success = True
        for _, actual_call in pairs.values():
            if actual_call is None:
                expected_results_success = False
                continue
            results = [
                result for result in trace.tool_results
                if result.call_id == actual_call.call_id
            ]
            if not results or not any(result.status == "success" for result in results):
                # A later retry of the same tool may be the successful completion.
                same_tool_success = any(
                    result.status == "success" and result.tool == actual_call.tool
                    for result in trace.tool_results
                )
                fallback_tools = {
                    rule.fallback_tool
                    for rule in case.failure_injections
                    if rule.tool == actual_call.tool
                    and rule.expected_behavior == "fallback"
                    and rule.fallback_tool
                }
                fallback_success = any(
                    result.status == "success" and result.tool in fallback_tools
                    for result in trace.tool_results
                )
                expected_results_success = expected_results_success and (
                    same_tool_success or fallback_success
                )
        final_ok = (not expectation.required or final_present) and contains_all and contains_any
        passed = final_ok and expected_results_success
        return GradeResult(
            name=self.name,
            passed=passed,
            metrics={"task_success": MetricCount(float(passed), 1)},
            details={
                "final_answer_present": final_present,
                "contains_all": contains_all,
                "contains_any": contains_any,
                "expected_tool_results_success": expected_results_success,
            },
        )
