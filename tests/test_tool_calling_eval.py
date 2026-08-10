from __future__ import annotations

import json
from pathlib import Path

import pytest

from evaluation.tool_calling.failure_injector import FailureInjector
from evaluation.tool_calling.graders.argument_grader import ArgumentGrader
from evaluation.tool_calling.graders.clarification_grader import ClarificationGrader
from evaluation.tool_calling.graders.failure_recovery_grader import FailureRecoveryGrader
from evaluation.tool_calling.graders.tool_selection_grader import ToolSelectionGrader
from evaluation.tool_calling.graders.trajectory_grader import TrajectoryGrader
from evaluation.tool_calling.mock_tool_executor import MockToolExecutor, MockToolSpec, load_tool_registry
from evaluation.tool_calling.models import (
    ToolEvalCase,
    ToolEvalSchemaError,
    TraceEvent,
    UnifiedTrace,
    load_cases,
)
from evaluation.tool_calling.tool_eval_runner import (
    OracleSmokeAgentRunner,
    ToolCallingEvalRunner,
    evaluate_release_gate,
)
from evaluation.tool_calling.trace_normalizer import TraceNormalizer


ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "evaluation/tool_calling/datasets/tool_calling_v1.jsonl"
REGISTRY = ROOT / "config/evaluation/tool_registry_snapshot.json"
GATES = ROOT / "config/evaluation/tool_calling_gates.json"
LOCK = ROOT / "config/evaluation/tool_calling.lock.json"


def _case(
    *,
    calls=None,
    should_call=True,
    clarification=None,
    failure=None,
    max_tool_calls=None,
):
    calls = calls if calls is not None else [
        {
            "id": "step_1",
            "tool": "doc_search",
            "depends_on": [],
            "arguments": {
                "query": {"match": "predicate", "value": "non_empty"},
                "doc_id": {"match": "context_ref", "value": "document_id"},
            },
        }
    ]
    raw = {
        "schema_version": "tool-calling-eval-v1",
        "id": "case-1",
        "categories": ["positive" if should_call else "no_tool"],
        "question": "检索风险要求",
        "context": {"document_id": "doc-1"},
        "expected": {
            "should_call_tool": should_call,
            "calls": calls,
            "forbidden_tools": [],
            "clarification": clarification or {"required": False},
            "max_tool_calls": len(calls) if max_tool_calls is None else max_tool_calls,
            "strategy": "direct",
            "final_answer": {"required": True},
        },
    }
    if failure:
        raw["failure_injection"] = failure
    return ToolEvalCase.from_dict(raw)


def _trace(events, *, strategy="direct"):
    return UnifiedTrace(
        case_id="case-1",
        events=[TraceEvent.from_dict(item, index) for index, item in enumerate(events)],
        metadata={"strategy": strategy},
    )


def test_migrated_dataset_contains_all_22_tool_cases():
    cases = load_cases(DATASET)
    assert len(cases) == 22
    assert all(case.expected.should_call_tool for case in cases)
    assert sum(len(case.expected.calls) > 1 for case in cases) == 10
    assert sum(any(call.depends_on for call in case.expected.calls) for case in cases) == 3


def test_dataset_rejects_dependency_cycle():
    with pytest.raises(ToolEvalSchemaError, match="cyclic"):
        _case(calls=[
            {"id": "a", "tool": "doc_search", "depends_on": ["b"]},
            {"id": "b", "tool": "knowledge_search", "depends_on": ["a"]},
        ])


def test_dataset_rejects_should_call_mismatch():
    with pytest.raises(ToolEvalSchemaError, match="should_call_tool"):
        _case(calls=[], should_call=True)


def test_trace_normalizer_accepts_legacy_react_trace():
    trace = TraceNormalizer.normalize(
        "case-1",
        [{
            "id": "call-1",
            "tool_name": "doc_search",
            "params": {"query": "risk"},
            "success": True,
            "result_data": [{"content": "found"}],
        }],
        final_answer="done",
    )
    assert [event.type for event in trace.events] == ["tool_call", "tool_result", "final_answer"]
    assert trace.tool_calls[0].arguments == {"query": "risk"}


def test_trace_normalizer_accepts_provider_argument_json():
    trace = TraceNormalizer.normalize("case-1", [{
        "type": "function_call",
        "id": "call-1",
        "function": {"name": "doc_search", "arguments": '{"query":"risk"}'},
    }])
    assert trace.tool_calls[0].tool == "doc_search"
    assert trace.tool_calls[0].arguments["query"] == "risk"


