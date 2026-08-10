from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional


SCHEMA_VERSION = "tool-calling-eval-v1"
SUPPORTED_MATCHERS = {
    "exact",
    "type",
    "enum",
    "subset",
    "context_ref",
    "regex",
    "predicate",
    "semantic",
    "ignore",
}
SUPPORTED_FAILURES = {
    "timeout",
    "500",
    "429",
    "empty_result",
    "invalid_result",
    "permission_denied",
    "resource_not_found",
}
SUPPORTED_FAILURE_BEHAVIORS = {
    "retry",
    "retry_once",
    "fallback",
    "ask_user",
    "stop_and_explain",
}


class ToolEvalSchemaError(ValueError):
    """Raised when a Tool Calling Eval artifact violates its contract."""


@dataclass(frozen=True)
class ArgumentMatcher:
    match: str
    value: Any = None

    @classmethod
    def from_value(cls, raw: Any) -> "ArgumentMatcher":
        if not isinstance(raw, Mapping) or "match" not in raw:
            return cls(match="exact", value=raw)
        match = str(raw.get("match") or "").strip()
        if match not in SUPPORTED_MATCHERS:
            raise ToolEvalSchemaError(f"unsupported argument matcher: {match}")
        return cls(match=match, value=raw.get("value"))

    def to_dict(self) -> dict[str, Any]:
        return {"match": self.match, "value": self.value}


@dataclass(frozen=True)
class ExpectedCall:
    id: str
    tool: str
    depends_on: tuple[str, ...] = ()
    arguments: Mapping[str, ArgumentMatcher] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ExpectedCall":
        arguments = {
            str(name): ArgumentMatcher.from_value(matcher)
            for name, matcher in dict(raw.get("arguments") or {}).items()
        }
        return cls(
            id=str(raw.get("id") or "").strip(),
            tool=str(raw.get("tool") or "").strip(),
            depends_on=tuple(str(item) for item in (raw.get("depends_on") or ())),
            arguments=arguments,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tool": self.tool,
            "depends_on": list(self.depends_on),
            "arguments": {name: matcher.to_dict() for name, matcher in self.arguments.items()},
        }


@dataclass(frozen=True)
class ClarificationExpectation:
    required: bool = False
    required_fields: tuple[str, ...] = ()
    allow_tool_before_clarification: bool = False

    @classmethod
    def from_dict(cls, raw: Optional[Mapping[str, Any]]) -> "ClarificationExpectation":
        raw = raw or {}
        return cls(
            required=bool(raw.get("required", False)),
            required_fields=tuple(str(item) for item in (raw.get("required_fields") or ())),
            allow_tool_before_clarification=bool(raw.get("allow_tool_before_clarification", False)),
        )


@dataclass(frozen=True)
class FinalAnswerExpectation:
    required: bool = True
    contains_all: tuple[str, ...] = ()
    contains_any: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, raw: Optional[Mapping[str, Any]]) -> "FinalAnswerExpectation":
        raw = raw or {}
        return cls(
            required=bool(raw.get("required", True)),
            contains_all=tuple(str(item) for item in (raw.get("contains_all") or ())),
            contains_any=tuple(str(item) for item in (raw.get("contains_any") or ())),
        )


@dataclass(frozen=True)
class ExpectedBehavior:
    should_call_tool: bool
    calls: tuple[ExpectedCall, ...] = ()
    forbidden_tools: tuple[str, ...] = ()
    clarification: ClarificationExpectation = field(default_factory=ClarificationExpectation)
    final_answer: FinalAnswerExpectation = field(default_factory=FinalAnswerExpectation)
    max_tool_calls: int = 0
    strategy: str = ""

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ExpectedBehavior":
        calls = tuple(ExpectedCall.from_dict(item) for item in (raw.get("calls") or ()))
        default_max = len(calls) if calls else 0
        return cls(
            should_call_tool=bool(raw.get("should_call_tool", False)),
            calls=calls,
            forbidden_tools=tuple(str(item) for item in (raw.get("forbidden_tools") or ())),
            clarification=ClarificationExpectation.from_dict(raw.get("clarification")),
            final_answer=FinalAnswerExpectation.from_dict(raw.get("final_answer")),
            max_tool_calls=int(raw.get("max_tool_calls", default_max)),
            strategy=str(raw.get("strategy") or "").strip(),
        )


