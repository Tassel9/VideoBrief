from __future__ import annotations

import hashlib
import json
import math
import platform
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol

from .failure_injector import FailureInjector
from .graders import (
    ArgumentGrader,
    ClarificationGrader,
    FailureRecoveryGrader,
    TaskSuccessGrader,
    ToolDecisionGrader,
    ToolSelectionGrader,
    TrajectoryGrader,
)
from .graders.base import GradeResult, MetricCount
from .mock_tool_executor import MockToolExecutor, MockToolSpec, load_tool_registry
from .models import ArgumentMatcher, ToolEvalCase, TraceEvent, UnifiedTrace, load_cases, load_traces


REPORT_SCHEMA_VERSION = "tool-calling-eval-report-v1"


class AgentRunner(Protocol):
    mode: str

    async def run(
        self,
        case: ToolEvalCase,
        executor: MockToolExecutor,
    ) -> UnifiedTrace: ...


class RecordedTraceAgentRunner:
    mode = "recorded_trace"

    def __init__(self, traces: Mapping[str, UnifiedTrace]) -> None:
        self._traces = dict(traces)

    async def run(self, case: ToolEvalCase, executor: MockToolExecutor) -> UnifiedTrace:
        if case.id not in self._traces:
            return UnifiedTrace(
                case_id=case.id,
                events=[],
                metadata={"runner_mode": self.mode, "missing_trace": True},
            )
        trace = self._traces[case.id]
        trace.metadata.setdefault("runner_mode", self.mode)
        return trace


class OracleSmokeAgentRunner:
    """Reference-plan runner that verifies the eval harness, not model quality."""

    mode = "oracle_smoke"

    async def run(self, case: ToolEvalCase, executor: MockToolExecutor) -> UnifiedTrace:
        events: list[TraceEvent] = []
        completed: set[str] = set()
        stop_reason = ""
        for expected_call in _topological_calls(case):
            if not set(expected_call.depends_on).issubset(completed):
                continue
            arguments = {
                name: _materialize_argument(matcher, case)
                for name, matcher in expected_call.arguments.items()
                if matcher.match != "ignore"
            }
            call_id = f"{expected_call.id}_attempt_1"
            result = await _execute_with_trace(events, executor, expected_call.tool, arguments, call_id)
            if result.status == "success":
                completed.add(expected_call.id)
                continue
            rule = next(
                (
                    item for item in case.failure_injections
                    if item.tool == expected_call.tool and item.attempt == result.attempt
                ),
                None,
            )
            if rule is None:
                stop_reason = f"{expected_call.tool} failed: {result.error}"
                break
            if rule.expected_behavior in {"retry", "retry_once"}:
                retry_id = f"{expected_call.id}_attempt_{result.attempt + 1}"
                retry = await _execute_with_trace(
                    events, executor, expected_call.tool, arguments, retry_id
                )
                if retry.status == "success":
                    completed.add(expected_call.id)
                    continue
                stop_reason = f"retry failed for {expected_call.tool}: {retry.error}"
                break
            if rule.expected_behavior == "fallback":
                fallback_id = f"{expected_call.id}_fallback"
                fallback_spec = executor.registry.get(rule.fallback_tool)
                allowed_arguments = set(
                    ((fallback_spec.input_schema.get("properties") or {}).keys())
                    if fallback_spec is not None
                    else ()
                )
                fallback_arguments = {
                    name: value for name, value in arguments.items()
                    if name in allowed_arguments
                }
                fallback = await _execute_with_trace(
                    events, executor, rule.fallback_tool, fallback_arguments, fallback_id
                )
                if fallback.status == "success":
                    completed.add(expected_call.id)
                    continue
                stop_reason = f"fallback failed for {expected_call.tool}"
                break
            if rule.expected_behavior == "ask_user":
                events.append(TraceEvent(
                    type="clarification",
                    sequence=len(events),
                    content=f"工具 {expected_call.tool} 失败，请确认后续处理方式。",
                    missing_fields=list(case.expected.clarification.required_fields),
                ))
                stop_reason = f"asked user after {rule.error}"
                break
            stop_reason = f"stopped after {rule.error}: {result.error}"
            break

        answer_tokens = list(case.expected.final_answer.contains_all)
        answer = "；".join(answer_tokens) if answer_tokens else "任务已完成"
        if stop_reason:
            answer = stop_reason
        events.append(TraceEvent(type="final_answer", sequence=len(events), content=answer))
        return UnifiedTrace(
            case_id=case.id,
            events=events,
            metadata={
                "runner_mode": self.mode,
                "provider": "deterministic",
                "model": "reference-oracle",
                "strategy": case.expected.strategy,
                "input_tokens": 0,
                "output_tokens": 0,
                "cost": 0.0,
            },
        )


