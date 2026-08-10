#!/usr/bin/env python3
"""Build the independent Evo Eval V3 calibration and frozen validation sets.

Both splits are synthetic and therefore never qualify as the real-query
Release set. Validation is selection-ineligible and has a one-run ledger gate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence


SCHEMA_VERSION = "docflow-evo-eval-v3"
CASES_PER_CATEGORY = 20
CATEGORIES = (
    "late_position_evidence",
    "long_turn_coreference",
    "query_paraphrase",
    "same_stream_different_subject",
    "authority_update",
    "historical_as_of",
    "multi_evidence",
    "missing_subject_fallback",
)


def _segment(
    segment_id: str,
    order: int,
    text: str,
    base_score: float,
    *,
    grade: int = 0,
    role: str = "irrelevant",
    metadata: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    return {
        "segment_id": segment_id,
        "order": int(order),
        "text": text,
        "base_score": round(float(base_score), 4),
        "relevance_grade": int(grade),
        "gold_role": role,
        "metadata": dict(metadata or {}),
    }


def _group(stream_id: str, segments: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "stream_id": stream_id,
        "segments": list(segments),
        "candidate_ids": [str(segment["segment_id"]) for segment in segments],
    }


def _case(
    *,
    split: str,
    category: str,
    number: int,
    surface: str,
    query: str,
    temporal_target: str,
    groups: Sequence[Dict[str, Any]],
    return_budget: int = 3,
    order_sensitive: bool = False,
) -> Dict[str, Any]:
    segments = [segment for group in groups for segment in group["segments"]]
    answer_ids = [str(row["segment_id"]) for row in segments if row["gold_role"] == "answer"]
    supporting_ids = [str(row["segment_id"]) for row in segments if row["gold_role"] == "support"]
    stale_ids = [str(row["segment_id"]) for row in segments if row["gold_role"] == "stale"]
    irrelevant_ids = [str(row["segment_id"]) for row in segments if row["gold_role"] == "irrelevant"]
    if not answer_ids:
        raise ValueError("every Evo Eval V3 case requires an answer")
    return {
        "schema_version": SCHEMA_VERSION,
        "case_id": f"EVO-V3-{split[:3].upper()}-{category.upper()}-{number:03d}",
        "split": split,
        "synthetic": True,
        "selection_eligible": split == "calibration",
        "category": category,
        "surface": surface,
        "query": query,
        "temporal_target": temporal_target,
        "return_budget": int(return_budget),
        "order_sensitive": bool(order_sensitive),
        "groups": list(groups),
        "answer_ids": answer_ids,
        "supporting_ids": supporting_ids,
        "relevant_ids": answer_ids + supporting_ids,
        "stale_ids": stale_ids,
        "irrelevant_ids": irrelevant_ids,
        "expected_latest_id": answer_ids[0] if temporal_target == "latest" else "",
    }


def _late_position_evidence(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"lp-{split[:3]}-{number:02d}"
    policy = f"POL-{offset + number:04d}"
    days = 2 + (number % 7)
    padding = "Background review notes contain no deadline. " * (55 + number % 5)
    segments = [
        _segment(f"{prefix}-0", 0, f"A different policy uses a 30-day cycle, not {policy}.", 0.96),
        _segment(f"{prefix}-1", 1, f"{policy} governs high-risk supplier approval.", 0.89, grade=1, role="support"),
        _segment(
            f"{prefix}-2", 2,
            padding + f" Final controlling clause: {policy} approval must finish within {days} business days.",
            0.84, grade=2, role="answer",
        ),
        _segment(f"{prefix}-3", 3, "The glossary only defines business-day holidays.", 0.72),
    ]
    return _case(
        split=split, category="late_position_evidence", number=number, surface="document",
        query=f"How many business days does {policy} allow for approval?",
        temporal_target="semantic", groups=[_group(f"document:{prefix}", segments)],
    )


def _long_turn_coreference(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"lc-{split[:3]}-{number:02d}"
    project = f"PRJ-{offset + number:04d}"
    window = 3 + number % 6
    middle = "The discussion compares audit roles, escalation paths, and unrelated schedules. " * 45
    segments = [
        _segment(f"{prefix}-0", 0, "A legacy training deck mentions a ten-day approval window.", 0.95),
        _segment(f"{prefix}-1", 1, f"{project} defines the exceptional-change procedure.", 0.90, grade=1, role="support"),
        _segment(
            f"{prefix}-2", 2,
            f"User: For {project}, call the exceptional-change procedure 'the blue path'.\n"
            + middle
            + f"Assistant: After its security review, that blue path has an approval window of {window} business days.",
            0.83, grade=2, role="answer",
        ),
        _segment(f"{prefix}-3", 3, "Routine changes follow a separate filing workflow.", 0.74),
    ]
    return _case(
        split=split, category="long_turn_coreference", number=number, surface="agent_memory",
        query=f"After security review, how long is the blue path for {project}?",
        temporal_target="semantic", groups=[_group(f"memory:eval:user:{prefix}", segments)],
    )


def _query_paraphrase(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"qp-{split[:3]}-{number:02d}"
    service = f"SVC-{offset + number:04d}"
    region = ["Frankfurt", "Singapore", "Toronto", "Sydney"][number % 4]
    query = (
        f"Which location now handles all live requests for {service}?"
        if number % 2 else f"{service} 的线上流量如今全部落在哪个站点？"
    )
    segments = [
        _segment(f"{prefix}-0", 0, "An old architecture sample routes traffic to London.", 0.95),
        _segment(f"{prefix}-1", 1, f"{service} completed its production migration.", 0.89, grade=1, role="support"),
        _segment(
            f"{prefix}-2", 2,
            f"Every live request for {service} is served from {region}; {service} 的全部线上请求均由 {region} 站点处理。",
            0.84, grade=2, role="answer",
        ),
        _segment(f"{prefix}-3", 3, "Disaster-recovery traffic is tested monthly.", 0.73),
    ]
    return _case(
        split=split, category="query_paraphrase", number=number, surface="document",
        query=query, temporal_target="semantic", groups=[_group(f"document:{prefix}", segments)],
    )


def _same_stream_different_subject(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"ss-{split[:3]}-{number:02d}"
    target = f"T-{offset + 1000 + number}"
    other = f"T-{offset + 3000 + number}"
    segments = [
        _segment(
            f"{prefix}-0", 0, f"Ticket {target} status was processing.", 0.97,
            role="stale", metadata={"ticket_id": target, "status": "superseded"},
        ),
        _segment(
            f"{prefix}-1", 1, f"Ticket {other} current status is completed.", 0.93,
            metadata={"ticket_id": other, "status": "current"},
        ),
        _segment(
            f"{prefix}-2", 2, f"Ticket {target} received a new failure trace.", 0.78,
            grade=1, role="support", metadata={"ticket_id": target},
        ),
        _segment(
            f"{prefix}-3", 3, f"Ticket {target} current status is reopened after reproduction.", 0.82,
            grade=2, role="answer", metadata={"ticket_id": target, "status": "current"},
        ),
    ]
    return _case(
        split=split, category="same_stream_different_subject", number=number, surface="agent_memory",
        query=f"What is the latest status of ticket {target}?", temporal_target="latest",
        groups=[_group(f"memory:eval:user:mixed:{prefix}", segments)],
    )


def _authority_update(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"au-{split[:3]}-{number:02d}"
    fact_key = f"timeout-{offset + number:04d}"
    seconds = 5 + number % 8
    segments = [
        _segment(
            f"{prefix}-0", 0, "The old effective timeout was 30 seconds.", 0.97,
            role="stale", metadata={"fact_key": fact_key, "status": "superseded"},
        ),
        _segment(
            f"{prefix}-1", 1, "A draft suggested a 20-second timeout but was never approved.", 0.93,
            role="stale", metadata={"fact_key": fact_key, "status": "draft"},
        ),
        _segment(
            f"{prefix}-2", 2, "Production probes validated the replacement timeout configuration.", 0.82,
            grade=1, role="support", metadata={"fact_key": fact_key},
        ),
        _segment(f"{prefix}-3", 3, "A dashboard color was also changed.", 0.70),
        _segment(
            f"{prefix}-4", 4, f"The request timeout is {seconds} seconds in the production configuration.", 0.86,
            grade=2, role="answer", metadata={"fact_key": fact_key},
        ),
    ]
    return _case(
        split=split, category="authority_update", number=number, surface="document",
        query=f"What is the latest effective request timeout for {fact_key}?",
        temporal_target="latest", groups=[_group(f"document:{prefix}", segments)],
        order_sensitive=True,
    )


def _historical_as_of(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"ha3-{split[:3]}-{number:02d}"
    entity = f"DEP-{offset + number:04d}"
    day = 8 + number % 10
    segments = [
        _segment(
            f"{prefix}-0", 0, f"2026-03-01: {entity} entered review.", 0.80,
            grade=1, role="support", metadata={"entity_id": entity, "created_at": "2026-03-01"},
        ),
        _segment(
            f"{prefix}-1", 1, f"2026-03-{day:02d}: {entity} status was waiting for approval.", 0.85,
            grade=2, role="answer", metadata={"entity_id": entity, "created_at": f"2026-03-{day:02d}"},
        ),
        _segment(
            f"{prefix}-2", 2, f"2026-04-01: {entity} approval completed.", 0.94,
            metadata={"entity_id": entity, "created_at": "2026-04-01"},
        ),
        _segment(
            f"{prefix}-3", 3, f"{entity} current status is deployed.", 0.97,
            metadata={"entity_id": entity, "created_at": "2026-05-01", "status": "current"},
        ),
    ]
    return _case(
        split=split, category="historical_as_of", number=number, surface="document",
        query=f"As of 2026-03-{day:02d}, what was the status of {entity}?",
        temporal_target="as_of", groups=[_group(f"document:{prefix}", segments)],
    )


def _multi_evidence(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"me-{split[:3]}-{number:02d}"
    control = f"CTL-{offset + number:04d}"
    days = 4 + number % 5
    segments = [
        _segment(f"{prefix}-0", 0, "An unrelated control requires a 30-day archive.", 0.96),
        _segment(f"{prefix}-1", 1, f"{control} applies to regulated exports.", 0.91, grade=1, role="support"),
        _segment(f"{prefix}-2", 2, f"The approval limit under {control} is {days} business days.", 0.85, grade=2, role="answer"),
        _segment(f"{prefix}-3", 3, f"Security review must precede the {control} approval clock.", 0.78, grade=1, role="support"),
        _segment(f"{prefix}-4", 4, "The appendix contains formatting examples.", 0.70),
    ]
    return _case(
        split=split, category="multi_evidence", number=number, surface="document",
        query=f"For {control}, what review is required and how long is approval?",
        temporal_target="semantic", groups=[_group(f"document:{prefix}", segments)],
    )


def _missing_subject_fallback(split: str, number: int, offset: int) -> Dict[str, Any]:
    prefix = f"mf-{split[:3]}-{number:02d}"
    place = ["north zone", "west zone", "green zone", "coastal zone"][number % 4]
    segments = [
        _segment(f"{prefix}-0", 0, "A generic note says the previous route used the central zone.", 0.90),
        _segment(f"{prefix}-1", 1, "The conversation discusses the user's delivery routing choice.", 0.85, grade=1, role="support"),
        _segment(f"{prefix}-2", 2, f"The user now wants deliveries routed through the {place}.", 0.96, grade=2, role="answer"),
        _segment(f"{prefix}-3", 3, "No stable entity key was recorded for this conversation.", 0.75),
    ]
    return _case(
        split=split, category="missing_subject_fallback", number=number, surface="agent_memory",
        query="Where does the user currently want deliveries routed?",
        temporal_target="latest", groups=[_group(f"memory:eval:user:{prefix}", segments)],
    )


BUILDERS = (
    _late_position_evidence,
    _long_turn_coreference,
    _query_paraphrase,
    _same_stream_different_subject,
    _authority_update,
    _historical_as_of,
    _multi_evidence,
    _missing_subject_fallback,
)


def build_split(split: str) -> List[Dict[str, Any]]:
    if split not in {"calibration", "validation"}:
        raise ValueError("split must be calibration or validation")
    offset = 0 if split == "calibration" else 5000
    rows = [
        builder(split, number, offset)
        for builder in BUILDERS
        for number in range(1, CASES_PER_CATEGORY + 1)
    ]
    if len(rows) != 160 or len({row["case_id"] for row in rows}) != 160:
        raise AssertionError("Evo Eval V3 split shape changed")
    return rows


def _write_jsonl(path: Path, rows: Iterable[Dict[str, Any]]) -> str:
    payload = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\r\n" for row in rows)
    encoded = payload.encode("utf-8")
    path.write_bytes(encoded)
    return hashlib.sha256(encoded).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", default="evaluation/evo_eval_v3")
    args = parser.parse_args()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    manifests: Dict[str, Dict[str, Any]] = {}
    for split in ("calibration", "validation"):
        rows = build_split(split)
        path = output_dir / f"{split}.jsonl"
        digest = _write_jsonl(path, rows)
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "split": split,
            "synthetic": True,
            "release_score_eligible": False,
            "parameter_selection_eligible": split == "calibration",
            "formal_candidate_run_limit": 1 if split == "validation" else None,
            "case_count": len(rows),
            "category_counts": {category: CASES_PER_CATEGORY for category in CATEGORIES},
            "dataset_path": path.as_posix(),
            "dataset_sha256": digest,
            "v2_validation_reused": False,
            "real_query_release_status": "blocked_missing_frozen_real_queries",
        }
        (output_dir / f"{split}.manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        manifests[split] = manifest
    print(json.dumps(manifests, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
