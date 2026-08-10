from __future__ import annotations

from typing import Any, Mapping

from .base import (
    GradeResult,
    Grader,
    MetricCount,
    normalize_strategy,
    pair_expected_calls,
    result_for_call,
)
from ..models import ToolEvalCase, UnifiedTrace


class TrajectoryGrader(Grader):
    name = "trajectory"

    def grade(self, case: ToolEvalCase, trace: UnifiedTrace, registry: Mapping[str, Any]) -> GradeResult:
        pairs = pair_expected_calls(case.expected.calls, trace.tool_calls)
        dependency_checks: list[dict[str, Any]] = []
        dependency_passes = 0
        dependency_total = 0
        for expected_call in case.expected.calls:
            call_index, _ = pairs[expected_call.id]
            for dependency_id in expected_call.depends_on:
                dependency_total += 1
                dependency_index, _ = pairs[dependency_id]
                passed = (
                    call_index is not None
                    and dependency_index is not None
                    and dependency_index < call_index
                )
                dependency_passes += int(passed)
                dependency_checks.append({
                    "before": dependency_id,
                    "after": expected_call.id,
                    "passed": passed,
                })

        max_calls_pass = len(trace.tool_calls) <= case.expected.max_tool_calls
        result_pair_passes = sum(result_for_call(trace, call) is not None for call in trace.tool_calls)
        successful_results = sum(result.status == "success" for result in trace.tool_results)
        expected_strategy = normalize_strategy(case.expected.strategy)
        actual_strategy = normalize_strategy(str(trace.metadata.get("strategy") or ""))
        strategy_denominator = int(bool(expected_strategy))
        strategy_pass = not expected_strategy or expected_strategy == actual_strategy
        dependency_ok = dependency_passes == dependency_total
        pairing_ok = result_pair_passes == len(trace.tool_calls)
        passed = dependency_ok and max_calls_pass and pairing_ok and strategy_pass
        return GradeResult(
            name=self.name,
            passed=passed,
            metrics={
                "dependency_pass": MetricCount(float(dependency_passes), dependency_total),
                "max_tool_calls_pass": MetricCount(float(max_calls_pass), 1),
                "tool_result_pairing_pass": MetricCount(float(result_pair_passes), len(trace.tool_calls)),
                "tool_execution_success": MetricCount(float(successful_results), len(trace.tool_results)),
                "strategy_accuracy": MetricCount(float(strategy_pass), strategy_denominator),
            },
            details={
                "dependencies": dependency_checks,
                "tool_call_count": len(trace.tool_calls),
                "max_tool_calls": case.expected.max_tool_calls,
                "expected_strategy": expected_strategy,
                "actual_strategy": actual_strategy,
            },
        )