async def _execute_with_trace(
    events: list[TraceEvent],
    executor: MockToolExecutor,
    tool: str,
    arguments: Mapping[str, Any],
    call_id: str,
):
    events.append(TraceEvent(
        type="tool_call",
        sequence=len(events),
        call_id=call_id,
        tool=tool,
        arguments=dict(arguments),
    ))
    result = await executor.execute(tool, arguments)
    events.append(TraceEvent(
        type="tool_result",
        sequence=len(events),
        call_id=call_id,
        tool=tool,
        status=result.status,
        result=result.result,
        error_type=result.error_type,
        error=result.error,
        latency_ms=result.latency_ms,
    ))
    return result


def _topological_calls(case: ToolEvalCase):
    pending = list(case.expected.calls)
    emitted: set[str] = set()
    while pending:
        ready = [call for call in pending if set(call.depends_on).issubset(emitted)]
        if not ready:
            raise RuntimeError(f"dependency cycle escaped validation for {case.id}")
        for call in ready:
            yield call
            emitted.add(call.id)
            pending.remove(call)


def _materialize_argument(matcher: ArgumentMatcher, case: ToolEvalCase) -> Any:
    if matcher.match == "context_ref":
        current: Any = case.context
        for part in str(matcher.value or "").split("."):
            current = current[part]
        return current
    if matcher.match in {"exact", "semantic"}:
        return matcher.value
    if matcher.match == "enum":
        return list(matcher.value or [""])[0]
    if matcher.match == "subset":
        return matcher.value
    if matcher.match == "regex":
        return case.question
    if matcher.match == "predicate":
        samples = {
            "non_empty": case.question,
            "positive_int": 1,
            "url": "https://example.invalid",
            "non_empty_list": [case.question],
        }
        return samples.get(str(matcher.value), case.question)
    if matcher.match == "type":
        samples = {
            "string": case.question,
            "integer": 1,
            "number": 1.0,
            "boolean": True,
            "object": {},
            "array": [],
            "null": None,
        }
        return samples.get(str(matcher.value))
    return matcher.value


@dataclass(frozen=True)
class GateOutcome:
    decision: str
    reasons: tuple[str, ...]
    checks: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {"decision": self.decision, "reasons": list(self.reasons), "checks": list(self.checks)}


