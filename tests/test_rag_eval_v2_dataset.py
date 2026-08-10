from __future__ import annotations

import json

import pytest

from scripts.build_rag_eval_v2_dataset import (
    load_reviewed_queries,
    stratified_split,
    write_frozen_splits,
)


def _rows():
    states = ("sufficient", "insufficient", "conflict", "unsupported_scope")
    modalities = ("pdf", "docx", "xlsx")
    types = ("exact_term", "semantic", "cross_document")
    return [
        {
            "id": f"real-{index:03d}",
            "query": f"sanitized query {index}",
            "type": types[index % len(types)],
            "tenant_id": f"tenant-{index % 3}",
            "modality": modalities[index % len(modalities)],
            "answerability": states[index % len(states)],
            "source": "sanitized_real_query",
            "sanitization_reviewed_by": "privacy-reviewer",
            "gold_doc_ids": [f"doc-{index}"] if states[index % len(states)] == "sufficient" else [],
            "gold_facts": [f"fact-{index}"],
        }
        for index in range(200)
    ]


def test_rag_eval_v2_builder_freezes_expected_splits_and_hashes(tmp_path):
    source = tmp_path / "reviewed.jsonl"
    source.write_text(
        "".join(json.dumps(row) + "\n" for row in _rows()), encoding="utf-8"
    )

    splits = stratified_split(load_reviewed_queries(source))
    manifest_path = write_frozen_splits(splits, tmp_path / "frozen")

    assert {name: len(rows) for name, rows in splits.items()} == {
        "calibration": 80,
        "validation": 40,
        "holdout": 80,
    }
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest["splits"]["holdout"]["sha256"]) == 64


def test_rag_eval_v2_builder_rejects_raw_identity_fields(tmp_path):
    source = tmp_path / "bad.jsonl"
    row = _rows()[0]
    row["user_id"] = "raw-user"
    source.write_text(json.dumps(row) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="forbidden raw fields"):
        load_reviewed_queries(source)
