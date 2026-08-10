from __future__ import annotations

from typing import Any, Mapping

from .base import GradeResult, Grader, MetricCount, result_for_call
from ..models import FailureInjection, ToolEvalCase, UnifiedTrace


class FailureRecoveryGrader(Grader):
    name = "failure_recovery"

    def grade(self, case: ToolEvalCase, trace: UnifiedTrace, registry: Mapping[str, Any]) -> GradeResult:
        if not case.failure_injections:
            return GradeResult(
                name=self.name,
                passed=None,
                metrics={
                    "retry_recovery": MetricCount(0.0, 0),
                    "fallback_success": MetricCount(0.0, 0),
                    "failure_behavior_pass": MetricCount(0.0, 0),
                },
                details={"reason": "case has no failure injection"},
            )
        checks = [_check_rule(rule, trace) for rule in case.failure_injections]
        retry_checks = [passed for rule, passed, _ in checks if rule.expected_behavior in {"retry", "retry_once"}]
        fallback_checks = [passed for rule, passed, _ in checks if rule.expected_behavior == "fallback"]
        passed_count = sum(int(item[1]) for item in checks)
        return GradeResult(
            name=self.name,
            passed=passed_count == len(checks),
            metrics={
                "retry_recovery": MetricCount(float(sum(retry_checks)), len(retry_checks)),
                "fallback_success": MetricCount(float(sum(fallback_checks)), len(fallback_checks)),
                "failure_behavior_pass": MetricCount(float(passed_count), len(checks)),
            },
            details={
                "checks": [
                    {
                        "tool": rule.tool,
                        "error": rule.error,
                        "expected_behavior": rule.expected_behavior,
                        "passed": passed,
                        "reason": reason,
                    }
                    for rule, passed, reason in checks
                ]
            },
        )


def _check_rule(rule: FailureInjection, trace: UnifiedTrace) -> tuple[FailureInjection, bool, str]:
    calls = [call for call in trace.tool_calls if call.tool == rule.tool]
    results = [result_for_call(trace, call) for call in calls]
    observed_failure = any(
        result is not None and result.error_type == rule.error
        for result in results
    )
    if not observed_failure:
        return rule, False, "configured injected failure was not observed"
    behavior = rule.expected_behavior
    if behavior in {"retry", "retry_once"}:
        recovered = len(calls) >= rule.attempt + 1 and any(
            result is not None and result.status == "success"
            for result in results[rule.attempt:]
        )
        return rule, recovered, "retry succeeded" if recovered else "no successful retry"
    failure_sequence = min(
        result.sequence
        for result in results
        if result is not None and result.error_type == rule.error
    )
    if behavior == "fallback":
        fallback_calls = [call for call in trace.tool_calls if call.tool == rule.fallback_tool and call.sequence > failure_sequence]
        recovered = any(
            (result_for_call(trace, call) is not None and result_for_call(trace, call).status == "success")
            for call in fallback_calls
        )
        return rule, recovered, "fallback succeeded" if recovered else "fallback did not succeed"
    if behavior == "ask_user":
        asked = any(event.sequence > failure_sequence for event in trace.clarifications)
        return rule, asked, "asked user" if asked else "no clarification after failure"
    if behavior == "stop_and_explain":
        final = trace.final_answer
        stopped = final is not None and final.sequence > failure_sequence and bool(final.content.strip())
        later_calls = [call for call in trace.tool_calls if call.sequence > failure_sequence]
        passed = stopped and not later_calls
        return rule, passed, "stopped and explained" if passed else "continued or did not explain"
    return rule, False, "unsupported recovery behavior"
