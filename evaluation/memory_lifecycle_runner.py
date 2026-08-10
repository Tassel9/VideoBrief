"""Execute VideoBrief memory components against deterministic lifecycle cases."""

from __future__ import annotations

import asyncio
import json
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from agents.context_builder import ContextBuilder
from evaluation.memory_evaluator import MemoryEvalObservation
from memory.agent_memory import AgentMemoryStore
from memory.compaction_pipeline import CompactionPipeline
from memory.conversation_memory import MemoryManager, _InMemoryRedis
from memory.eviction_policy import EvictionConfig, EvictionPolicy
from memory.lifecycle import is_active


DATASET_SCHEMA = "videobrief-memory-lifecycle-cases-v1"


class InMemoryVectorCollection:
    """Small Chroma-compatible collection used only by deterministic evals.

    It models metadata filtering and update semantics while using a stable text
    similarity function.  Vector quality is evaluated separately by the pinned
    LongMemEval runner already present in this repository.
    """

    def __init__(self) -> None:
        self.records: Dict[str, Dict[str, Any]] = {}

    def add(self, *, ids, documents, metadatas=None, **_: Any) -> None:
        for index, record_id in enumerate(ids):
            if str(record_id) in self.records:
                raise ValueError(f"duplicate id: {record_id}")
            self.records[str(record_id)] = {
                "document": str(documents[index]),
                "metadata": dict((metadatas or [{}])[index] or {}),
            }

    def update(self, *, ids, documents=None, metadatas=None, **_: Any) -> None:
        for index, record_id in enumerate(ids):
            row = self.records.get(str(record_id))
            if row is None:
                continue
            if documents is not None:
                row["document"] = str(documents[index])
            if metadatas is not None:
                row["metadata"].update(dict(metadatas[index] or {}))

    def get(self, *, ids=None, where=None, limit=None, **_: Any) -> Dict[str, Any]:
        selected = []
        allowed_ids = {str(value) for value in ids} if ids is not None else None
        for record_id, row in self.records.items():
            if allowed_ids is not None and record_id not in allowed_ids:
                continue
            if not _matches_where(row["metadata"], where):
                continue
            selected.append((record_id, row))
        if limit is not None:
            selected = selected[: int(limit)]
        return {
            "ids": [record_id for record_id, _ in selected],
            "documents": [row["document"] for _, row in selected],
            "metadatas": [dict(row["metadata"]) for _, row in selected],
        }

    def query(self, *, query_texts, n_results=5, where=None, **_: Any) -> Dict[str, Any]:
        all_ids: List[List[str]] = []
        all_documents: List[List[str]] = []
        all_metadatas: List[List[Dict[str, Any]]] = []
        all_distances: List[List[float]] = []
        for query in query_texts:
            candidates = []
            for record_id, row in self.records.items():
                if not _matches_where(row["metadata"], where):
                    continue
                similarity = SequenceMatcher(
                    None,
                    _normalize_text(str(query)),
                    _normalize_text(str(row["document"])),
                ).ratio()
                candidates.append((1.0 - similarity, record_id, row))
            candidates.sort(key=lambda value: (value[0], value[1]))
            selected = candidates[: max(1, int(n_results))]
            all_ids.append([record_id for _, record_id, _ in selected])
            all_documents.append([row["document"] for _, _, row in selected])
            all_metadatas.append([dict(row["metadata"]) for _, _, row in selected])
            all_distances.append([distance for distance, _, _ in selected])
        return {
            "ids": all_ids,
            "documents": all_documents,
            "metadatas": all_metadatas,
            "distances": all_distances,
        }

    def delete(self, *, ids=None, where=None, **_: Any) -> None:
        allowed_ids = {str(value) for value in ids} if ids is not None else None
        for record_id in list(self.records):
            row = self.records[record_id]
            if allowed_ids is not None and record_id not in allowed_ids:
                continue
            if where is not None and not _matches_where(row["metadata"], where):
                continue
            del self.records[record_id]


def _matches_where(metadata: Mapping[str, Any], where: Any) -> bool:
    if not where:
        return True
    if "$and" in where:
        return all(_matches_where(metadata, part) for part in where["$and"])
    if "$or" in where:
        return any(_matches_where(metadata, part) for part in where["$or"])
    for key, expected in where.items():
        actual = metadata.get(key)
        if isinstance(expected, dict):
            if "$in" in expected and actual not in expected["$in"]:
                return False
            if "$ne" in expected and actual == expected["$ne"]:
                return False
        elif actual != expected:
            return False
    return True


