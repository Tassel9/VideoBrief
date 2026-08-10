from __future__ import annotations

from pathlib import Path

import pytest

from evaluation.harness.gate import GateEngine
from evaluation.harness.impact import ImpactAnalyzer
from evaluation.harness.models import (
    ChangeSet,
    EvalDescriptor,
    EvalExecutionResult,
    EvalPlan,
    EvalSelection,
    GateDecision,
)
from evaluation.harness.registry import EvalRegistry, EvalRegistryError
from evaluation.harness.runner import CommandEvalRunner


ROOT = Path(__file__).resolve().parents[1]


def _descriptor(eval_id: str, *, required: bool = True, gates=None) -> EvalDescriptor:
    return EvalDescriptor(
        eval_id=eval_id,
        version="1",
        owner="owner",
        capabilities=("test",),
        command=("${PYTHON}", "-c", "print('ok')"),
        timeout_seconds=10,
        dataset_hash="sha256:" + "0" * 64,
        scorer_version="scorer-v1",
        required=required,
        gates=gates or {},
    )


def test_repository_registry_and_impact_rules_load_and_select_expected_evals():
    registry = EvalRegistry.load(ROOT / "config/harness/evals.yaml")
    analyzer = ImpactAnalyzer.load(registry, ROOT / "config/harness/impact_rules.yaml")
    plan = analyzer.analyze(
        ChangeSet.from_files(["agents/harness/runtime.py", "memory/namespace.py"])
    )
    assert {"harness_contract", "memory_isolation"} <= set(plan.eval_ids)
    assert plan.unknown_high_risk_files == ()


def test_unknown_executable_change_selects_security_fallback():
    registry = EvalRegistry.load(ROOT / "config/harness/evals.yaml")
    analyzer = ImpactAnalyzer.load(registry, ROOT / "config/harness/impact_rules.yaml")
    plan = analyzer.analyze(ChangeSet.from_files(["new_runtime/unsafe.py"]))
    assert plan.eval_ids == ("security_fallback",)
    assert plan.unknown_high_risk_files == ("new_runtime/unsafe.py",)


def test_registry_rejects_duplicates_and_unbound_dataset():
    descriptor = _descriptor("one")
    with pytest.raises(EvalRegistryError, match="duplicate"):
        EvalRegistry([descriptor, descriptor])
    with pytest.raises(EvalRegistryError, match="dataset_hash"):
        EvalRegistry([
            EvalDescriptor(**{**descriptor.__dict__, "dataset_hash": "latest"})
        ])


def test_gate_blocks_regression_and_does_not_treat_infra_failure_as_pass():
    registry = EvalRegistry([_descriptor("quality", gates={"score": {"min_delta": -0.01}})])
    plan = EvalPlan(
        changes=ChangeSet.from_files(["x.py"]),
        selections=(EvalSelection("quality", True, ("test",)),),
    )
    blocked = GateEngine(registry).evaluate(
        plan,
        baseline={"quality": EvalExecutionResult("quality", True, 10, {"score": 0.9})},
        candidate={"quality": EvalExecutionResult("quality", True, 10, {"score": 0.8})},
        integrity_verified=True,
    )
    assert blocked.decision == GateDecision.BLOCK

    insufficient = GateEngine(registry).evaluate(
        plan,
        baseline={"quality": EvalExecutionResult("quality", True, 10, {"score": 0.9})},
        candidate={
            "quality": EvalExecutionResult(
                "quality", False, 0, infrastructure_error="runner unavailable"
            )
        },
        integrity_verified=True,
    )
    assert insufficient.decision == GateDecision.INSUFFICIENT_EVIDENCE


def test_integrity_surface_requires_independent_verification():
    registry = EvalRegistry([_descriptor("eval_integrity")])
    plan = EvalPlan(
        changes=ChangeSet.from_files(["evaluation/harness/gate.py"]),
        selections=(EvalSelection("eval_integrity", True, ("integrity",)),),
        integrity_sensitive=True,
    )
    result = EvalExecutionResult("eval_integrity", True, 1)
    report = GateEngine(registry).evaluate(
        plan,
        baseline={"eval_integrity": result},
        candidate={"eval_integrity": result},
        integrity_verified=False,
    )
    assert report.decision == GateDecision.BLOCK


def test_runner_requires_isolated_roots(tmp_path):
    registry = EvalRegistry([_descriptor("one")])
    plan = EvalPlan(
        changes=ChangeSet.from_files(["x.py"]),
        selections=(EvalSelection("one", True, ("test",)),),
    )
    with pytest.raises(ValueError, match="isolated"):
        CommandEvalRunner(registry).run_pair(
            plan, baseline_root=tmp_path, candidate_root=tmp_path
        )
