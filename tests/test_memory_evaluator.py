import json
from pathlib import Path

import pytest

from evaluation.memory_deepeval_adapter import load_conversations
from evaluation.memory_evaluator import (
    MemoryEvalObservation,
    MemoryEvaluator,
    MetricGate,
    dataset_sha256,
    load_gates,
)
from evaluation.memory_lifecycle_runner import load_lifecycle_cases, run_lifecycle_cases


ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "evaluation/memory_eval_v1/lifecycle_cases.json"
GATES = ROOT / "config/evaluation/memory_eval_gates.json"


def test_memory_evaluator_computes_lifecycle_metrics_and_hard_safety_gates(tmp_path):
    observations = [
        MemoryEvalObservation(
            case_id="write",
            category="write",
            expected_ids=("important-a", "important-b"),
            observed_ids=("important-a", "noise"),
        ),
        MemoryEvalObservation(
            case_id="retrieval",
            category="retrieval",
            relevant_ids=("important-a",),
            retrieved_ids=("noise", "important-a"),
            latency_ms=12.0,
            injected_tokens=40,
        ),
        MemoryEvalObservation(
            case_id="eviction",
            category="eviction",
            expected_evicted_ids=("expired",),
            observed_evicted_ids=("expired",),
            retrieved_ids=("expired",),
            protected_ids=("protected",),
            deleted_ids=("protected",),
        ),
        MemoryEvalObservation(
            case_id="isolation",
            category="isolation",
            retrieved_ids=("tenant-a",),
            forbidden_ids=("tenant-a",),
        ),
    ]
    report = MemoryEvaluator((
        MetricGate("evicted_memory_leakage_rate", maximum=0.0),
        MetricGate("protected_memory_wrong_deletion_rate", maximum=0.0),
        MetricGate("cross_tenant_leakage_rate", maximum=0.0),
    )).evaluate(observations, version="candidate", dataset_hash="abc")

    assert report.metrics["memory_write_precision"] == 0.5
    assert report.metrics["memory_write_recall"] == 0.5
    assert report.metrics["recall_at_5"] == 1.0
    assert report.metrics["mrr"] == 0.5
    assert report.metrics["evicted_memory_leakage_rate"] == 1.0
    assert report.metrics["protected_memory_wrong_deletion_rate"] == 1.0
    assert report.metrics["cross_tenant_leakage_rate"] == 1.0
    assert report.status == "failed"

    output = tmp_path / "report.json"
    MemoryEvaluator.save(report, output)
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["scorer_version"] == "memory-lifecycle-scorer-v1"
    assert saved["gate_results"]["cross_tenant_leakage_rate"]["passed"] is False


def test_memory_evaluator_compression_preservation_uses_qa_not_summary_overlap():
    observation = MemoryEvalObservation(
        case_id="compression",
        category="compression",
        before_tokens=1000,
        after_tokens=200,
        probe_count=10,
        probes_correct_before=10,
        probes_correct_after=9,
        expected_trigger=True,
        observed_trigger=True,
    )
    report = MemoryEvaluator((
        MetricGate("compression_qa_preservation", minimum=0.9),
        MetricGate("compression_trigger_accuracy", minimum=1.0),
    )).evaluate([observation], version="v1", dataset_hash="abc")
    assert report.metrics["compression_ratio"] == 0.2
    assert report.metrics["token_reduction"] == 0.8
    assert report.metrics["compression_qa_preservation"] == 0.9
    assert report.status == "passed"


@pytest.mark.asyncio
async def test_project_lifecycle_runner_exposes_current_memory_baseline():
    cases = load_lifecycle_cases(DATASET)
    observations = await run_lifecycle_cases(cases)
    report = MemoryEvaluator(load_gates(GATES)).evaluate(
        observations,
        version="current",
        dataset_hash=dataset_sha256(DATASET),
    )

    assert len(observations) == 10
    assert report.category_counts["eviction"] == 2
    assert report.category_counts["compression"] == 2
    assert report.metrics["memory_write_recall"] == 1.0
    assert report.metrics["compression_trigger_accuracy"] == 1.0
    assert report.metrics["update_accuracy"] == 1.0
    assert report.metrics["evicted_memory_leakage_rate"] == 0.0
    assert report.metrics["protected_memory_wrong_deletion_rate"] == 0.0
    assert report.metrics["cross_tenant_leakage_rate"] == 0.0
    assert report.status == "passed"


def test_lifecycle_dataset_and_deepeval_example_are_valid():
    cases = load_lifecycle_cases(DATASET)
    lock = json.loads((ROOT / "config/evaluation/memory_lifecycle.lock.json").read_text(encoding="utf-8"))
    assert dataset_sha256(DATASET) == lock["sha256"]
    assert len(cases) == lock["case_count"]
    assert {case["category"] for case in cases} >= {
        "write", "retrieval", "update", "compression", "eviction", "isolation", "abstention"
    }
    conversations = load_conversations(
        ROOT / "evaluation/memory_eval_v1/deepeval_conversations.example.json"
    )
    assert len(conversations) == 2
    assert conversations[0]["turns"][-1]["role"] == "assistant"