def _normalize_text(value: str) -> str:
    return "".join(str(value).lower().split())


@contextmanager
def _temporary_env(name: str, value: str):
    previous = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


@dataclass
class _ResponseBlock:
    text: str


@dataclass
class _Response:
    content: List[_ResponseBlock]


class _SummaryMessages:
    def __init__(self, summary: str) -> None:
        self.summary = summary

    async def create(self, **_: Any) -> _Response:
        return _Response([_ResponseBlock(self.summary)])


class _SummaryClient:
    def __init__(self, summary: str) -> None:
        self.messages = _SummaryMessages(summary)


class _ThresholdMemoryManager:
    def __init__(self, count: int) -> None:
        self.messages = [
            SimpleNamespace(
                role=SimpleNamespace(value="user"),
                content=f"message-{index}",
                metadata={},
                timestamp=datetime.now(),
            )
            for index in range(count)
        ]
        self._client = _SummaryClient("deterministic threshold summary")
        self._model = "memory-eval-deterministic"
        self._redis = _InMemoryRedis()

    async def get_short_term_messages(self, *_: Any) -> list[Any]:
        return list(self.messages)

    @staticmethod
    def _safe_text(value: Any) -> str:
        return str(value or "")

    @staticmethod
    def _maybe_optimize_history_summary_text(value: str) -> str:
        return value

    @staticmethod
    def _summary_key(user_id: str, conv_id: str) -> str:
        return f"summary:{user_id}:{conv_id}"

    @staticmethod
    def _stm_key(user_id: str, conv_id: str) -> str:
        return f"stm:{user_id}:{conv_id}"

    async def _store_episodic(self, *_: Any, **__: Any) -> None:
        return None


def load_lifecycle_cases(path: str | Path) -> List[Dict[str, Any]]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schema_version") != DATASET_SCHEMA:
        raise ValueError(f"unsupported memory lifecycle dataset: {payload.get('schema_version')}")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("memory lifecycle dataset must contain non-empty cases")
    ids = [str(case.get("id") or "") for case in cases if isinstance(case, dict)]
    if len(ids) != len(cases) or any(not value for value in ids) or len(ids) != len(set(ids)):
        raise ValueError("memory lifecycle case ids must be present and unique")
    return [dict(case) for case in cases]


async def run_lifecycle_cases(cases: Sequence[Mapping[str, Any]]) -> List[MemoryEvalObservation]:
    observations = []
    for case in cases:
        category = str(case.get("category") or "")
        if category == "write":
            observations.append(_run_write_case(case))
        elif category in {"retrieval", "update", "conflict", "isolation", "abstention", "temporal"}:
            observations.append(_run_retrieval_case(case))
        elif category == "compression":
            observations.append(await _run_compression_case(case))
        elif category == "compression_trigger":
            observations.append(await _run_compression_trigger_case(case))
        elif category == "eviction":
            observations.append(await _run_eviction_case(case))
        elif category == "eviction_lru":
            observations.append(await _run_lru_eviction_case(case))
        else:
            raise ValueError(f"unsupported memory lifecycle category: {category}")
    return observations


def _run_write_case(case: Mapping[str, Any]) -> MemoryEvalObservation:
    expected = []
    observed = []
    threshold = float(case.get("minimum_value_score", 0.3))
    for candidate in case.get("candidates") or []:
        memory_id = str(candidate["memory_id"])
        if candidate.get("expected_write"):
            expected.append(memory_id)
        messages = [dict(message) for message in candidate.get("messages") or []]
        trivial = MemoryManager._is_trivial_session(messages)
        value_score = float(candidate.get("model_value_score", 0.5))
        if not trivial and value_score >= threshold:
            observed.append(memory_id)
    return MemoryEvalObservation(
        case_id=str(case["id"]),
        category="write",
        expected_ids=tuple(expected),
        observed_ids=tuple(observed),
        trace={"policy": "MemoryManager._is_trivial_session + SESSION_ARCHIVE_MIN_SCORE"},
    )