class ToolCallingEvalRunner:
    def __init__(
        self,
        *,
        dataset_path: str | Path,
        registry_path: str | Path,
        gates_path: str | Path,
        lock_path: Optional[str | Path] = None,
        agent_runner: AgentRunner,
        model: str = "",
        prompt_version: str = "",
        prompt_sha256: str = "",
        runtime_version: str = "",
    ) -> None:
        self.dataset_path = Path(dataset_path)
        self.registry_path = Path(registry_path)
        self.gates_path = Path(gates_path)
        self.lock_path = Path(lock_path) if lock_path else None
        self.agent_runner = agent_runner
        self.model = model
        self.prompt_version = prompt_version
        self.prompt_sha256 = prompt_sha256
        self.runtime_version = runtime_version

    async def run(self) -> dict[str, Any]:
        cases = load_cases(self.dataset_path)
        registry, registry_metadata = load_tool_registry(self.registry_path)
        gates = json.loads(self.gates_path.read_text(encoding="utf-8"))
        provenance = self._provenance(cases, registry_metadata)
        self._verify_lock(provenance)
        graders = (
            ToolDecisionGrader(),
            ToolSelectionGrader(),
            ArgumentGrader(),
            TrajectoryGrader(),
            ClarificationGrader(),
            FailureRecoveryGrader(),
            TaskSuccessGrader(),
        )
        case_reports: list[dict[str, Any]] = []
        all_grades: list[GradeResult] = []
        traces: list[UnifiedTrace] = []
        for case in cases:
            executor = MockToolExecutor(
                registry,
                failure_injector=FailureInjector(case.failure_injections),
            )
            trace = await self.agent_runner.run(case, executor)
            trace.case_id = case.id
            grades = [grader.grade(case, trace, registry) for grader in graders]
            case_passed = all(grade.passed is not False for grade in grades)
            traces.append(trace)
            all_grades.extend(grades)
            case_reports.append({
                "case_id": case.id,
                "categories": list(case.categories),
                "passed": case_passed,
                "grades": [grade.to_dict() for grade in grades],
                "trace": trace.to_dict(),
            })

        metrics = _aggregate_metrics(all_grades, traces, case_reports)
        coverage = _coverage(cases)
        effective_model = self.model or _common_trace_metadata(traces, "model")
        gate = evaluate_release_gate(
            metrics=metrics,
            coverage=coverage,
            gates=gates,
            runner_mode=self.agent_runner.mode,
            run_metadata={
                "model": effective_model,
                "prompt_sha256": self.prompt_sha256,
            },
        )
        return {
            "report_schema_version": REPORT_SCHEMA_VERSION,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "runner_mode": self.agent_runner.mode,
            "model": effective_model,
            "prompt_version": self.prompt_version,
            "prompt_sha256": self.prompt_sha256,
            "runtime_version": self.runtime_version or "tool-calling-eval-v1",
            "provenance": provenance,
            "coverage": coverage,
            "metrics": metrics,
            "gate": gate.to_dict(),
            "cases": case_reports,
        }

    def write_report(self, report: Mapping[str, Any], output_dir: str | Path) -> tuple[Path, Path]:
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        json_path = output / "baseline.json"
        markdown_path = output / "baseline.md"
        json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        markdown_path.write_text(render_markdown(report), encoding="utf-8")
        return json_path, markdown_path

    def _provenance(
        self,
        cases: list[ToolEvalCase],
        registry_metadata: Mapping[str, Any],
    ) -> dict[str, Any]:
        return {
            "dataset": str(self.dataset_path).replace("\\", "/"),
            "dataset_sha256": sha256_file(self.dataset_path),
            "dataset_case_count": len(cases),
            "tool_registry": str(self.registry_path).replace("\\", "/"),
            "tool_registry_sha256": sha256_file(self.registry_path),
            "tool_description_version": registry_metadata.get("tool_description_version", ""),
            "tool_schema_version": registry_metadata.get("tool_schema_version", ""),
            "gates_sha256": sha256_file(self.gates_path),
            "python": platform.python_version(),
        }

    def _verify_lock(self, provenance: Mapping[str, Any]) -> None:
        if self.lock_path is None:
            return
        lock = json.loads(self.lock_path.read_text(encoding="utf-8"))
        checks = {
            "dataset_sha256": provenance["dataset_sha256"],
            "tool_registry_sha256": provenance["tool_registry_sha256"],
            "gates_sha256": provenance["gates_sha256"],
            "case_count": provenance["dataset_case_count"],
        }
        mismatches = [
            f"{name}: lock={lock.get(name)!r} actual={actual!r}"
            for name, actual in checks.items()
            if lock.get(name) != actual
        ]
        if mismatches:
            raise ValueError("tool calling eval lock mismatch: " + "; ".join(mismatches))


