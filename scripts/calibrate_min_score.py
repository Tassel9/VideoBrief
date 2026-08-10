#!/usr/bin/env python3
"""Recommend RAG_MIN_SIMILARITY_SCORE from a retrieval/RAG evaluation report."""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any, Dict, List


def _load(path: str) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _case_hit(row: Dict[str, Any]) -> bool:
    expected = set(row.get("expected_doc_ids") or [])
    retrieved = set(row.get("retrieved_doc_ids") or [])
    if expected and expected & retrieved:
        return True
    return bool(row.get("hit"))


def _best_relevant_score(row: Dict[str, Any]) -> float:
    expected = set(row.get("expected_doc_ids") or [])
    retrieved = row.get("retrieved_doc_ids") or []
    scores = row.get("retrieved_scores") or row.get("top_scores") or []
    relevant_scores = [
        float(score)
        for doc_id, score in zip(retrieved, scores)
        if doc_id in expected
    ]
    if relevant_scores:
        return max(relevant_scores)
    return float(max(scores)) if scores else 0.0


def recommend_threshold(report: Dict[str, Any], floor: float = 0.05, ceiling: float = 0.8) -> Dict[str, Any]:
    hit_scores: List[float] = []
    miss_scores: List[float] = []
    for row in report.get("per_case") or []:
        scores = row.get("retrieved_scores") or row.get("top_scores") or []
        if not scores:
            continue
        if _case_hit(row):
            hit_scores.append(_best_relevant_score(row))
        else:
            miss_scores.append(float(max(scores)))

    if hit_scores:
        low_hit = min(hit_scores)
        p10 = statistics.quantiles(hit_scores, n=10)[0] if len(hit_scores) >= 10 else low_hit
        recommended = min(max(min(low_hit, p10) * 0.9, floor), ceiling)
    else:
        recommended = floor

    return {
        "recommended_min_score": round(recommended, 4),
        "hit_case_count": len(hit_scores),
        "miss_case_count": len(miss_scores),
        "min_hit_score": round(min(hit_scores), 4) if hit_scores else None,
        "median_hit_score": round(statistics.median(hit_scores), 4) if hit_scores else None,
        "max_miss_score": round(max(miss_scores), 4) if miss_scores else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Calibrate RAG_MIN_SIMILARITY_SCORE")
    parser.add_argument("--eval-report", required=True, help="retrieval or rag quant JSON report")
    parser.add_argument("--output", default=None, help="optional JSON output path")
    args = parser.parse_args()

    result = recommend_threshold(_load(args.eval_report))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