@pytest.mark.asyncio
async def test_failure_injector_targets_exact_attempt():
    case = _case(
        max_tool_calls=2,
        failure={
            "tool": "doc_search",
            "attempt": 1,
            "error": "timeout",
            "expected_behavior": "retry_once",
        },
    )
    registry, _ = load_tool_registry(REGISTRY)
    executor = MockToolExecutor(registry, failure_injector=FailureInjector(case.failure_injections))
    first = await executor.execute("doc_search", {"query": "risk", "doc_id": "doc-1"})
    second = await executor.execute("doc_search", {"query": "risk", "doc_id": "doc-1"})
    assert first.error_type == "timeout"
    assert second.success


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_type", "status"),
    [
        ("timeout", "error"),
        ("500", "error"),
        ("429", "error"),
        ("empty_result", "empty"),
        ("invalid_result", "invalid"),
        ("permission_denied", "error"),
        ("resource_not_found", "error"),
    ],
)
async def test_failure_injector_supports_declared_error_catalog(error_type, status):
    case = _case(
        max_tool_calls=2,
        failure={
            "tool": "doc_search",
            "attempt": 1,
            "error": error_type,
            "expected_behavior": "retry_once",
        },
    )
    registry, _ = load_tool_registry(REGISTRY)
    executor = MockToolExecutor(registry, failure_injector=FailureInjector(case.failure_injections))
    result = await executor.execute("doc_search", {"query": "risk", "doc_id": "doc-1"})
    assert result.error_type == error_type
    assert result.status == status


def test_argument_grader_separates_schema_and_semantics():
    case = _case()
    trace = _trace([
        {"type": "tool_call", "call_id": "c1", "tool": "doc_search", "arguments": {"query": "risk", "doc_id": "wrong"}},
        {"type": "tool_result", "call_id": "c1", "tool": "doc_search", "status": "success"},
        {"type": "final_answer", "content": "done"},
    ])
    registry, _ = load_tool_registry(REGISTRY)
    grade = ArgumentGrader().grade(case, trace, registry)
    assert grade.metrics["argument_schema_valid"].value == 1.0
    assert grade.metrics["argument_semantic_correct"].value == 0.5
    assert grade.passed is False


def test_tool_selection_penalizes_extra_tool_but_not_expected_retry():
    case = _case(
        max_tool_calls=2,
        failure={
            "tool": "doc_search",
            "attempt": 1,
            "error": "timeout",
            "expected_behavior": "retry_once",
        },
    )
    retry_trace = _trace([
        {"type": "tool_call", "call_id": "c1", "tool": "doc_search", "arguments": {}},
        {"type": "tool_call", "call_id": "c2", "tool": "doc_search", "arguments": {}},
    ])
    retry_grade = ToolSelectionGrader().grade(case, retry_trace, {})
    assert retry_grade.metrics["tool_selection_exact_match"].value == 1.0
    assert retry_grade.metrics["duplicate_call_rate"].value == 0.0

    extra_trace = _trace([
        *(event.to_dict() for event in retry_trace.events),
        {"type": "tool_call", "call_id": "c3", "tool": "web_search"},
    ])
    extra_grade = ToolSelectionGrader().grade(case, extra_trace, {})
    assert extra_grade.passed is False
    assert extra_grade.metrics["unnecessary_call_rate"].numerator == 1


def test_dependency_grader_allows_parallel_siblings():
    case = _case(calls=[
        {"id": "parse", "tool": "doc_search", "depends_on": []},
        {"id": "ocr", "tool": "knowledge_search", "depends_on": ["parse"]},
        {"id": "asr", "tool": "web_search", "depends_on": ["parse"]},
    ])
    trace = _trace([
        {"type": "tool_call", "call_id": "c1", "tool": "doc_search"},
        {"type": "tool_result", "call_id": "c1", "tool": "doc_search", "status": "success"},
        {"type": "tool_call", "call_id": "c2", "tool": "web_search"},
        {"type": "tool_result", "call_id": "c2", "tool": "web_search", "status": "success"},
        {"type": "tool_call", "call_id": "c3", "tool": "knowledge_search"},
        {"type": "tool_result", "call_id": "c3", "tool": "knowledge_search", "status": "success"},
    ])
    grade = TrajectoryGrader().grade(case, trace, {})
    assert grade.metrics["dependency_pass"].value == 1.0


