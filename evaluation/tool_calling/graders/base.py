from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from ..models import ExpectedCall, ToolEvalCase, TraceEvent, UnifiedTrace


@dataclass(frozen=True)
class MetricCount:
    numerator: float
    denominator: int

    @property
    def value(self) -> Optional[float]:
        if not self.denominator:
            return None
        return self.numerator / self.denominator

    def to_dict(self) -> dict[str, Any]:
        return {
            "numerator": self.numerator,
            "denominator": self.denominator,
            "value": None if self.value is None else round(self.value, 6),
        }


@dataclass
class GradeResult:
    name: str
    passed: Optional[bool]
    metrics: dict[str, MetricCount] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "metrics": {name: metric.to_dict() for name, metric in self.metrics.items()},
            "details": self.details,
        }


def pair_expected_calls(
    expected: tuple[ExpectedCall, ...],
    actual: list[TraceEvent],
) -> dict[str, tuple[Optional[int], Optional[TraceEvent]]]:
    """Greedily pair each expected call with one same-tool actual call."""
    used: set[int] = set()
    pairs: dict[str, tuple[Optional[int], Optional[TraceEvent]]] = {}
    for expected_call in expected:
        matched_index: Optional[int] = None
        for index, actual_call in enumerate(actual):
            if index not in used and actual_call.tool == expected_call.tool:
                matched_index = index
                used.add(index)
                break
        pairs[expected_call.id] = (
            matched_index,
            actual[matched_index] if matched_index is not None else None,
        )
    return pairs


def result_for_call(trace: UnifiedTrace, call: TraceEvent) -> Optional[TraceEvent]:
    for event in trace.tool_results:
        if call.call_id and event.call_id == call.call_id:
            return event
    return None


def normalize_strategy(value: str) -> str:
    compact = "".join(char for char in str(value or "").lower() if char.isalnum())
    aliases = {
        "direct": "direct",
        "directtool": "direct",
        "boundedreact": "bounded_react",
        "planandsolve": "plan_and_solve",
        "plansolve": "plan_and_solve",
        "collaborative": "collaborative",
    }
    return aliases.get(compact, compact)


def validate_json_schema(instance: Any, schema: Mapping[str, Any], path: str = "$") -> list[str]:
    """Small dependency-free validator for the schema features used by tool inputs."""
    if not schema:
        return []
    errors: list[str] = []
    expected_type = schema.get("type")
    type_map = {
        "object": dict,
        "array": list,
        "string": str,
        "integer": int,
        "number": (int, float),
        "boolean": bool,
        "null": type(None),
    }
    if expected_type in type_map:
        expected_python = type_map[expected_type]
        type_ok = isinstance(instance, expected_python)
        if expected_type in {"integer", "number"} and isinstance(instance, bool):
            type_ok = False
        if not type_ok:
            return [f"{path}: expected {expected_type}, got {type(instance).__name__}"]
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: value is not in enum")
    if isinstance(instance, dict):
        for required in schema.get("required") or ():
            if required not in instance:
                errors.append(f"{path}.{required}: required property missing")
        properties = dict(schema.get("properties") or {})
        for key, value in instance.items():
            if key in properties:
                errors.extend(validate_json_schema(value, properties[key], f"{path}.{key}"))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}.{key}: additional property not allowed")
    if isinstance(instance, list) and isinstance(schema.get("items"), Mapping):
        for index, value in enumerate(instance):
            errors.extend(validate_json_schema(value, schema["items"], f"{path}[{index}]"))
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: below minimum")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: above maximum")
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: shorter than minLength")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: longer than maxLength")
    return errors


class Grader:
    name = "grader"

    def grade(
        self,
        case: ToolEvalCase,
        trace: UnifiedTrace,
        registry: Mapping[str, Any],
    ) -> GradeResult:
        raise NotImplementedError