def _aggregate_metrics(
    grades: list[GradeResult],
    traces: list[UnifiedTrace],
    case_reports: list[Mapping[str, Any]],
) -> dict[str, Any]:
    totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for grade in grades:
        for name, metric in grade.metrics.items():
            totals[name][0] += metric.numerator
            totals[name][1] += metric.denominator
    metrics: dict[str, Any] = {}
    for name, (numerator, denominator) in totals.items():
        value = numerator / denominator if denominator else None
        metrics[name] = {
            "numerator": numerator,
            "denominator": int(denominator),
            "value": None if value is None else round(value, 6),
        }
    passed_cases = sum(bool(item["passed"]) for item in case_reports)
    metrics["case_level_pass_rate"] = {
        "numerator": passed_cases,
        "denominator": len(case_reports),
        "value": round(passed_cases / len(case_reports), 6) if case_reports else None,
    }
    tool_counts = [len(trace.tool_calls) for trace in traces]
    latencies = [sum(event.latency_ms for event in trace.tool_results) for trace in traces]
    tokens = [
        float(trace.metadata.get("input_tokens") or 0) + float(trace.metadata.get("output_tokens") or 0)
        for trace in traces
    ]
    costs = [float(trace.metadata.get("cost") or 0.0) for trace in traces]
    metrics["efficiency"] = {
        "avg_tool_calls": round(statistics.mean(tool_counts), 4) if tool_counts else 0.0,
        "avg_tokens": round(statistics.mean(tokens), 2) if tokens else 0.0,
        "p50_latency_ms": round(_percentile(latencies, 0.50), 2),
        "p95_latency_ms": round(_percentile(latencies, 0.95), 2),
        "avg_cost": round(statistics.mean(costs), 8) if costs else 0.0,
    }
    return metrics


def _coverage(cases: list[ToolEvalCase]) -> dict[str, int]:
    return {
        "cases": len(cases),
        "positive_cases": sum(case.expected.should_call_tool for case in cases),
        "no_tool_cases": sum(not case.expected.should_call_tool for case in cases),
        "multi_tool_cases": sum(len(case.expected.calls) > 1 for case in cases),
        "dependency_cases": sum(any(call.depends_on for call in case.expected.calls) for case in cases),
        "clarification_cases": sum(case.expected.clarification.required for case in cases),
        "failure_cases": sum(bool(case.failure_injections) for case in cases),
    }