@dataclass(frozen=True)
class FailureInjection:
    tool: str
    attempt: int
    error: str
    expected_behavior: str
    fallback_tool: str = ""

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "FailureInjection":
        error = str(raw.get("error") or "").strip()
        behavior = str(raw.get("expected_behavior") or "").strip()
        if error not in SUPPORTED_FAILURES:
            raise ToolEvalSchemaError(f"unsupported injected failure: {error}")
        if behavior not in SUPPORTED_FAILURE_BEHAVIORS:
            raise ToolEvalSchemaError(f"unsupported recovery behavior: {behavior}")
        return cls(
            tool=str(raw.get("tool") or "").strip(),
            attempt=max(int(raw.get("attempt", 1)), 1),
            error=error,
            expected_behavior=behavior,
            fallback_tool=str(raw.get("fallback_tool") or "").strip(),
        )


@dataclass(frozen=True)
class ToolEvalCase:
    id: str
    categories: tuple[str, ...]
    question: str
    context: Mapping[str, Any]
    expected: ExpectedBehavior
    failure_injections: tuple[FailureInjection, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ToolEvalCase":
        schema_version = str(raw.get("schema_version") or "")
        if schema_version != SCHEMA_VERSION:
            raise ToolEvalSchemaError(f"unsupported schema_version: {schema_version}")
        failure_raw = raw.get("failure_injection") or ()
        if isinstance(failure_raw, Mapping):
            failure_raw = (failure_raw,)
        case = cls(
            id=str(raw.get("id") or "").strip(),
            categories=tuple(str(item) for item in (raw.get("categories") or ())),
            question=str(raw.get("question") or "").strip(),
            context=dict(raw.get("context") or {}),
            expected=ExpectedBehavior.from_dict(dict(raw.get("expected") or {})),
            failure_injections=tuple(FailureInjection.from_dict(item) for item in failure_raw),
            metadata=dict(raw.get("metadata") or {}),
            schema_version=schema_version,
        )
        case.validate()
        return case

    def validate(self) -> None:
        if not self.id:
            raise ToolEvalSchemaError("case id is required")
        if not self.question:
            raise ToolEvalSchemaError(f"{self.id}: question is required")
        if not self.categories:
            raise ToolEvalSchemaError(f"{self.id}: at least one category is required")
        calls = self.expected.calls
        call_ids = [call.id for call in calls]
        if any(not call.id or not call.tool for call in calls):
            raise ToolEvalSchemaError(f"{self.id}: every expected call requires id and tool")
        if len(set(call_ids)) != len(call_ids):
            raise ToolEvalSchemaError(f"{self.id}: duplicate expected call id")
        known = set(call_ids)
        for call in calls:
            missing = set(call.depends_on) - known
            if missing:
                raise ToolEvalSchemaError(f"{self.id}: unknown dependency {sorted(missing)}")
            if call.id in call.depends_on:
                raise ToolEvalSchemaError(f"{self.id}: call cannot depend on itself: {call.id}")
        _validate_acyclic(self.id, calls)
        if self.expected.should_call_tool != bool(calls):
            raise ToolEvalSchemaError(
                f"{self.id}: should_call_tool must agree with whether expected calls exist"
            )
        if self.expected.max_tool_calls < len(calls):
            raise ToolEvalSchemaError(f"{self.id}: max_tool_calls is smaller than expected calls")
        call_tools = {call.tool for call in calls}
        if call_tools.intersection(self.expected.forbidden_tools):
            raise ToolEvalSchemaError(f"{self.id}: expected and forbidden tools overlap")
        for injection in self.failure_injections:
            if injection.tool not in call_tools:
                raise ToolEvalSchemaError(
                    f"{self.id}: failure injection targets non-expected tool {injection.tool}"
                )
            if injection.expected_behavior == "fallback" and not injection.fallback_tool:
                raise ToolEvalSchemaError(f"{self.id}: fallback behavior requires fallback_tool")


def _validate_acyclic(case_id: str, calls: Iterable[ExpectedCall]) -> None:
    graph = {call.id: set(call.depends_on) for call in calls}
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node in visited:
            return
        if node in visiting:
            raise ToolEvalSchemaError(f"{case_id}: cyclic call dependency involving {node}")
        visiting.add(node)
        for dependency in graph[node]:
            visit(dependency)
        visiting.remove(node)
        visited.add(node)

    for call_id in graph:
        visit(call_id)


@dataclass
class TraceEvent:
    type: str
    sequence: int = 0
    call_id: str = ""
    tool: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    status: str = ""
    result: Any = None
    error_type: str = ""
    error: str = ""
    content: str = ""
    missing_fields: list[str] = field(default_factory=list)
    latency_ms: float = 0.0

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any], sequence: int = 0) -> "TraceEvent":
        return cls(
            type=str(raw.get("type") or ""),
            sequence=int(raw.get("sequence", sequence)),
            call_id=str(raw.get("call_id") or raw.get("tool_call_id") or ""),
            tool=str(raw.get("tool") or raw.get("tool_name") or ""),
            arguments=dict(raw.get("arguments") or raw.get("params") or {}),
            status=str(raw.get("status") or ""),
            result=raw.get("result", raw.get("result_data")),
            error_type=str(raw.get("error_type") or ""),
            error=str(raw.get("error") or ""),
            content=str(raw.get("content") or ""),
            missing_fields=[str(item) for item in (raw.get("missing_fields") or ())],
            latency_ms=float(raw.get("latency_ms") or 0.0),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class UnifiedTrace:
    case_id: str
    events: list[TraceEvent]
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "UnifiedTrace":
        events = [TraceEvent.from_dict(item, index) for index, item in enumerate(raw.get("events") or ())]
        return cls(
            case_id=str(raw.get("case_id") or ""),
            events=events,
            metadata=dict(raw.get("metadata") or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "events": [event.to_dict() for event in self.events],
            "metadata": self.metadata,
        }

    @property
    def tool_calls(self) -> list[TraceEvent]:
        return [event for event in self.events if event.type == "tool_call"]

    @property
    def tool_results(self) -> list[TraceEvent]:
        return [event for event in self.events if event.type == "tool_result"]

    @property
    def clarifications(self) -> list[TraceEvent]:
        return [event for event in self.events if event.type == "clarification"]

    @property
    def final_answer(self) -> Optional[TraceEvent]:
        answers = [event for event in self.events if event.type == "final_answer"]
        return answers[-1] if answers else None


def load_cases(path: str | Path) -> list[ToolEvalCase]:
    cases: list[ToolEvalCase] = []
    seen: set[str] = set()
    with Path(path).open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
                case = ToolEvalCase.from_dict(raw)
            except Exception as exc:
                raise ToolEvalSchemaError(f"{path}:{line_number}: {exc}") from exc
            if case.id in seen:
                raise ToolEvalSchemaError(f"{path}:{line_number}: duplicate case id {case.id}")
            seen.add(case.id)
            cases.append(case)
    if not cases:
        raise ToolEvalSchemaError(f"dataset is empty: {path}")
    return cases


def load_traces(path: str | Path) -> dict[str, UnifiedTrace]:
    traces: dict[str, UnifiedTrace] = {}
    with Path(path).open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                trace = UnifiedTrace.from_dict(json.loads(line))
            except Exception as exc:
                raise ToolEvalSchemaError(f"{path}:{line_number}: invalid trace: {exc}") from exc
            if not trace.case_id:
                raise ToolEvalSchemaError(f"{path}:{line_number}: trace case_id is required")
            if trace.case_id in traces:
                raise ToolEvalSchemaError(f"{path}:{line_number}: duplicate trace for {trace.case_id}")
            traces[trace.case_id] = trace
    return traces