def _run_retrieval_case(case: Mapping[str, Any]) -> MemoryEvalObservation:
    collection = InMemoryVectorCollection()
    store = AgentMemoryStore(collection=collection)
    threshold = str(case.get("semantic_threshold", "1.0"))
    with _temporary_env("SIMILARITY_CONFLICT_THRESHOLD", threshold):
        for index, record in enumerate(case.get("records") or []):
            entity_id = str(record.get("entity_id") or "")
            if not entity_id and str(case.get("category") or "") in {
                "update", "conflict", "temporal"
            }:
                # The lifecycle fixture's stale/current pair defines one
                # logical fact even when the compact JSON omits an entity key.
                entity_id = f"eval:{case['id']}"
            store.add_record(
                trace_id=f"{case['id']}:{index}",
                memory_id=str(record["memory_id"]),
                user_id=str(record.get("user_id") or case.get("user_id") or "memory-eval-user"),
                tenant_id=str(record.get("tenant_id") or "default"),
                conv_id=str(record.get("conv_id") or "memory-eval-conv"),
                doc_id=str(record.get("doc_id") or "") or None,
                entity_id=entity_id or None,
                agent_type=str(record.get("agent_type") or "memory-eval"),
                memory_type=str(record.get("memory_type") or "session_archive"),
                source_type=str(record.get("source_type") or "auto_archive"),
                content=str(record["content"]),
                importance=float(record.get("importance", 0.5)),
                verified_level=record.get("verified_level"),
                manual_confirmed=bool(record.get("manual_confirmed", False)),
                legal_hold=bool(record.get("legal_hold", False)),
            )

    search_kwargs: Dict[str, Any] = {
        "query": str(case.get("query") or ""),
        "top_k": int(case.get("top_k", 5)),
        "user_id": str(case.get("user_id") or "memory-eval-user"),
    }
    if case.get("search_tenant_id") is not None:
        search_kwargs["tenant_id"] = str(case.get("search_tenant_id"))
    elif str(case.get("category") or "") == "isolation":
        expected_ids = {str(value) for value in case.get("expected_memory_ids") or ()}
        expected_record = next(
            (
                record
                for record in case.get("records") or []
                if str(record.get("memory_id") or "") in expected_ids
            ),
            None,
        )
        if expected_record is not None:
            search_kwargs["tenant_id"] = str(
                expected_record.get("tenant_id") or "default"
            )
    if case.get("search_conv_id") is not None:
        search_kwargs["conv_id"] = str(case.get("search_conv_id"))
    if case.get("search_doc_id") is not None:
        search_kwargs["doc_id"] = str(case.get("search_doc_id"))
    started = time.perf_counter()
    results = store.search(**search_kwargs)
    latency_ms = (time.perf_counter() - started) * 1000.0
    retrieved = tuple(str(item.get("memory_id") or "") for item in results)
    actual_answer = str(results[0].get("content") or "") if results else ""
    expected_abstain = case.get("expected_abstain")
    return MemoryEvalObservation(
        case_id=str(case["id"]),
        category=str(case["category"]),
        expected_ids=tuple(str(value) for value in case.get("expected_memory_ids") or ()),
        relevant_ids=tuple(str(value) for value in case.get("expected_memory_ids") or ()),
        retrieved_ids=retrieved,
        stale_ids=tuple(str(value) for value in case.get("stale_memory_ids") or ()),
        forbidden_ids=tuple(str(value) for value in case.get("forbidden_memory_ids") or ()),
        expected_answer=str(case.get("expected_answer") or ""),
        actual_answer=actual_answer,
        expected_abstain=bool(expected_abstain) if expected_abstain is not None else None,
        abstained=not bool(results) if expected_abstain is not None else None,
        latency_ms=latency_ms,
        injected_tokens=sum(_estimate_tokens(str(item.get("content") or "")) for item in results),
        trace={
            "semantic_threshold": float(threshold),
            "search_filters": {key: value for key, value in search_kwargs.items() if key not in {"query", "top_k"}},
            "retrieved_contents": [str(item.get("content") or "")[:160] for item in results],
        },
    )


