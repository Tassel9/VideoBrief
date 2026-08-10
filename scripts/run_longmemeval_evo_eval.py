#!/usr/bin/env python3
"""Turn-faithful, body-free EvoMemory diagnostics on LongMemEval.

The public benchmark is diagnostic-only after V2 exposure. Retrieval never
receives gold labels; ``has_answer`` is read only by metric helpers after the
single Evo request has been assembled and executed.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import random
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import httpx


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.embedding_factory import HashEmbeddingFunction, create_embedding_function
from core.evo_reranker import (
    EvoGroup,
    EvoRerankConfig,
    EvoRerankerClient,
    EvoSegment,
    _estimate_tokens,
)
from evaluation.retrieval_metrics import mrr, recall_at_k
from mcp.bm25_index import _chinese_tokenize
from scripts.prepare_longmemeval import validate_rows
from scripts.run_evo_rerank_eval import VARIANTS, _rank_variant


MAX_INDEX_CHARS = 2048
MAX_REQUEST_TOKENS = 11800
MAX_CANDIDATE_TOKENS = 256
MAX_CONTEXT_TOKENS = 128
MAX_TURN_CANDIDATES = 32
MAX_SEGMENTS = 64


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _mean(values: Iterable[float]) -> float:
    rows = list(values)
    return statistics.fmean(rows) if rows else 0.0


def _normalize(values: Sequence[float]) -> List[float]:
    if not values:
        return []
    low, high = min(values), max(values)
    if high - low <= 1e-12:
        return [0.5 for _ in values]
    return [(value - low) / (high - low) for value in values]


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    numerator = sum(a * b for a, b in zip(left, right))
    denominator = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return numerator / denominator if denominator else 0.0


def _turn_id(session_id: str, pair_index: int) -> str:
    return f"{session_id}:turn:{pair_index}"


def _paired_turn_text(messages: Sequence[Dict[str, Any]], start: int) -> str:
    user = messages[start]
    assistant = messages[start + 1] if start + 1 < len(messages) else None
    user_content = str(user.get("content") or "")
    assistant_content = str((assistant or {}).get("content") or "")
    if assistant is None:
        return f"User: {user_content}"
    if not user_content:
        return f"Assistant: {assistant_content}"
    if not assistant_content:
        return f"User: {user_content}"
    return f"User: {user_content}\nAssistant: {assistant_content}"


def _turn_rows(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build label-free upstream-compatible user/assistant turns."""
    sessions = sorted(
        zip(
            item["haystack_session_ids"],
            item["haystack_dates"],
            item["haystack_sessions"],
            range(len(item["haystack_sessions"])),
        ),
        key=lambda row: (str(row[1]), int(row[3])),
    )
    rows: List[Dict[str, Any]] = []
    global_order = 0
    for session_id, date, messages, source_session_order in sessions:
        clean_session_id = str(session_id)
        for pair_index, start in enumerate(range(0, len(messages), 2)):
            turn_text = _paired_turn_text(messages, start)
            rows.append({
                "turn_id": _turn_id(clean_session_id, pair_index),
                "session_id": clean_session_id,
                "date": str(date),
                "source_session_order": int(source_session_order),
                "turn_order": pair_index,
                "global_order": global_order,
                "text": f"Session date: {date}\n{turn_text}",
            })
            global_order += 1
    return rows


def _gold_turn_ids(item: Dict[str, Any]) -> List[str]:
    """Metric-only label reader; never pass its output to retrieval helpers."""
    values: List[str] = []
    for session_id, messages in zip(item["haystack_session_ids"], item["haystack_sessions"]):
        for pair_index, start in enumerate(range(0, len(messages), 2)):
            pair = messages[start:start + 2]
            if any(message.get("has_answer") is True for message in pair):
                values.append(_turn_id(str(session_id), pair_index))
    return values


def _query_terms(query: str) -> List[str]:
    return list(dict.fromkeys(
        token.lower() for token in _chinese_tokenize(query)
        if len(token.strip()) >= 2
    ))


def _window_score(text: str, terms: Sequence[str]) -> int:
    lowered = text.lower()
    return sum(lowered.count(term) for term in terms)


