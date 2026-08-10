from __future__ import annotations

from scripts.generate_topk_challenge_bench import MODALITIES, _questions, build_challenge_packs


def test_challenge_bench_has_all_required_evidence_complexities():
    packs = build_challenge_packs()
    questions = _questions(packs[0])

    assert len(packs) == 3
    assert set(MODALITIES) == {"pdf_native", "docx", "xlsx"}
    assert {question["complexity"] for question in questions} == {
        "single_chunk", "multi_chunk", "cross_section", "no_answer"
    }
    cross = next(question for question in questions if question["complexity"] == "cross_section")
    multi = next(question for question in questions if question["complexity"] == "multi_chunk")
    assert len(multi["evidence_keys"]) == 3
    assert len(cross["evidence_keys"]) == 5