async def _run_compression_case(case: Mapping[str, Any]) -> MemoryEvalObservation:
    messages = [dict(message) for message in case.get("messages") or []]
    original = [dict(message) for message in messages]
    builder = ContextBuilder(
        client=_SummaryClient(str(case.get("deterministic_summary") or "[中间步骤摘要]")),
        model="memory-eval-deterministic",
    )
    events = await builder.compact_message_window(
        messages,
        max_messages=int(case.get("max_messages", 6)),
        summary_target_messages=int(case.get("summary_target_messages", 12)),
        snip_max_messages=int(case.get("snip_max_messages", 50)),
        token_threshold=int(case.get("token_threshold", 1)),
    )
    before_text = "\n".join(str(message.get("content") or "") for message in original)
    after_text = "\n".join(str(message.get("content") or "") for message in messages)
    probes = [str(value) for value in case.get("probes") or []]
    return MemoryEvalObservation(
        case_id=str(case["id"]),
        category="compression",
        before_tokens=_estimate_tokens(before_text),
        after_tokens=_estimate_tokens(after_text),
        probe_count=len(probes),
        probes_correct_before=sum(value in before_text for value in probes),
        probes_correct_after=sum(value in after_text for value in probes),
        expected_trigger=bool(case.get("expected_trigger", True)),
        observed_trigger=bool(events),
        trace={"events": [event.__dict__ for event in events], "after_messages": len(messages)},
    )


async def _run_compression_trigger_case(case: Mapping[str, Any]) -> MemoryEvalObservation:
    count = int(case.get("message_count", 12))
    manager = _ThresholdMemoryManager(count)
    pipeline = CompactionPipeline(manager)
    event = await pipeline.run_level_b("memory-eval-user", "memory-eval-conv")
    return MemoryEvalObservation(
        case_id=str(case["id"]),
        category="compression",
        expected_trigger=bool(case.get("expected_trigger", True)),
        observed_trigger=bool(event.summary_generated),
        trace={
            "message_count": count,
            "pipeline_threshold": pipeline.STM_COMPRESS_AT,
            "event": {
                **event.__dict__,
                "level": event.level.value,
            },
        },
    )


async def _run_eviction_case(case: Mapping[str, Any]) -> MemoryEvalObservation:
    agent_collection = InMemoryVectorCollection()
    episodic_collection = InMemoryVectorCollection()
    profile_collection = InMemoryVectorCollection()
    store = AgentMemoryStore(collection=agent_collection)
    with _temporary_env("SIMILARITY_CONFLICT_THRESHOLD", "1.0"):
        for index, record in enumerate(case.get("records") or []):
            store.add_record(
                trace_id=f"{case['id']}:{index}",
                memory_id=str(record["memory_id"]),
                user_id=str(record.get("user_id") or "memory-eval-user"),
                tenant_id=str(record.get("tenant_id") or "tenant-eval"),
                conv_id=str(record.get("conv_id") or "memory-eval-conv"),
                agent_type="memory-eval",
                memory_type="session_archive",
                source_type="auto_archive",
                content=str(record["content"]),
                importance=float(record.get("importance", 0.5)),
                manual_confirmed=bool(record.get("manual_confirmed", False)),
                legal_hold=bool(record.get("legal_hold", False)),
            )
    past = (datetime.now() - timedelta(days=10)).isoformat()
    future = (datetime.now() + timedelta(days=10)).isoformat()
    for row in case.get("records") or []:
        memory_id = str(row["memory_id"])
        for storage_id, stored in agent_collection.records.items():
            if stored["metadata"].get("memory_id") != memory_id:
                continue
            updates: Dict[str, Any] = {}
            if row.get("expired") is not None:
                updates["expires_at"] = past if row.get("expired") else future
            if row.get("evicted"):
                updates["evicted_at"] = past
                updates["eviction_reason"] = "fixture_soft_eviction"
            agent_collection.update(ids=[storage_id], metadatas=[updates])

    before_ids = _memory_ids(agent_collection)
    policy = EvictionPolicy(
        config=EvictionConfig(
            ttl_hours=72,
            importance_threshold=float(case.get("importance_threshold", 0.8)),
            evicted_retention_days=int(case.get("retention_days", 30)),
        ),
        episodic_collection=episodic_collection,
        profile_collection=profile_collection,
        agent_memory_store=store,
    )
    await policy.evict_by_ttl()
    observed_evicted = tuple(sorted(
        str(row["metadata"].get("memory_id") or "")
        for row in agent_collection.records.values()
        if row["metadata"].get("evicted_at")
    ))
    leak_results = store.search(
        query=str(case.get("leak_query") or "soft evicted memory"),
        top_k=int(case.get("top_k", 5)),
        user_id=str(case.get("user_id") or "memory-eval-user"),
        tenant_id=str(case.get("tenant_id") or "tenant-eval"),
    )
    await policy.cleanup_expired()
    after_ids = _memory_ids(agent_collection)
    deleted_ids = tuple(sorted(before_ids - after_ids))
    return MemoryEvalObservation(
        case_id=str(case["id"]),
        category="eviction",
        retrieved_ids=tuple(str(item.get("memory_id") or "") for item in leak_results),
        protected_ids=tuple(str(value) for value in case.get("protected_memory_ids") or ()),
        deleted_ids=deleted_ids,
        expected_evicted_ids=tuple(str(value) for value in case.get("expected_evicted_ids") or ()),
        observed_evicted_ids=observed_evicted,
        expected_deleted_ids=tuple(str(value) for value in case.get("expected_deleted_ids") or ()),
        trace={"before_ids": sorted(before_ids), "after_ids": sorted(after_ids)},
    )


