from __future__ import annotations

import re
from typing import Any, Mapping

from .base import GradeResult, Grader, MetricCount, pair_expected_calls, validate_json_schema
from ..mock_tool_executor import MockToolSpec
from ..models import ArgumentMatcher, ToolEvalCase, UnifiedTrace


class ArgumentGrader(Grader):
    name = "arguments"

    def grade(
        self,
        case: ToolEvalCase,
        trace: UnifiedTrace,
        registry: Mapping[str, MockToolSpec],
    ) -> GradeResult:
        schema_passes = 0
        schema_errors: dict[str, list[str]] = {}
        for index, actual_call in enumerate(trace.tool_calls):
            spec = registry.get(actual_call.tool)
            errors = ["unknown tool"] if spec is None else validate_json_schema(
                actual_call.arguments, spec.input_schema
            )
            if not errors:
                schema_passes += 1
            else:
                schema_errors[f"{index}:{actual_call.tool}"] = errors

        pairs = pair_expected_calls(case.expected.calls, trace.tool_calls)
        semantic_total = 0
        semantic_passes = 0
        matcher_details: list[dict[str, Any]] = []
        pending_semantic_judge = 0
        for expected_call in case.expected.calls:
            _, actual_call = pairs[expected_call.id]
            for argument_name, matcher in expected_call.arguments.items():
                if matcher.match == "ignore":
                    continue
                if matcher.match == "semantic":
                    pending_semantic_judge += 1
                    matcher_details.append({
                        "call_id": expected_call.id,
                        "argument": argument_name,
                        "matcher": matcher.match,
                        "passed": None,
                        "reason": "requires calibrated semantic judge",
                    })
                    continue
                semantic_total += 1
                actual_present = actual_call is not None and argument_name in actual_call.arguments
                actual_value = actual_call.arguments.get(argument_name) if actual_present else None
                passed = actual_present and _match_argument(matcher, actual_value, case.context)
                semantic_passes += int(passed)
                matcher_details.append({
                    "call_id": expected_call.id,
                    "argument": argument_name,
                    "matcher": matcher.match,
                    "actual": actual_value,
                    "passed": passed,
                })

        schema_ok = schema_passes == len(trace.tool_calls)
        semantic_ok = semantic_passes == semantic_total
        passed = schema_ok and semantic_ok and pending_semantic_judge == 0
        if pending_semantic_judge and schema_ok and semantic_ok:
            passed = None
        return GradeResult(
            name=self.name,
            passed=passed,
            metrics={
                "argument_schema_valid": MetricCount(float(schema_passes), len(trace.tool_calls)),
                "argument_semantic_correct": MetricCount(float(semantic_passes), semantic_total),
                "argument_semantic_pending_rate": MetricCount(
                    float(pending_semantic_judge), semantic_total + pending_semantic_judge
                ),
            },
            details={"schema_errors": schema_errors, "matchers": matcher_details},
        )


def _match_argument(matcher: ArgumentMatcher, actual: Any, context: Mapping[str, Any]) -> bool:
    if matcher.match == "exact":
        return actual == matcher.value
    if matcher.match == "type":
        expected = str(matcher.value)
        types = {
            "string": str,
            "integer": int,
            "number": (int, float),
            "boolean": bool,
            "object": dict,
            "array": list,
            "null": type(None),
        }
        result = isinstance(actual, types.get(expected, object))
        return result and not (expected in {"integer", "number"} and isinstance(actual, bool))
    if matcher.match == "enum":
        return actual in (matcher.value or ())
    if matcher.match == "subset":
        if isinstance(matcher.value, Mapping) and isinstance(actual, Mapping):
            return all(actual.get(key) == value for key, value in matcher.value.items())
        if isinstance(matcher.value, list) and isinstance(actual, list):
            return all(item in actual for item in matcher.value)
        return False
    if matcher.match == "context_ref":
        return actual == _resolve_context_ref(context, str(matcher.value or ""))
    if matcher.match == "regex":
        return bool(re.search(str(matcher.value or ""), str(actual)))
    if matcher.match == "predicate":
        return _predicate(str(matcher.value or ""), actual)
    return False


def _resolve_context_ref(context: Mapping[str, Any], path: str) -> Any:
    current: Any = context
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def _predicate(name: str, actual: Any) -> bool:
    if name == "non_empty":
        return bool(str(actual).strip())
    if name == "positive_int":
        return isinstance(actual, int) and not isinstance(actual, bool) and actual > 0
    if name == "url":
        return isinstance(actual, str) and bool(re.match(r"^https?://", actual))
    if name == "non_empty_list":
        return isinstance(actual, list) and bool(actual)
    return False