def compact_turn(text: str, query: str, max_chars: int = MAX_INDEX_CHARS) -> str:
    """Preserve head, tail, and two query-relevant windows deterministically."""
    clean = str(text or "")
    limit = max(1, int(max_chars))
    if len(clean) <= limit:
        return clean
    scale = min(1.0, limit / MAX_INDEX_CHARS)
    head_size = max(1, int(384 * scale))
    tail_size = max(1, int(384 * scale))
    window_size = max(1, int(640 * scale))
    stride = max(1, window_size // 2)
    terms = _query_terms(query)
    candidates: List[Tuple[int, int, int]] = []
    for start in range(0, max(1, len(clean) - window_size + 1), stride):
        end = min(len(clean), start + window_size)
        candidates.append((_window_score(clean[start:end], terms), start, end))
    if candidates and candidates[-1][2] < len(clean):
        start = max(0, len(clean) - window_size)
        candidates.append((_window_score(clean[start:], terms), start, len(clean)))
    relevant = sorted(candidates, key=lambda row: (-row[0], row[1]))[:2]
    intervals = [(0, head_size), (len(clean) - tail_size, len(clean))]
    intervals.extend((start, end) for _, start, end in relevant)
    merged: List[List[int]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    pieces = [clean[start:end] for start, end in merged]
    separator = "\n...\n"
    result = separator.join(pieces)
    overflow = len(result) - limit
    if overflow > 0:
        for index in range(1, max(1, len(pieces) - 1)):
            removable = max(0, len(pieces[index]) - 1)
            amount = min(removable, overflow)
            pieces[index] = pieces[index][:-amount] if amount else pieces[index]
            overflow -= amount
            if overflow <= 0:
                break
        result = separator.join(pieces)
    return result[:limit]


def _fit_turn_tokens(text: str, query: str, token_budget: int) -> str:
    if token_budget <= 0:
        return ""
    if _estimate_tokens(text) <= token_budget:
        return text
    low, high = 1, min(len(text), MAX_INDEX_CHARS)
    best = ""
    while low <= high:
        middle = (low + high) // 2
        candidate = compact_turn(text, query, middle)
        if _estimate_tokens(candidate) <= token_budget:
            best = candidate
            low = middle + 1
        else:
            high = middle - 1
    return best


def _lexical_scores(query: str, texts: Sequence[str]) -> List[float]:
    query_tokens = set(_chinese_tokenize(query))
    if not query_tokens:
        return [0.0 for _ in texts]
    scores: List[float] = []
    for text in texts:
        tokens = set(_chinese_tokenize(text))
        scores.append(float(len(query_tokens & tokens) + sum(token in text for token in query_tokens)))
    return scores


def hybrid_candidates(
    *, query: str, sessions: Sequence[Dict[str, str]], embedding_function: Any, top_n: int = 32,
) -> Tuple[List[Dict[str, str]], Dict[str, float]]:
    """Compatibility helper retained for existing callers/tests."""
    texts = [row["text"] for row in sessions]
    vectors = embedding_function(texts + [query])
    semantic = _normalize([_cosine(vector, vectors[-1]) for vector in vectors[:-1]])
    lexical = _normalize(_lexical_scores(query, texts))
    combined = [(0.65 * sem) + (0.35 * lex) for sem, lex in zip(semantic, lexical)]
    indexes = sorted(range(len(sessions)), key=lambda index: combined[index], reverse=True)[:top_n]
    return (
        [dict(sessions[index]) for index in indexes],
        {sessions[index]["session_id"]: round(combined[index], 6) for index in indexes},
    )


def _session_rows(item: Dict[str, Any]) -> List[Dict[str, str]]:
    """Compatibility view; V3 retrieval uses ``_turn_rows`` instead."""
    values: List[Dict[str, str]] = []
    for session_id, date, messages in zip(
        item["haystack_session_ids"], item["haystack_dates"], item["haystack_sessions"]
    ):
        values.append({
            "session_id": str(session_id),
            "date": str(date),
            "text": f"{date}\n" + "\n".join(
                f"{message.get('role', '')}: {message.get('content', '')}" for message in messages
            ),
        })
    return values


def turn_session_candidates(
    *, query: str, turns: Sequence[Dict[str, Any]], embedding_function: Any, session_top_n: int,
) -> Dict[str, Any]:
    index_texts = [compact_turn(row["text"], query) for row in turns]
    vectors = embedding_function(index_texts + [query])
    semantic = _normalize([_cosine(vector, vectors[-1]) for vector in vectors[:-1]])
    lexical = _normalize(_lexical_scores(query, index_texts))
    turn_scores = {
        str(row["turn_id"]): round((0.65 * sem) + (0.35 * lex), 6)
        for row, sem, lex in zip(turns, semantic, lexical)
    }
    by_session: Dict[str, List[Dict[str, Any]]] = {}
    session_position: Dict[str, int] = {}
    for row in turns:
        session_id = str(row["session_id"])
        by_session.setdefault(session_id, []).append(dict(row))
        session_position.setdefault(session_id, int(row["source_session_order"]))
    session_scores = {
        session_id: max(turn_scores[str(row["turn_id"])] for row in rows)
        for session_id, rows in by_session.items()
    }
    selected_sessions = sorted(
        session_scores,
        key=lambda value: (session_scores[value], -session_position[value]),
        reverse=True,
    )[:session_top_n]
    candidate_turns: List[str] = []
    ranked_by_session: Dict[str, List[Dict[str, Any]]] = {}
    for session_id in selected_sessions:
        ranked = sorted(
            by_session[session_id],
            key=lambda row: (turn_scores[str(row["turn_id"])], -int(row["turn_order"])),
            reverse=True,
        )
        ranked_by_session[session_id] = ranked
        candidate_turns.append(str(ranked[0]["turn_id"]))
    for session_id in selected_sessions[:12]:
        ranked = ranked_by_session[session_id]
        if len(ranked) > 1 and len(candidate_turns) < MAX_TURN_CANDIDATES:
            candidate_turns.append(str(ranked[1]["turn_id"]))
    return {
        "turn_scores": turn_scores,
        "session_scores": {key: session_scores[key] for key in selected_sessions},
        "selected_sessions": selected_sessions,
        "candidate_turn_ids": candidate_turns,
        "by_session": by_session,
        "index_truncated_count": sum(
            len(index_text) < len(str(row["text"])) for row, index_text in zip(turns, index_texts)
        ),
    }


def build_turn_group(
    *, case_id: str, query: str, turns: Sequence[Dict[str, Any]], candidate_turn_ids: Sequence[str],
) -> Tuple[EvoGroup, Dict[str, Any]]:
    by_id = {str(row["turn_id"]): dict(row) for row in turns}
    remaining = max(0, MAX_REQUEST_TOKENS - _estimate_tokens(query))
    selected: Dict[str, EvoSegment] = {}
    truncated = False
    candidate_ids: List[str] = []
    for index, turn_id in enumerate(candidate_turn_ids[:MAX_TURN_CANDIDATES]):
        row = by_id[turn_id]
        remaining_candidates = len(candidate_turn_ids[:MAX_TURN_CANDIDATES]) - index - 1
        available = max(8, remaining - (remaining_candidates * 8))
        budget = min(MAX_CANDIDATE_TOKENS, available)
        text = _fit_turn_tokens(str(row["text"]), query, budget)
        if not text:
            continue
        selected[turn_id] = EvoSegment(turn_id, int(row["global_order"]), text)
        candidate_ids.append(turn_id)
        remaining -= _estimate_tokens(text)
        truncated = truncated or len(text) < len(str(row["text"]))

    neighbor_ids: List[str] = []
    seen_neighbors: set[str] = set(selected)
    session_turns: Dict[str, List[Dict[str, Any]]] = {}
    for row in turns:
        session_turns.setdefault(str(row["session_id"]), []).append(dict(row))
    candidate_positions: List[Tuple[List[Dict[str, Any]], int]] = []
    for turn_id in candidate_ids:
        row = by_id[turn_id]
        ordered = sorted(
            session_turns[str(row["session_id"])],
            key=lambda value: int(value["turn_order"]),
        )
        position = next(index for index, value in enumerate(ordered) if value["turn_id"] == turn_id)
        candidate_positions.append((ordered, position))
    max_distance = max((len(ordered) for ordered, _ in candidate_positions), default=0)
    for distance in range(1, max_distance + 1):
        for ordered, position in candidate_positions:
            for neighbor_position in (position - distance, position + distance):
                if 0 <= neighbor_position < len(ordered):
                    neighbor_id = str(ordered[neighbor_position]["turn_id"])
                    if neighbor_id not in seen_neighbors:
                        seen_neighbors.add(neighbor_id)
                        neighbor_ids.append(neighbor_id)
    for turn_id in neighbor_ids:
        if len(selected) >= MAX_SEGMENTS or remaining <= 0:
            truncated = True
            break
        row = by_id[turn_id]
        text = _fit_turn_tokens(str(row["text"]), query, min(MAX_CONTEXT_TOKENS, remaining))
        if not text:
            truncated = True
            continue
        selected[turn_id] = EvoSegment(turn_id, int(row["global_order"]), text)
        remaining -= _estimate_tokens(text)
        truncated = truncated or len(text) < len(str(row["text"]))

    segments = tuple(sorted(selected.values(), key=lambda segment: int(segment.order)))
    group = EvoGroup(
        stream_id=f"longmemeval:{case_id}",
        segments=segments,
        candidate_ids=tuple(value for value in candidate_ids if value in selected),
        truncated=truncated or len(selected) < len(turns),
    )
    return group, {
        "payload_segment_count": len(segments),
        "payload_candidate_count": len(group.candidate_ids),
        "payload_tokens": _estimate_tokens(query) + sum(_estimate_tokens(segment.text) for segment in segments),
        "payload_truncated": group.truncated,
    }


def _session_evo_scores(
    turn_scores: Dict[str, float], turns: Sequence[Dict[str, Any]], selected_sessions: Sequence[str],
) -> Dict[str, float]:
    by_turn = {str(row["turn_id"]): str(row["session_id"]) for row in turns}
    values: Dict[str, List[float]] = {session_id: [] for session_id in selected_sessions}
    for turn_id, score in turn_scores.items():
        session_id = by_turn.get(turn_id)
        if session_id in values:
            values[session_id].append(float(score))
    return {session_id: max(scores) for session_id, scores in values.items() if scores}


def _session_policy_group(
    case_id: str,
    turns: Sequence[Dict[str, Any]],
    selected_sessions: Sequence[str],
    candidate_turn_ids: Sequence[str],
) -> EvoGroup:
    by_turn = {str(row["turn_id"]): row for row in turns}
    by_session: Dict[str, List[str]] = {session_id: [] for session_id in selected_sessions}
    session_order: Dict[str, int] = {}
    for turn_id in candidate_turn_ids:
        row = by_turn.get(turn_id)
        if row is None or str(row["session_id"]) not in by_session:
            continue
        session_id = str(row["session_id"])
        by_session[session_id].append(str(row["text"]))
        session_order.setdefault(session_id, int(row["global_order"]))
    segments = tuple(sorted(
        (
            EvoSegment(session_id, session_order.get(session_id, index), "\n".join(by_session[session_id])[:6000])
            for index, session_id in enumerate(selected_sessions)
            if by_session.get(session_id)
        ),
        key=lambda segment: int(segment.order),
    ))
    return EvoGroup(
        stream_id=f"longmemeval-session:{case_id}",
        segments=segments,
        candidate_ids=tuple(session_id for session_id in selected_sessions if by_session.get(session_id)),
        truncated=True,
    )


def _retrieval_metrics(expected: Sequence[str], ranking: Sequence[str]) -> Dict[str, float]:
    expected_ids = [str(value) for value in expected]
    return {
        "recall_at_5": recall_at_k(expected_ids, list(ranking), 5),
        "hit_at_1": float(bool(ranking) and ranking[0] in set(expected_ids)),
        "mrr_at_5": mrr(expected_ids, list(ranking[:5])),
    }


def _evo_model_query(item: Dict[str, Any]) -> str:
    return (
        f"Question time: {str(item.get('question_date') or '').strip()}\n"
        f"Question: {str(item['question']).strip()}"
    )


def _aggregate_metrics(rows: Sequence[Dict[str, Any]], variant: str) -> Dict[str, float]:
    return {
        "recall_at_5": round(_mean(row[variant]["recall_at_5"] for row in rows), 6),
        "hit_at_1": round(_mean(row[variant]["hit_at_1"] for row in rows), 6),
        "mrr_at_5": round(_mean(row[variant]["mrr_at_5"] for row in rows), 6),
    }


def _case_delta(row: Dict[str, Any], treatment: str, control: str) -> float:
    names = ("recall_at_5", "hit_at_1", "mrr_at_5")
    return _mean(row[treatment][name] - row[control][name] for name in names)


def _bootstrap_ci(
    rows: Sequence[Dict[str, Any]], treatment: str, control: str, samples: int = 5000,
) -> Tuple[float, float]:
    deltas = [_case_delta(row, treatment, control) for row in rows]
    randomizer = random.Random(20260716)
    estimates = sorted(
        _mean(deltas[randomizer.randrange(len(deltas))] for _ in deltas)
        for _ in range(samples)
    )
    return estimates[int(samples * 0.025)], estimates[min(samples - 1, int(samples * 0.975))]


def _provider_complete(args: argparse.Namespace) -> bool:
    required = (
        args.answer_url, args.answer_token, args.answer_model,
        args.judge_url, args.judge_token, args.judge_model,
    )
    return all(str(value).strip() for value in required)


def validate_answer_configuration(args: argparse.Namespace) -> None:
    if args.retrieval_only:
        return
    if not _provider_complete(args):
        raise ValueError("answer evaluation requires explicit answer and judge URL/token/model values")
    if (
        args.answer_url.rstrip("/").lower(), args.answer_model.lower()
    ) == (
        args.judge_url.rstrip("/").lower(), args.judge_model.lower()
    ):
        raise ValueError("LongMemEval answer model and independent judge must be distinct")


async def _chat(
    *, url: str, token: str, model: str, messages: Sequence[Dict[str, str]], timeout: float,
) -> str:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as client:
        response = await client.post(
            f"{url.rstrip('/')}/chat/completions",
            headers=headers,
            json={"model": model, "temperature": 0.0, "messages": list(messages)},
        )
        response.raise_for_status()
        return str(response.json()["choices"][0]["message"]["content"])


def _answer_prompt(item: Dict[str, Any], contexts: Sequence[str]) -> List[Dict[str, str]]:
    history = "\n\n".join(contexts)
    return [{
        "role": "user",
        "content": (
            "Answer only from the conversation history. If unsupported, state that it cannot be determined.\n\n"
            f"History:\n{history}\n\nQuestion date: {item.get('question_date', '')}\n"
            f"Question: {item['question']}"
        ),
    }]


def _judge_prompt(item: Dict[str, Any], response: str) -> List[Dict[str, str]]:
    abstention = str(item["question_id"]).endswith("_abs")
    instruction = (
        "Reply YES only if the response correctly identifies the question as unanswerable."
        if abstention else
        "Reply YES only if the response contains the correct answer or an equivalent answer."
    )
    return [{
        "role": "user",
        "content": (
            f"{instruction}\nQuestion: {item['question']}\nGold answer: {item['answer']}\n"
            f"Model response: {response}\nYES or NO only."
        ),
    }]


async def run(args: argparse.Namespace) -> Dict[str, Any]:
    validate_answer_configuration(args)
    dataset_path = Path(args.dataset)
    source_rows = json.loads(dataset_path.read_text(encoding="utf-8"))
    question_count, retrieval_count = validate_rows(source_rows, expected_count=500)
    requested_ids = set(args.question_id or [])
    if requested_ids:
        rows_by_id = {str(row["question_id"]): row for row in source_rows}
        missing_ids = requested_ids - set(rows_by_id)
        if missing_ids:
            raise ValueError(f"unknown LongMemEval question ids: {sorted(missing_ids)}")
        rows = [rows_by_id[value] for value in args.question_id]
        if args.retrieval_only:
            rows = [row for row in rows if not str(row["question_id"]).endswith("_abs")]
    elif args.limit:
        eligible_rows = (
            [row for row in source_rows if not str(row["question_id"]).endswith("_abs")]
            if args.retrieval_only else list(source_rows)
        )
        rows = eligible_rows[:args.limit]
    else:
        rows = source_rows
    embedding_function = create_embedding_function(args.embedding_model, device=args.embedding_device)
    if isinstance(embedding_function, HashEmbeddingFunction) and not args.allow_hash_embedding:
        raise RuntimeError("LongMemEval refuses the hash embedding fallback")
    config = EvoRerankConfig(
        surface="agent_memory",
        mode="enforce",
        base_url=args.evo_url.rstrip("/"),
        token=args.evo_token,
        timeout_seconds=args.evo_timeout,
        weight=0.5,
        semantic_weight=args.semantic_weight,
        temporal_evo_weight=args.temporal_evo_weight,
        temporal_weight=args.temporal_weight,
        admission_policy="protected_top_k",
    )
    client = EvoRerankerClient(config)
    case_rows: List[Dict[str, Any]] = []
    latencies: List[float] = []
    failures = 0
    request_count = 0
    model_identity: Dict[str, str] = {}
    total_turns = 0
    truncated_index_turns = 0
    gold_turn_count = 0
    payload_gold_turn_count = 0

    for item in rows:
        if args.retrieval_only and str(item["question_id"]).endswith("_abs"):
            continue
        query = str(item["question"])
        turns = _turn_rows(item)
        selection = turn_session_candidates(
            query=query,
            turns=turns,
            embedding_function=embedding_function,
            session_top_n=args.candidate_count,
        )
        model_query = _evo_model_query(item)
        group, payload_stats = build_turn_group(
            case_id=str(item["question_id"]),
            query=model_query,
            turns=turns,
            candidate_turn_ids=selection["candidate_turn_ids"],
        )
        outcomes = []
        for _ in range(args.repeats):
            started = time.monotonic()
            outcome = await client.rerank(model_query, [group])
            latencies.append((time.monotonic() - started) * 1000)
            request_count += 1
            outcomes.append(outcome)
            if outcome.failed:
                failures += 1
            else:
                for key in ("model_id", "model_revision", "model_sha256", "upstream_revision"):
                    if outcome.trace.get(key):
                        model_identity[key] = str(outcome.trace[key])
        primary = outcomes[0]
        expected = [str(value) for value in item.get("answer_session_ids") or []]
        selected_sessions = list(selection["selected_sessions"])
        control_ranking = selected_sessions[:args.answer_context_count]
        session_group = _session_policy_group(
            str(item["question_id"]), turns, selected_sessions, selection["candidate_turn_ids"]
        )
        evo_session_scores = (
            {} if primary.failed else _session_evo_scores(
                primary.scores, turns, selected_sessions
            )
        )
        weight = (
            args.temporal_evo_weight
            if item.get("question_type") in {"knowledge-update", "temporal-reasoning"}
            else args.semantic_weight
        )
        rankings: Dict[str, List[str]] = {"control": control_ranking}
        for variant in VARIANTS[1:]:
            if primary.failed:
                rankings[variant] = list(control_ranking)
            else:
                rankings[variant], _ = _rank_variant(
                    variant,
                    query,
                    [session_group],
                    selection["session_scores"],
                    evo_session_scores,
                    weight,
                    args.temporal_weight,
                    return_budget=args.answer_context_count,
                    admission_policy="protected_top_k",
                )
        repeated_full: List[List[str]] = [rankings["full"]]
        for outcome in outcomes[1:]:
            if outcome.failed:
                repeated_full.append(list(control_ranking))
                continue
            repeated_scores = _session_evo_scores(outcome.scores, turns, selected_sessions)
            repeated_ranking, _ = _rank_variant(
                "full", query, [session_group], selection["session_scores"], repeated_scores,
                weight, args.temporal_weight, return_budget=args.answer_context_count,
                admission_policy="protected_top_k",
            )
            repeated_full.append(repeated_ranking)

        gold_turns = _gold_turn_ids(item)
        payload_turn_ids = {segment.segment_id for segment in group.segments}
        turn_candidate_ranking = sorted(
            selection["candidate_turn_ids"],
            key=lambda value: selection["turn_scores"][value],
            reverse=True,
        )
        total_turns += len(turns)
        truncated_index_turns += int(selection["index_truncated_count"])
        gold_turn_count += len(gold_turns)
        payload_gold_turn_count += len(set(gold_turns) & payload_turn_ids)
        protected_consistency = (
            len(set(rankings["control"]) & set(rankings["full"]))
            / max(len(set(rankings["control"]) | set(rankings["full"])), 1)
        )
        stability: Optional[float] = _mean(
            len(set(repeated_full[0]) & set(ranking))
            / max(len(set(repeated_full[0]) | set(ranking)), 1)
            for ranking in repeated_full[1:]
        ) if len(repeated_full) > 1 else None
        case_report: Dict[str, Any] = {
            "question_id": str(item["question_id"]),
            "question_type": str(item["question_type"]),
            "retrieval_applicable": not str(item["question_id"]).endswith("_abs"),
            "session_candidate_recall_at_20": recall_at_k(expected, selected_sessions, args.candidate_count),
            "turn_candidate_recall_at_32": (
                recall_at_k(gold_turns, turn_candidate_ranking, MAX_TURN_CANDIDATES)
                if gold_turns else None
            ),
            "evidence_payload_coverage": (
                len(set(gold_turns) & payload_turn_ids) / len(set(gold_turns)) if gold_turns else None
            ),
            "protected_pool_member_consistency": round(protected_consistency, 6),
            "top5_jaccard": round(stability, 6) if stability is not None else None,
            "payload": payload_stats,
            "fallback": primary.failed,
            "request_hash": str(primary.trace.get("request_hash") or ""),
        }
        case_report.update({
            variant: _retrieval_metrics(expected, ranking)
            for variant, ranking in rankings.items()
        })
        if not args.retrieval_only:
            by_session: Dict[str, List[str]] = {}
            for row in turns:
                by_session.setdefault(str(row["session_id"]), []).append(str(row["text"]))
            for variant in ("control", "full"):
                contexts = ["\n".join(by_session[value]) for value in rankings[variant]]
                answer = await _chat(
                    url=args.answer_url, token=args.answer_token, model=args.answer_model,
                    messages=_answer_prompt(item, contexts), timeout=args.provider_timeout,
                )
                judgement = await _chat(
                    url=args.judge_url, token=args.judge_token, model=args.judge_model,
                    messages=_judge_prompt(item, answer), timeout=args.provider_timeout,
                )
                case_report[variant]["answer_correct"] = float(judgement.strip().lower().startswith("yes"))
                case_report[variant]["answer_hash"] = hashlib.sha256(answer.encode("utf-8")).hexdigest()
        case_rows.append(case_report)

    retrieval_rows = [row for row in case_rows if row["retrieval_applicable"]]
    aggregates = {
        variant: {
            **_aggregate_metrics(retrieval_rows, variant),
            **({
                "answer_accuracy": round(_mean(row[variant]["answer_correct"] for row in case_rows), 6),
            } if not args.retrieval_only and variant in {"control", "full"} else {}),
        }
        for variant in VARIANTS
    }
    comparisons: Dict[str, Any] = {}
    for name, treatment, control in (
        ("full_vs_control", "full", "control"),
        ("full_vs_policy_only", "full", "policy_only"),
    ):
        low, high = _bootstrap_ci(retrieval_rows, treatment, control)
        comparisons[name] = {
            "macro_delta": round(_mean(_case_delta(row, treatment, control) for row in retrieval_rows), 6),
            "bootstrap_95_ci": [round(low, 6), round(high, 6)],
        }
    question_types = sorted({row["question_type"] for row in retrieval_rows})
    by_question_type = {
        question_type: {
            "case_count": len(category_rows),
            "metrics": {variant: _aggregate_metrics(category_rows, variant) for variant in VARIANTS},
        }
        for question_type in question_types
        for category_rows in [[row for row in retrieval_rows if row["question_type"] == question_type]]
    }
    p95 = sorted(latencies)[max(0, math.ceil(len(latencies) * 0.95) - 1)] if latencies else 0.0
    evidence_coverage = payload_gold_turn_count / gold_turn_count if gold_turn_count else 0.0
    session_recall = _mean(row["session_candidate_recall_at_20"] for row in retrieval_rows)
    turn_rows_with_gold = [row for row in retrieval_rows if row["turn_candidate_recall_at_32"] is not None]
    turn_recall = _mean(row["turn_candidate_recall_at_32"] for row in turn_rows_with_gold)
    protected_consistency = _mean(row["protected_pool_member_consistency"] for row in retrieval_rows)
    stability_rows = [row["top5_jaccard"] for row in retrieval_rows if row["top5_jaccard"] is not None]
    top5_jaccard = _mean(stability_rows) if stability_rows else None
    relative = {
        key: round(aggregates["full"][key] - aggregates["control"][key], 6)
        for key in ("recall_at_5", "hit_at_1", "mrr_at_5")
    }
    diagnostic_gates = {
        "evidence_payload_coverage": evidence_coverage >= 0.90,
        "session_candidate_recall_at_20": session_recall >= 0.97,
        "recall_non_inferiority": relative["recall_at_5"] >= -0.005,
        "hit_at_1_non_inferiority": relative["hit_at_1"] >= -0.01,
        "mrr_non_inferiority": relative["mrr_at_5"] >= -0.01,
        "fallback_count": failures == 0,
        "service_p95": p95 <= 3000,
        "top5_jaccard": top5_jaccard is not None and top5_jaccard >= 0.95,
        "complete_dataset": not requested_ids and args.limit == 0 and len(retrieval_rows) == retrieval_count,
    }
    attribution = comparisons["full_vs_policy_only"]
    shadow_eligible = (
        all(diagnostic_gates.values())
        and attribution["macro_delta"] >= 0.02
        and attribution["bootstrap_95_ci"][0] > 0
    )
    return {
        "schema_version": "docflow-longmemeval-evo-report-v3",
        "status": "complete" if failures == 0 else "complete_with_fallbacks",
        "diagnostic_only": True,
        "release_score_eligible": False,
        "dataset_path": dataset_path.as_posix(),
        "dataset_sha256": _sha256(dataset_path),
        "question_count": question_count,
        "official_retrieval_question_count": retrieval_count,
        "retrieval_question_count": len(retrieval_rows),
        "evaluated_question_count": len(case_rows),
        "answer_question_count": 0 if args.retrieval_only else len(case_rows),
        "retrieval_only": bool(args.retrieval_only),
        "question_filter_count": len(requested_ids),
        "request_count": request_count,
        "repeats": args.repeats,
        "model": model_identity,
        "answer_model": args.answer_model if not args.retrieval_only else "",
        "judge_model": args.judge_model if not args.retrieval_only else "",
        "turn_pipeline": {
            "turn_count": total_turns,
            "source_turn_truncation_ratio": round(truncated_index_turns / max(total_turns, 1), 6),
            "evidence_payload_coverage": round(evidence_coverage, 6),
            "turn_candidate_recall_at_32": round(turn_recall, 6),
            "session_candidate_recall_at_20": round(session_recall, 6),
            "protected_pool_member_consistency": round(protected_consistency, 6),
        },
        "metrics": aggregates,
        "relative_gain": relative,
        "paired_comparisons": comparisons,
        "by_question_type": by_question_type,
        "latency_ms": {"mean": round(_mean(latencies), 3), "p95": round(p95, 3)},
        "top5_jaccard": round(top5_jaccard, 6) if top5_jaccard is not None else None,
        "fallback_count": failures,
        "diagnostic_gates": diagnostic_gates,
        "agent_memory_shadow_eligible": shadow_eligible,
        "cases": case_rows,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--evo-url", required=True)
    parser.add_argument("--evo-token", required=True)
    parser.add_argument("--evo-timeout", type=float, default=30.0)
    parser.add_argument("--candidate-count", type=int, default=20)
    parser.add_argument("--answer-context-count", type=int, default=5)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--limit", type=int, default=0, help="Diagnostic smoke limit; zero evaluates the full dataset")
    parser.add_argument("--question-id", action="append", default=[], help="Targeted diagnostic question id")
    parser.add_argument("--embedding-model", default="all-MiniLM-L6-v2")
    parser.add_argument("--embedding-device", default="cpu")
    parser.add_argument("--allow-hash-embedding", action="store_true")
    parser.add_argument("--semantic-weight", type=float, default=0.65)
    parser.add_argument("--temporal-evo-weight", type=float, default=0.50)
    parser.add_argument("--temporal-weight", type=float, default=0.65)
    parser.add_argument("--retrieval-only", action="store_true")
    parser.add_argument("--answer-url", default="")
    parser.add_argument("--answer-token", default="")
    parser.add_argument("--answer-model", default="")
    parser.add_argument("--judge-url", default="")
    parser.add_argument("--judge-token", default="")
    parser.add_argument("--judge-model", default="")
    parser.add_argument("--provider-timeout", type=float, default=120.0)
    args = parser.parse_args()
    if not 1 <= args.candidate_count <= 20:
        parser.error("--candidate-count must be between 1 and 20")
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    if args.limit < 0:
        parser.error("--limit must be non-negative")
    return args


def main() -> int:
    args = parse_args()
    report = asyncio.run(run(args))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": report["status"],
        "retrieval_question_count": report["retrieval_question_count"],
        "turn_pipeline": report["turn_pipeline"],
        "metrics": report["metrics"],
        "relative_gain": report["relative_gain"],
        "diagnostic_gates": report["diagnostic_gates"],
        "agent_memory_shadow_eligible": report["agent_memory_shadow_eligible"],
        "fallback_count": report["fallback_count"],
    }, ensure_ascii=False, sort_keys=True))
    return 0 if report["fallback_count"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