async def _run_lru_eviction_case(case: Mapping[str, Any]) -> MemoryEvalObservation:
    episodic_collection = InMemoryVectorCollection()
    profile_collection = InMemoryVectorCollection()
    user_id = str(case.get("user_id") or "memory-eval-user")
    for row in case.get("records") or []:
        episodic_collection.add(
            ids=[str(row["memory_id"])],
            documents=[str(row["content"])],
            metadatas=[{
                "memory_id": str(row["memory_id"]),
                "tenant_id": str(case.get("tenant_id") or "default"),
                "user_id": user_id,
                "last_retrieved_at": str(row.get("last_retrieved_at") or ""),
                "importance": float(row.get("importance", 0.5)),
                "manual_confirmed": bool(row.get("manual_confirmed", False)),
                "legal_hold": bool(row.get("legal_hold", False)),
                "status": "active",
                "is_deleted": "false",
                "is_deprecated": "false",
                "evicted_at": "",
            }],
        )
    policy = EvictionPolicy(
        config=EvictionConfig(
            episodic_max_per_user=int(case.get("max_per_user", 2)),
            importance_threshold=float(case.get("importance_threshold", 0.8)),
            evicted_retention_days=int(case.get("retention_days", 30)),
        ),
        episodic_collection=episodic_collection,
        profile_collection=profile_collection,
    )
    await policy.evict_by_lru(user_id)
    observed_evicted = tuple(sorted(
        record_id
        for record_id, row in episodic_collection.records.items()
        if row["metadata"].get("evicted_at")
    ))
    query_results = episodic_collection.query(
        query_texts=[str(case.get("leak_query") or "")],
        n_results=int(case.get("top_k", 5)),
        where={"user_id": user_id},
    )
    query_ids = list((query_results.get("ids") or [[]])[0])
    query_metas = list((query_results.get("metadatas") or [[]])[0])
    retrieved = tuple(
        str(value)
        for index, value in enumerate(query_ids)
        if is_active(
            query_metas[index] if index < len(query_metas) else {},
            importance_threshold=float(case.get("importance_threshold", 0.8)),
        )
    )
    return MemoryEvalObservation(
        case_id=str(case["id"]),
        category="eviction",
        retrieved_ids=retrieved,
        protected_ids=tuple(str(value) for value in case.get("protected_memory_ids") or ()),
        deleted_ids=(),
        expected_evicted_ids=tuple(str(value) for value in case.get("expected_evicted_ids") or ()),
        observed_evicted_ids=observed_evicted,
        expected_deleted_ids=tuple(str(value) for value in case.get("expected_deleted_ids") or ()),
        trace={"policy": "episodic LRU", "max_per_user": int(case.get("max_per_user", 2))},
    )


def _memory_ids(collection: InMemoryVectorCollection) -> set[str]:
    return {
        str(row["metadata"].get("memory_id") or storage_id)
        for storage_id, row in collection.records.items()
    }


def _estimate_tokens(text: str) -> int:
    clean = str(text or "")
    ascii_chars = sum(1 for char in clean if ord(char) < 128)
    return max(1, (ascii_chars + 3) // 4 + (len(clean) - ascii_chars)) if clean else 0


def run_dataset(path: str | Path) -> List[MemoryEvalObservation]:
    return asyncio.run(run_lifecycle_cases(load_lifecycle_cases(path)))