def test_clarification_grader_requires_fields_before_tool():
    case = _case(
        calls=[],
        should_call=False,
        clarification={"required": True, "required_fields": ["document_id"]},
    )
    trace = _trace([
        {"type": "clarification", "content": "哪份文档？", "missing_fields": ["document_id"]},
        {"type": "final_answer", "content": "等待文档"},
    ])
    assert ClarificationGrader().grade(case, trace, {}).passed is True


@pytest.mark.asyncio
async def test_oracle_runner_and_failure_grader_cover_retry_recovery():
    case = _case(
        max_tool_calls=2,
        failure={
            "tool": "doc_search",
            "attempt": 1,
            "error": "timeout",
            "expected_behavior": "retry_once",
        },
    )
    registry, _ = load_tool_registry(REGISTRY)
    executor = MockToolExecutor(registry, failure_injector=FailureInjector(case.failure_injections))
    trace = await OracleSmokeAgentRunner().run(case, executor)
    grade = FailureRecoveryGrader().grade(case, trace, registry)
    assert len(trace.tool_calls) == 2
    assert grade.passed is True
    assert grade.metrics["retry_recovery"].value == 1.0


@pytest.mark.asyncio
async def test_oracle_runner_and_graders_cover_fallback_recovery():
    case = _case(
        max_tool_calls=2,
        failure={
            "tool": "doc_search",
            "attempt": 1,
            "error": "500",
            "expected_behavior": "fallback",
            "fallback_tool": "knowledge_search",
        },
    )
    registry, _ = load_tool_registry(REGISTRY)
    executor = MockToolExecutor(registry, failure_injector=FailureInjector(case.failure_injections))
    trace = await OracleSmokeAgentRunner().run(case, executor)
    recovery = FailureRecoveryGrader().grade(case, trace, registry)
    selection = ToolSelectionGrader().grade(case, trace, registry)
    arguments = ArgumentGrader().grade(case, trace, registry)
    assert [call.tool for call in trace.tool_calls] == ["doc_search", "knowledge_search"]
    assert recovery.passed is True
    assert selection.passed is True
    assert arguments.passed is True


def test_gate_never_passes_oracle_or_missing_coverage():
    outcome = evaluate_release_gate(
        metrics={},
        coverage={"cases": 22, "no_tool_cases": 0},
        gates={
            "integrity": {"require_non_oracle": True},
            "coverage": {"cases": 20, "no_tool_cases": 5},
            "metrics": {},
        },
        runner_mode="oracle_smoke",
    )
    assert outcome.decision == "INSUFFICIENT_EVIDENCE"


def test_gate_blocks_measured_regression_and_passes_good_metrics():
    gates = {
        "integrity": {"require_non_oracle": True},
        "coverage": {"cases": 1},
        "metrics": {"task_success": {"min": 0.8}},
    }
    blocked = evaluate_release_gate(
        metrics={"task_success": {"value": 0.7}},
        coverage={"cases": 1},
        gates=gates,
        runner_mode="recorded_trace",
    )
    passed = evaluate_release_gate(
        metrics={"task_success": {"value": 0.9}},
        coverage={"cases": 1},
        gates=gates,
        runner_mode="recorded_trace",
    )
    assert blocked.decision == "BLOCK"
    assert passed.decision == "PASS"


@pytest.mark.asyncio
async def test_project_oracle_baseline_is_reproducible():
    runner = ToolCallingEvalRunner(
        dataset_path=DATASET,
        registry_path=REGISTRY,
        gates_path=GATES,
        lock_path=LOCK,
        agent_runner=OracleSmokeAgentRunner(),
    )
    report = await runner.run()
    assert report["coverage"] == {
        "cases": 22,
        "positive_cases": 22,
        "no_tool_cases": 0,
        "multi_tool_cases": 10,
        "dependency_cases": 3,
        "clarification_cases": 0,
        "failure_cases": 0,
    }
    assert report["metrics"]["tool_selection_exact_match"]["value"] == 1.0
    assert report["gate"]["decision"] == "INSUFFICIENT_EVIDENCE"


@pytest.mark.asyncio
async def test_lock_mismatch_fails_closed(tmp_path):
    bad_lock = tmp_path / "lock.json"
    bad_lock.write_text(json.dumps({
        "dataset_sha256": "bad",
        "tool_registry_sha256": "bad",
        "case_count": 22,
    }), encoding="utf-8")
    runner = ToolCallingEvalRunner(
        dataset_path=DATASET,
        registry_path=REGISTRY,
        gates_path=GATES,
        lock_path=bad_lock,
        agent_runner=OracleSmokeAgentRunner(),
    )
    with pytest.raises(ValueError, match="lock mismatch"):
        await runner.run()
