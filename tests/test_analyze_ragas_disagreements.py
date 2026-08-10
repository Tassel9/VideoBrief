from pathlib import Path

from scripts.analyze_ragas_disagreements import (
    build_audit,
    diagnose_case,
    metric_value,
    render_markdown,
)


def _row(
    *,
    case_id="case-1",
    modality="docx",
    question="负责人和区域是什么？",
    answer="负责人是张三，但不同记录之间可能无法关联。",
    facts=("owner=张三", "region=华南"),
    ragas_faith=0.2,
    ragas_factual=0.3,
    semantic_faith=1.0,
    semantic_accuracy=1.0,
    project_accuracy=1.0,
):
    def score(value):
        return {"status": "measured", "value": value, "numerator": value, "denominator": 1}

    return {
        "case": {
            "case_id": case_id,
            "modality": modality,
            "question": question,
            "answer_type": "text",
            "gold_answers": ["张三，华南"],
            "gold_facts": list(facts),
        },
        "observation": {"answer": answer, "retrieved": [], "semantic_judge": {}},
        "scores": {
            "ragas_faithfulness": score(ragas_faith),
            "ragas_factual_correctness": score(ragas_factual),
            "semantic_faithfulness": score(semantic_faith),
            "semantic_answer_accuracy": score(semantic_accuracy),
            "answer_accuracy": score(project_accuracy),
        },
    }


def test_metric_value_respects_not_applicable_status():
    row = _row()
    row["scores"]["ragas_faithfulness"] = {"status": "not_applicable", "value": 0.9}

    assert metric_value(row, "ragas_faithfulness") is None


def test_cross_field_case_is_flagged_as_caveat_and_disagreement():
    diagnosis = diagnose_case(_row())

    assert diagnosis["primary_cause"] == "cross_field_association_caveat"
    assert "semantic_ragas_faithfulness_disagreement" in diagnosis["flags"]
    assert "factual_reference_mismatch_risk" in diagnosis["flags"]


def test_project_accuracy_false_positive_is_reported():
    row = _row(
        answer="现有证据无法确认负责人。候选值可能是张三。",
        semantic_faith=0.0,
        semantic_accuracy=0.0,
        project_accuracy=1.0,
    )

    diagnosis = diagnose_case(row)

    assert diagnosis["primary_cause"] == "generator_over_refusal"
    assert "project_accuracy_false_positive" in diagnosis["flags"]


def test_build_audit_ranks_lowest_and_excludes_not_applicable():
    low = _row(case_id="low", ragas_faith=0.1)
    high = _row(case_id="high", ragas_faith=0.8)
    not_applicable = _row(case_id="na", ragas_faith=0.0)
    not_applicable["scores"]["ragas_faithfulness"] = {
        "status": "not_applicable",
        "value": None,
    }

    audit = build_audit(
        [high, not_applicable, low],
        source=Path("cases.jsonl"),
        limit=1,
        faithfulness_threshold=0.5,
    )

    assert audit["ragas_faithfulness_applicable_count"] == 2
    assert audit["ragas_faithfulness_not_applicable_count"] == 1
    assert audit["low_cases"][0]["case_id"] == "low"


def test_render_markdown_reports_cleared_repair_targets_dynamically():
    row = _row(
        answer="张三负责华南。",
        ragas_faith=0.8,
        ragas_factual=1.0,
        semantic_faith=1.0,
        semantic_accuracy=1.0,
        project_accuracy=1.0,
    )
    audit = build_audit(
        [row],
        source=Path("cases.jsonl"),
        limit=1,
        faithfulness_threshold=0.5,
    )

    report = render_markdown(audit)

    assert "修复目标已经清零" in report
    assert "仍检测到真实的代理提前终止" not in report