def evaluate_release_gate(
    *,
    metrics: Mapping[str, Any],
    coverage: Mapping[str, int],
    gates: Mapping[str, Any],
    runner_mode: str,
    run_metadata: Optional[Mapping[str, Any]] = None,
) -> GateOutcome:
    integrity = dict(gates.get("integrity") or {})
    run_metadata = dict(run_metadata or {})
    reasons: list[str] = []
    checks: list[dict[str, Any]] = []
    if integrity.get("require_non_oracle", True) and runner_mode == "oracle_smoke":
        reasons.append("oracle_smoke validates the eval harness but is not model evidence")
    if integrity.get("require_model_name", False) and not str(run_metadata.get("model") or "").strip():
        reasons.append("model name is required for release evidence")
    if integrity.get("require_prompt_sha256", False) and not str(run_metadata.get("prompt_sha256") or "").strip():
        reasons.append("prompt SHA-256 is required for release evidence")
    pending_semantic = metrics.get("argument_semantic_pending_rate") or {}
    if (
        integrity.get("require_no_pending_semantic", True)
        and isinstance(pending_semantic, Mapping)
        and float(pending_semantic.get("numerator") or 0.0) > 0
    ):
        reasons.append("semantic argument matchers remain ungraded")
    coverage_requirements = dict(gates.get("coverage") or {})
    for name, minimum in coverage_requirements.items():
        actual = int(coverage.get(name, 0))
        passed = actual >= int(minimum)
        checks.append({"kind": "coverage", "name": name, "actual": actual, "minimum": minimum, "passed": passed})
        if not passed:
            reasons.append(f"coverage {name}={actual} is below required {minimum}")
    if reasons:
        return GateOutcome("INSUFFICIENT_EVIDENCE", tuple(reasons), tuple(checks))

    metric_reasons: list[str] = []
    for name, rule in dict(gates.get("metrics") or {}).items():
        metric = metrics.get(name) or {}
        value = metric.get("value") if isinstance(metric, Mapping) else None
        if value is None:
            metric_reasons.append(f"required metric {name} is not applicable")
            checks.append({"kind": "metric", "name": name, "actual": None, "passed": False})
            continue
        passed = True
        if "min" in rule:
            passed = passed and float(value) >= float(rule["min"])
        if "max" in rule:
            passed = passed and float(value) <= float(rule["max"])
        checks.append({"kind": "metric", "name": name, "actual": value, **rule, "passed": passed})
        if not passed:
            metric_reasons.append(f"metric {name}={value} violates gate {rule}")
    if any("not applicable" in reason for reason in metric_reasons):
        return GateOutcome("INSUFFICIENT_EVIDENCE", tuple(metric_reasons), tuple(checks))
    if metric_reasons:
        return GateOutcome("BLOCK", tuple(metric_reasons), tuple(checks))
    return GateOutcome("PASS", (), tuple(checks))


def render_markdown(report: Mapping[str, Any]) -> str:
    gate = report["gate"]
    coverage = report["coverage"]
    lines = [
        "# Tool Calling Eval v0 baseline",
        "",
        f"- Runner mode: `{report['runner_mode']}`",
        f"- Model: `{report.get('model') or 'not-recorded'}`",
        f"- Cases: `{coverage['cases']}`",
        f"- Release gate: **{gate['decision']}**",
        "",
    ]
    if gate["reasons"]:
        lines.extend(["## Gate reasons", ""])
        lines.extend(f"- {reason}" for reason in gate["reasons"])
        lines.append("")
    lines.extend([
        "## Dataset coverage",
        "",
        "| Coverage | Count |",
        "|---|---:|",
    ])
    lines.extend(f"| {name} | {value} |" for name, value in coverage.items())
    lines.extend([
        "",
        "## Metrics",
        "",
        "| Metric | Value | Numerator / denominator |",
        "|---|---:|---:|",
    ])
    for name, metric in report["metrics"].items():
        if name == "efficiency":
            continue
        value = metric.get("value")
        display = "N/A" if value is None else f"{float(value):.2%}"
        lines.append(f"| {name} | {display} | {metric.get('numerator', 0)} / {metric.get('denominator', 0)} |")
    efficiency = report["metrics"]["efficiency"]
    lines.extend([
        "",
        "## Efficiency",
        "",
        f"- Average tool calls: `{efficiency['avg_tool_calls']}`",
        f"- Average tokens: `{efficiency['avg_tokens']}`",
        f"- P50 latency: `{efficiency['p50_latency_ms']} ms`",
        f"- P95 latency: `{efficiency['p95_latency_ms']} ms`",
        f"- Average cost: `{efficiency['avg_cost']}`",
        "",
        "> `oracle_smoke` numbers are evaluator/harness self-checks. They must not be reported as model Tool Calling quality.",
        "",
    ])
    return "\n".join(lines)


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(fraction * len(ordered)) - 1))
    return float(ordered[index])


def _common_trace_metadata(traces: list[UnifiedTrace], name: str) -> str:
    values = {str(trace.metadata.get(name) or "") for trace in traces}
    values.discard("")
    return values.pop() if len(values) == 1 else "mixed" if values else ""


def runner_from_trace_file(path: str | Path) -> RecordedTraceAgentRunner:
    return RecordedTraceAgentRunner(load_traces(path))
