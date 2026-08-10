"""Optional DeepEval 4 adapter for exported VideoBrief conversations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence


CONVERSATION_SCHEMA = "videobrief-memory-conversations-v1"


def load_conversations(path: str | Path) -> List[Dict[str, Any]]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schema_version") != CONVERSATION_SCHEMA:
        raise ValueError("unsupported VideoBrief memory conversation dataset")
    rows = payload.get("conversations")
    if not isinstance(rows, list) or not rows:
        raise ValueError("conversation dataset must contain non-empty conversations")
    result = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("case_id"):
            raise ValueError("each conversation needs a case_id")
        turns = row.get("turns")
        if not isinstance(turns, list) or len(turns) < 2:
            raise ValueError(f"{row.get('case_id')}: at least two turns are required")
        for turn in turns:
            if turn.get("role") not in {"user", "assistant"} or not str(turn.get("content") or "").strip():
                raise ValueError(f"{row.get('case_id')}: invalid role/content")
        result.append(dict(row))
    return result


def build_deepeval_cases(rows: Sequence[Dict[str, Any]]) -> list[Any]:
    try:
        from deepeval.test_case import ConversationalTestCase, Turn
    except ImportError as exc:
        raise RuntimeError(
            "DeepEval is optional; install requirements-evaluation.txt before running this adapter"
        ) from exc
    return [
        ConversationalTestCase(
            turns=[Turn(role=turn["role"], content=str(turn["content"])) for turn in row["turns"]]
        )
        for row in rows
    ]


def run_knowledge_retention(
    rows: Sequence[Dict[str, Any]],
    *,
    threshold: float = 0.8,
    model: Optional[Any] = None,
) -> Any:
    try:
        from deepeval import evaluate
        from deepeval.metrics import KnowledgeRetentionMetric
    except ImportError as exc:
        raise RuntimeError(
            "DeepEval is optional; install requirements-evaluation.txt before running this adapter"
        ) from exc
    kwargs: Dict[str, Any] = {"threshold": float(threshold)}
    if model is not None:
        kwargs["model"] = model
    metric = KnowledgeRetentionMetric(**kwargs)
    return evaluate(test_cases=build_deepeval_cases(rows), metrics=[metric])

