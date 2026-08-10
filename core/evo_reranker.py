"""Context-aware reranking client and deterministic sequence assembly.

The main DocFlow process deliberately depends only on HTTP contracts.  The
EvoEmbedding/PyTorch runtime lives in an independently deployed GPU service so
its model dependencies and failures cannot destabilise the API process.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import ssl
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import httpx


logger = logging.getLogger(__name__)

EVO_SCHEMA_VERSION = "evo-rerank-v1"
EVO_MODES = {"disabled", "shadow", "enforce"}
EVO_ADMISSION_POLICIES = {"protected_top_k", "legacy_open"}
_CELL_RE = re.compile(r"([A-Za-z]+)(\d+)")
_TEMPORAL_OR_CONFLICT_TERMS = (
    "最新", "当前", "现在", "此前", "之前", "后来", "更新", "版本", "过期", "冲突", "时间", "生效",
    "latest", "current", "previous", "before", "after", "updated", "version", "expired", "conflict",
)
_CURRENT_QUERY_TERMS = (
    "最新", "当前", "现在", "目前", "当前生效", "当前确认",
    "latest", "current", "currently", "present state", "effective version",
)
_HISTORICAL_QUERY_TERMS = (
    "此前", "之前", "当时", "历史", "上一版", "旧版", "截至", "截止", "某时", "指定日期",
    "previous", "before", "historical", "at that time", "as of", "on that date", "earlier",
)
_AS_OF_DATE_RE = re.compile(
    r"(?:19|20)\d{2}(?:[-/.年]\d{1,2})?(?:[-/.月]\d{1,2}日?)?"
)
_INVALID_STATE_TERMS = (
    "草案", "尚未生效", "未生效", "没有确认", "未确认", "等待", "过期", "作废", "无效", "被拒绝",
    "draft", "not effective", "unconfirmed", "pending", "expired", "obsolete", "invalid", "rejected",
)
_SUPERSEDED_STATE_TERMS = (
    "旧版", "旧状态", "旧偏好", "旧记录", "历史记录", "最初", "原先", "此前", "曾经", "已被替代", "上一版",
    "old", "previous", "originally", "formerly", "superseded", "replaced",
)
_POSITIVE_STATE_TERMS = (
    "当前", "最新", "已生效", "生效版本", "明确确认", "已确认", "确认完成", "已关闭", "已完成",
    "current", "latest", "effective", "confirmed", "closed", "completed",
)
_INVALID_METADATA_STATUSES = {
    "draft", "pending", "expired", "obsolete", "invalid", "rejected", "unconfirmed", "superseded",
}
_CURRENT_METADATA_STATUSES = {
    "active", "current", "effective", "confirmed", "completed", "closed", "approved", "final",
}
_POLICY_METADATA_KEYS = (
    "is_current", "is_deprecated", "is_deleted", "expires_at", "valid_from", "valid_to",
    "effective_from", "effective_to", "created_at", "status", "state", "verified_level",
    "entity_id", "ticket_id", "preference_key", "fact_key",
)
_AUTHORITY_KEY_FIELDS = ("entity_id", "ticket_id", "preference_key", "fact_key")
_EXPLICIT_IDENTIFIER_RE = re.compile(
    r"(?i)(?:[#A-Z_-]*[A-Z_-]\d[A-Z0-9_.:/-]*|[A-Z0-9_.:/-]*\d[A-Z_-][A-Z0-9_.:/-]*)"
)
_SUBJECT_WORD_RE = re.compile(r"[a-z][a-z0-9_-]{2,}|[\u4e00-\u9fff]{2,}", re.IGNORECASE)
_STATE_ASSERTION_TERMS = (
    "状态", "偏好", "版本", "配置", "超时", "设置", "期限", "地址", "区域", "部署",
    "status", "state", "preference", "version", "configuration", "timeout", "setting", "region", "deployment", "traffic",
)
_NUMERIC_QUERY_TERMS = (
    "多少", "多久", "多长", "几天", "几小时", "时限", "期限",
    "how many", "how long", "duration", "deadline", "timeout",
)
_NUMERIC_ANSWER_RE = re.compile(
    r"(?:\d+(?:\.\d+)?|[一二三四五六七八九十百]+)\s*(?:business\s+days?|个?工作日|天|日|小时|分钟|秒|周|月|年|days?|hours?|minutes?|seconds?|weeks?|months?|years?)",
    re.IGNORECASE,
)
_NEGATED_SCOPE_TERMS = (
    "不适用", "不适用于", "不包括", "排除", "not apply", "does not apply", "excluded from", "not applicable",
)
_DATE_RE = re.compile(r"((?:19|20)\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?")


_SUBJECT_STOP_TERMS = {
    "the", "and", "for", "what", "which", "this", "that", "with", "from", "about",
    "latest", "current", "currently", "previous", "historical", "status", "state",
    "version", "preference", "effective", "confirmed", "completed", "closed", "pending",
}


def _env_float(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _env_int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).encode("utf-8", errors="ignore").decode("utf-8")


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _estimate_tokens(text: str) -> int:
    """Use a conservative tokenizer-free estimate in the CPU API process."""
    text = _clean_text(text)
    if not text:
        return 0
    ascii_chars = sum(1 for char in text if ord(char) < 128)
    non_ascii = len(text) - ascii_chars
    return max(1, int(math.ceil(ascii_chars / 4.0)) + non_ascii)


def _truncate_to_token_budget(text: str, budget: int) -> str:
    if budget <= 0:
        return ""
    text = _clean_text(text)
    if _estimate_tokens(text) <= budget:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if _estimate_tokens(text[:middle]) <= budget:
            low = middle
        else:
            high = middle - 1
    return text[:low]


@dataclass(frozen=True)
class EvoRerankConfig:
    surface: str
    mode: str = "disabled"
    base_url: str = ""
    token: str = ""
    timeout_seconds: float = 3.0
    weight: float = 0.50
    temporal_weight: float = 0.65
    semantic_weight: Optional[float] = None
    temporal_evo_weight: Optional[float] = None
    admission_policy: str = "protected_top_k"
    max_groups: int = 4
    max_segments_per_group: int = 64
    max_total_tokens: int = 12000
    max_candidates: int = 32
    max_segment_chars: int = 6000
    failure_threshold: int = 5
    circuit_open_seconds: float = 60.0
    ca_cert: str = ""
    client_cert: str = ""
    client_key: str = ""

    def __post_init__(self) -> None:
        if self.surface not in {"document", "agent_memory"}:
            raise ValueError("Evo rerank surface must be document or agent_memory")
        if self.mode not in EVO_MODES:
            raise ValueError("Evo rerank mode must be disabled, shadow, or enforce")
        if self.admission_policy not in EVO_ADMISSION_POLICIES:
            raise ValueError("Evo admission policy must be protected_top_k or legacy_open")
        if not 0.0 <= self.weight <= 1.0:
            raise ValueError("Evo rerank weight must be between 0 and 1")
        if not 0.0 <= self.temporal_weight <= 1.0:
            raise ValueError("Evo temporal weight must be between 0 and 1")
        for value in (self.semantic_weight, self.temporal_evo_weight):
            if value is not None and not 0.0 <= value <= 1.0:
                raise ValueError("Evo profile weights must be between 0 and 1")
        if min(self.max_groups, self.max_segments_per_group, self.max_total_tokens, self.max_candidates) < 1:
            raise ValueError("Evo rerank limits must be positive")
        if self.failure_threshold < 1 or self.circuit_open_seconds <= 0:
            raise ValueError("Evo rerank circuit breaker configuration is invalid")

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "surface": self.surface,
            "mode": self.mode,
            "base_url_configured": bool(self.base_url),
            "mtls_configured": bool(self.client_cert),
            "timeout_seconds": self.timeout_seconds,
            "weight": self.weight,
            "temporal_weight": self.temporal_weight,
            "semantic_weight": self.semantic_weight,
            "temporal_evo_weight": self.temporal_evo_weight,
            "admission_policy": self.admission_policy,
            "max_groups": self.max_groups,
            "max_segments_per_group": self.max_segments_per_group,
            "max_total_tokens": self.max_total_tokens,
            "max_candidates": self.max_candidates,
            "max_segment_chars": self.max_segment_chars,
            "failure_threshold": self.failure_threshold,
            "circuit_open_seconds": self.circuit_open_seconds,
        }

    def config_hash(self) -> str:
        canonical = json.dumps(self.to_public_dict(), sort_keys=True, separators=(",", ":"))
        return _sha256_text(canonical)

    @classmethod
    def from_env(cls, surface: str) -> "EvoRerankConfig":
        prefix = "EVO_DOCUMENT" if surface == "document" else "EVO_MEMORY"
        # Dev120 calibration selected the smaller common weight. Release
        # parameters remain environment-overridable and must be frozen again
        # before running the held-out Release set.
        default_weight = 0.50
        legacy_weight = _env_float(f"{prefix}_WEIGHT", default_weight)
        return cls(
            surface=surface,
            mode=os.getenv(f"{prefix}_MODE", "disabled").strip().lower(),
            base_url=os.getenv("EVO_RERANK_URL", "").strip().rstrip("/"),
            token=os.getenv("EVO_RERANK_TOKEN", "").strip(),
            timeout_seconds=_env_float(f"{prefix}_TIMEOUT_SECONDS", 3.0),
            weight=legacy_weight,
            temporal_weight=_env_float(f"{prefix}_TEMPORAL_WEIGHT", 0.65),
            semantic_weight=_env_float(f"{prefix}_SEMANTIC_WEIGHT", 0.65),
            temporal_evo_weight=_env_float(f"{prefix}_TEMPORAL_EVO_WEIGHT", legacy_weight),
            admission_policy=os.getenv(
                f"{prefix}_ADMISSION_POLICY", "protected_top_k"
            ).strip().lower(),
            max_groups=_env_int("EVO_RERANK_MAX_GROUPS", 4),
            max_segments_per_group=_env_int("EVO_RERANK_MAX_SEGMENTS", 64),
            max_total_tokens=_env_int("EVO_RERANK_MAX_TOKENS", 12000),
            max_candidates=_env_int("EVO_RERANK_MAX_CANDIDATES", 32),
            max_segment_chars=_env_int("EVO_RERANK_MAX_SEGMENT_CHARS", 6000),
            failure_threshold=_env_int("EVO_RERANK_FAILURE_THRESHOLD", 5),
            circuit_open_seconds=_env_float("EVO_RERANK_CIRCUIT_OPEN_SECONDS", 60.0),
            ca_cert=os.getenv("EVO_RERANK_CA_CERT", "").strip(),
            client_cert=os.getenv("EVO_RERANK_CLIENT_CERT", "").strip(),
            client_key=os.getenv("EVO_RERANK_CLIENT_KEY", "").strip(),
        )


@dataclass(frozen=True)
class EvoSegment:
    segment_id: str
    order: int
    text: str
    policy_metadata: Dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    def to_dict(self) -> Dict[str, Any]:
        return {"segment_id": self.segment_id, "order": self.order, "text": self.text}


@dataclass(frozen=True)
class EvoGroup:
    stream_id: str
    segments: Tuple[EvoSegment, ...]
    candidate_ids: Tuple[str, ...]
    truncated: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stream_id": self.stream_id,
            "segments": [segment.to_dict() for segment in self.segments],
            "candidate_ids": list(self.candidate_ids),
            "truncated": self.truncated,
        }


@dataclass
class EvoRerankOutcome:
    mode: str
    scores: Dict[str, float] = field(default_factory=dict)
    raw_scores: Dict[str, float] = field(default_factory=dict)
    ranks: Dict[str, int] = field(default_factory=dict)
    trace: Dict[str, Any] = field(default_factory=dict)
    failed: bool = False


class EvoRerankerClient:
    """No-retry async client with a per-process circuit breaker."""

    def __init__(
        self,
        config: EvoRerankConfig,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config
        self._transport = transport
        self._consecutive_failures = 0
        self._opened_until = 0.0
        # The client is also constructed by synchronous call sites and can be
        # reused across multiple ``asyncio.run`` loops in tests/legacy paths.
        # A small process-local lock avoids binding circuit state to one loop.
        self._state_lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.config.mode in {"shadow", "enforce"}

    async def rerank(self, query: str, groups: Sequence[EvoGroup]) -> EvoRerankOutcome:
        started = time.monotonic()
        if not self.enabled:
            return EvoRerankOutcome(mode=self.config.mode, trace={"status": "disabled"})
        if not groups:
            return EvoRerankOutcome(mode=self.config.mode, trace={"status": "bypassed", "reason": "no_groups"})
        if not self.config.base_url:
            return self._failed_outcome("configuration_error", "missing_base_url", started)

        now = time.monotonic()
        with self._state_lock:
            if now < self._opened_until:
                return self._failed_outcome("circuit_open", "failure_threshold_reached", started)

        request_id = str(uuid.uuid4())
        body = {
            "schema_version": EVO_SCHEMA_VERSION,
            "request_id": request_id,
            "surface": self.config.surface,
            "query": _clean_text(query),
            "groups": [group.to_dict() for group in groups],
        }
        canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        request_hash = _sha256_text(canonical)
        headers = {"Content-Type": "application/json", "X-Request-ID": request_id}
        if self.config.token:
            headers["Authorization"] = f"Bearer {self.config.token}"

        try:
            verify: Any = self._ssl_context()
            timeout = httpx.Timeout(self.config.timeout_seconds)
            async with httpx.AsyncClient(
                timeout=timeout,
                verify=verify,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    f"{self.config.base_url}/v1/rerank",
                    headers=headers,
                    json=body,
                )
                response.raise_for_status()
                payload = response.json()
            outcome = self._parse_response(payload, groups, request_hash, started)
            with self._state_lock:
                self._consecutive_failures = 0
                self._opened_until = 0.0
            return outcome
        except Exception as exc:  # fail closed to the existing ranker
            failure_type = type(exc).__name__
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            with self._state_lock:
                self._consecutive_failures += 1
                if self._consecutive_failures >= self.config.failure_threshold:
                    self._opened_until = time.monotonic() + self.config.circuit_open_seconds
            logger.warning("Evo reranker request failed: %s", failure_type)
            reason = f"http_{status_code}" if status_code is not None else "request_failed"
            return self._failed_outcome(failure_type, reason, started, request_hash=request_hash)

    def _parse_response(
        self,
        payload: Dict[str, Any],
        groups: Sequence[EvoGroup],
        request_hash: str,
        started: float,
    ) -> EvoRerankOutcome:
        if payload.get("schema_version") != EVO_SCHEMA_VERSION:
            raise ValueError("unexpected Evo rerank response schema")
        allowed_ids = {candidate_id for group in groups for candidate_id in group.candidate_ids}
        scores: Dict[str, float] = {}
        raw_scores: Dict[str, float] = {}
        ranks: Dict[str, int] = {}
        for row in payload.get("results") or []:
            segment_id = str(row.get("segment_id") or "")
            if not segment_id or segment_id not in allowed_ids or segment_id in scores:
                raise ValueError("invalid or duplicate Evo result segment_id")
            raw = float(row.get("cosine_score"))
            if not math.isfinite(raw) or raw < -1.000001 or raw > 1.000001:
                raise ValueError("invalid Evo cosine score")
            raw = min(max(raw, -1.0), 1.0)
            raw_scores[segment_id] = raw
            scores[segment_id] = round((raw + 1.0) / 2.0, 6)
            ranks[segment_id] = int(row.get("evo_rank") or 0)
        return EvoRerankOutcome(
            mode=self.config.mode,
            scores=scores,
            raw_scores=raw_scores,
            ranks=ranks,
            trace={
                "status": "ok",
                "mode": self.config.mode,
                "request_hash": request_hash,
                "model_id": str(payload.get("model_id") or ""),
                "model_revision": str(payload.get("model_revision") or ""),
                "model_sha256": str(payload.get("model_sha256") or ""),
                "tokenizer_id": str(payload.get("tokenizer_id") or ""),
                "tokenizer_revision": str(payload.get("tokenizer_revision") or ""),
                "upstream_revision": str(payload.get("upstream_revision") or ""),
                "group_count": len(groups),
                "candidate_count": len(allowed_ids),
                "result_count": len(scores),
                "truncated": bool(payload.get("truncated")),
                "service_duration_ms": round(float(payload.get("duration_ms") or 0.0), 3),
                "client_duration_ms": round((time.monotonic() - started) * 1000, 3),
            },
        )

    def _failed_outcome(
        self,
        failure_type: str,
        reason: str,
        started: float,
        *,
        request_hash: str = "",
    ) -> EvoRerankOutcome:
        return EvoRerankOutcome(
            mode=self.config.mode,
            failed=True,
            trace={
                "status": "fallback",
                "mode": self.config.mode,
                "failure_type": failure_type,
                "reason": reason,
                "request_hash": request_hash,
                "client_duration_ms": round((time.monotonic() - started) * 1000, 3),
            },
        )

    def _ssl_context(self) -> Any:
        if not any((self.config.ca_cert, self.config.client_cert, self.config.client_key)):
            return True
        context = ssl.create_default_context(cafile=self.config.ca_cert or None)
        if self.config.client_cert:
            context.load_cert_chain(self.config.client_cert, self.config.client_key or None)
        return context


def _candidate_id(item: Dict[str, Any]) -> str:
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    explicit = item.get("chunk_id") or item.get("memory_id") or metadata.get("chunk_id") or metadata.get("memory_id")
    if explicit:
        return str(explicit)
    doc_id = str(item.get("doc_id") or metadata.get("doc_id") or "")
    chunk = item.get("chunk", metadata.get("chunk_index", metadata.get("chunk", 0)))
    if doc_id:
        return f"{doc_id}:{chunk}"
    return "content:" + _sha256_text(_clean_text(item.get("content")))[:20]


def _candidate_policy_metadata(item: Dict[str, Any]) -> Dict[str, Any]:
    """Return the small allow-listed metadata surface used by authority policy."""
    nested = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    result: Dict[str, Any] = {}
    for key in _POLICY_METADATA_KEYS:
        value = item.get(key, nested.get(key))
        if value not in (None, ""):
            result[key] = value
    return result


def _metadata_authority_key(segment: EvoSegment) -> Optional[Tuple[str, str]]:
    for field_name in _AUTHORITY_KEY_FIELDS:
        value = str(segment.policy_metadata.get(field_name) or "").strip().lower()
        if value:
            return field_name, value
    return None


def _explicit_identifiers(text: str) -> set[str]:
    values: set[str] = set()
    for match in _EXPLICIT_IDENTIFIER_RE.finditer(_clean_text(text)):
        value = match.group(0).strip("#").lower()
        if len(value) < 2 or re.fullmatch(r"\d{4}[-/.]\d{1,2}(?:[-/.]\d{1,2})?", value):
            continue
        values.add(value)
    return values


def _is_subject_stop(term: str) -> bool:
    lowered = term.lower()
    if lowered in _SUBJECT_STOP_TERMS:
        return True
    state_vocabulary = " ".join(
        _CURRENT_QUERY_TERMS
        + _HISTORICAL_QUERY_TERMS
        + _INVALID_STATE_TERMS
        + _SUPERSEDED_STATE_TERMS
        + _POSITIVE_STATE_TERMS
        + _STATE_ASSERTION_TERMS
    ).lower()
    return len(lowered) <= 4 and lowered in state_vocabulary


def _subject_terms(text: str) -> set[str]:
    terms: set[str] = set()
    for match in _SUBJECT_WORD_RE.finditer(_clean_text(text).lower()):
        token = match.group(0)
        values = [token]
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", token):
            values.extend(token[index:index + 2] for index in range(len(token) - 1))
        for value in values:
            if not _is_subject_stop(value):
                terms.add(value)
    return terms


def _subject_match(
    left: EvoSegment,
    right: EvoSegment,
    query: str,
) -> Tuple[bool, str]:
    left_metadata = _metadata_authority_key(left)
    right_metadata = _metadata_authority_key(right)
    if left_metadata or right_metadata:
        if left_metadata and left_metadata == right_metadata:
            return True, f"metadata:{left_metadata[0]}:{left_metadata[1]}"
        return False, ""
    shared_identifiers = _explicit_identifiers(left.text) & _explicit_identifiers(right.text)
    if shared_identifiers:
        return True, "identifier:" + sorted(shared_identifiers)[0]
    shared_query_terms = _subject_terms(left.text) & _subject_terms(right.text) & _subject_terms(query)
    if len(shared_query_terms) >= 2:
        return True, "terms:" + "|".join(sorted(shared_query_terms))
    return False, ""


def _subject_cluster_key(segment: EvoSegment, query: str) -> str:
    metadata = _metadata_authority_key(segment)
    if metadata:
        return f"metadata:{metadata[0]}:{metadata[1]}"
    identifiers = _explicit_identifiers(segment.text) & _explicit_identifiers(query)
    if identifiers:
        return "identifier:" + sorted(identifiers)[0]
    related_terms = _subject_terms(segment.text) & _subject_terms(query)
    if len(related_terms) >= 2:
        return "terms:" + "|".join(sorted(related_terms))
    return ""


def _matches_explicit_query_subject(segment: EvoSegment, query_identifiers: set[str]) -> bool:
    """Restrict mixed-subject streams when the query names a concrete id."""
    if not query_identifiers:
        return True
    metadata = _metadata_authority_key(segment)
    if metadata and metadata[1] in query_identifiers:
        return True
    return bool(_explicit_identifiers(segment.text) & query_identifiers)


def _document_stream_id(item: Dict[str, Any]) -> str:
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    doc_id = str(item.get("doc_id") or metadata.get("doc_id") or _candidate_id(item))
    sheet = str(metadata.get("sheet_name") or "").strip()
    table = str(metadata.get("table_id") or metadata.get("table_name") or "").strip()
    suffix = table or sheet
    return f"document:{doc_id}:{suffix}" if suffix else f"document:{doc_id}"


def _document_order(item: Dict[str, Any]) -> Optional[Tuple[int, int, int, str]]:
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    cell_range = str(metadata.get("cell_range") or "")
    cell = _CELL_RE.search(cell_range)
    if cell:
        column = 0
        for char in cell.group(1).upper():
            column = (column * 26) + (ord(char) - 64)
        return (int(metadata.get("sheet_index") or 0), int(cell.group(2)), column, _candidate_id(item))
    for key in ("chunk_index", "chunk", "page_number", "page"):
        value = item.get(key, metadata.get(key))
        if value not in (None, ""):
            try:
                return (0, int(value), 0, _candidate_id(item))
            except (TypeError, ValueError):
                continue
    return None


def _memory_stream_id(item: Dict[str, Any]) -> str:
    scope = str(item.get("visibility_scope") or "conversation")
    tenant = str(item.get("tenant_id") or "default")
    user = str(item.get("user_id") or "")
    if scope == "conversation":
        identity = str(item.get("source_conv_id") or item.get("conv_id") or "")
    elif scope == "document":
        identity = str(item.get("source_doc_id") or item.get("doc_id") or "")
    else:
        identity = user
    return f"memory:{tenant}:{user}:{scope}:{identity}"


def _memory_order(item: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    created_at = str(item.get("created_at") or (item.get("metadata") or {}).get("created_at") or "")
    if not created_at:
        return None
    return created_at, _candidate_id(item)


def _bounded_groups(
    candidates: Sequence[Dict[str, Any]],
    context_items: Sequence[Dict[str, Any]],
    *,
    config: EvoRerankConfig,
    stream_fn: Any,
    order_fn: Any,
    query: str,
) -> List[EvoGroup]:
    candidate_streams: Dict[str, List[Dict[str, Any]]] = {}
    stream_priority: Dict[str, int] = {}
    for index, item in enumerate(candidates[: config.max_candidates]):
        stream = stream_fn(item)
        candidate_streams.setdefault(stream, []).append(item)
        stream_priority.setdefault(stream, index)
    selected_streams = sorted(candidate_streams, key=lambda stream: stream_priority[stream])[: config.max_groups]

    context_by_stream: Dict[str, List[Dict[str, Any]]] = {stream: [] for stream in selected_streams}
    for item in list(context_items) + list(candidates):
        stream = stream_fn(item)
        if stream in context_by_stream:
            context_by_stream[stream].append(item)

    groups: List[EvoGroup] = []
    remaining_tokens = max(config.max_total_tokens - _estimate_tokens(query), 0)
    if remaining_tokens <= 0:
        return groups
    remaining_candidate_count = sum(len(candidate_streams[stream]) for stream in selected_streams)
    for stream in selected_streams:
        candidate_rows = candidate_streams[stream]
        candidate_by_id = {_candidate_id(item): item for item in candidate_rows}
        ordered_rows: List[Tuple[Any, Dict[str, Any]]] = []
        seen: set[str] = set()
        reliable = True
        for item in context_by_stream[stream]:
            item_id = _candidate_id(item)
            if item_id in seen:
                continue
            order_key = order_fn(item)
            if order_key is None:
                reliable = False
                continue
            seen.add(item_id)
            ordered_rows.append((order_key, item))
        if not reliable and len(ordered_rows) < 2:
            continue
        ordered_rows.sort(key=lambda pair: pair[0])
        candidate_ids = tuple(_candidate_id(item) for item in candidate_rows if _candidate_id(item) in seen)
        if not candidate_ids:
            continue

        positions = { _candidate_id(item): index for index, (_, item) in enumerate(ordered_rows) }
        candidate_positions = [positions[item_id] for item_id in candidate_ids]
        priority_rows = sorted(
            enumerate(ordered_rows),
            key=lambda pair: (
                min(abs(pair[0] - position) for position in candidate_positions),
                pair[0],
            ),
        )
        selected_indexes = set(candidate_positions)
        for index, _ in priority_rows:
            if len(selected_indexes) >= config.max_segments_per_group:
                break
            selected_indexes.add(index)

        segments: List[EvoSegment] = []
        truncated = len(selected_indexes) < len(ordered_rows)
        for output_order, index in enumerate(sorted(selected_indexes)):
            item = ordered_rows[index][1]
            text = _clean_text(item.get("content"))[: config.max_segment_chars]
            if not text:
                continue
            token_count = _estimate_tokens(text)
            is_candidate = _candidate_id(item) in candidate_ids
            reserved_for_candidates = max(remaining_candidate_count, 0) * 8
            if not is_candidate and token_count > max(remaining_tokens - reserved_for_candidates, 0):
                truncated = True
                continue
            if is_candidate:
                per_candidate_budget = max(1, remaining_tokens // max(remaining_candidate_count, 1))
                if token_count > per_candidate_budget:
                    text = _truncate_to_token_budget(text, per_candidate_budget)
                    token_count = _estimate_tokens(text) if text else 0
                    truncated = True
                remaining_candidate_count = max(0, remaining_candidate_count - 1)
            elif token_count > remaining_tokens:
                text = _truncate_to_token_budget(text, remaining_tokens)
                token_count = _estimate_tokens(text)
                truncated = True
            if not text:
                continue
            remaining_tokens = max(0, remaining_tokens - token_count)
            item_id = _candidate_id(item)
            policy_source = candidate_by_id.get(item_id, item)
            segments.append(EvoSegment(
                item_id,
                output_order,
                text,
                _candidate_policy_metadata(policy_source),
            ))
        segment_ids = {segment.segment_id for segment in segments}
        surviving_candidates = tuple(item_id for item_id in candidate_ids if item_id in segment_ids)
        if surviving_candidates and segments:
            groups.append(EvoGroup(stream, tuple(segments), surviving_candidates, truncated))
        if remaining_tokens <= 0:
            break
    return groups


def build_document_groups(
    candidates: Sequence[Dict[str, Any]],
    context_items: Optional[Sequence[Dict[str, Any]]],
    config: EvoRerankConfig,
    query: str = "",
) -> List[EvoGroup]:
    return _bounded_groups(
        candidates,
        context_items or [],
        config=config,
        stream_fn=_document_stream_id,
        order_fn=_document_order,
        query=query,
    )


def build_memory_groups(
    items: Sequence[Dict[str, Any]], config: EvoRerankConfig, query: str = ""
) -> List[EvoGroup]:
    return _bounded_groups(
        items,
        [],
        config=config,
        stream_fn=_memory_stream_id,
        order_fn=_memory_order,
        query=query,
    )


def should_rerank_document(intent: str, query: str, candidates: Sequence[Dict[str, Any]]) -> Tuple[bool, str]:
    if len(candidates) < 2:
        return False, "fewer_than_two_candidates"
    if intent != "exact_term":
        return True, "semantic_or_cross_document"
    lowered = _clean_text(query).lower()
    if any(term in lowered for term in _TEMPORAL_OR_CONFLICT_TERMS):
        return True, "exact_term_with_temporal_or_conflict_signal"
    return False, "exact_term_bypass"


def temporal_query_mode(query: str) -> str:
    """Classify latest-state, historical/as-of, and non-temporal queries."""
    lowered = _clean_text(query).lower()
    latest_override = any(term in lowered for term in ("截至目前", "截止目前", "as of now"))
    if not latest_override and (
        _AS_OF_DATE_RE.search(lowered)
        or any(term in lowered for term in _HISTORICAL_QUERY_TERMS)
    ):
        return "historical"
    if latest_override or any(term in lowered for term in _CURRENT_QUERY_TERMS):
        return "latest"
    return "semantic"


def is_current_state_query(query: str) -> bool:
    """Return whether the query explicitly asks for the latest valid state."""
    return temporal_query_mode(query) == "latest"


def fusion_profile(query: str) -> str:
    return "temporal_latest" if is_current_state_query(query) else "semantic"


def effective_evo_weight(config: EvoRerankConfig, query: str) -> float:
    if is_current_state_query(query):
        return config.temporal_evo_weight if config.temporal_evo_weight is not None else config.weight
    return config.semantic_weight if config.semantic_weight is not None else config.weight


def _normalize_score_map(values: Dict[str, float]) -> Dict[str, float]:
    """Min-max calibrate a score family without assuming its original scale."""
    finite = {
        str(item_id): float(value)
        for item_id, value in values.items()
        if math.isfinite(float(value))
    }
    if not finite:
        return {}
    low, high = min(finite.values()), max(finite.values())
    if high - low <= 1e-12:
        return {item_id: 0.5 for item_id in finite}
    return {
        item_id: round((value - low) / (high - low), 6)
        for item_id, value in finite.items()
    }


def _segment_date(segment: EvoSegment) -> Optional[Tuple[int, int, int]]:
    for key in ("effective_from", "valid_from", "created_at"):
        value = str(segment.policy_metadata.get(key) or "")
        match = _DATE_RE.search(value)
        if match:
            return tuple(int(part) for part in match.groups())
    match = _DATE_RE.search(_clean_text(segment.text))
    return tuple(int(part) for part in match.groups()) if match else None


def _query_date(query: str) -> Optional[Tuple[int, int, int]]:
    match = _DATE_RE.search(_clean_text(query))
    return tuple(int(part) for part in match.groups()) if match else None


def _is_state_assertion(text: str) -> bool:
    lowered = _clean_text(text).lower()
    return any(term in lowered for term in _STATE_ASSERTION_TERMS)


def _numeric_specificity(query: str, groups: Sequence[EvoGroup]) -> Dict[str, float]:
    lowered = _clean_text(query).lower()
    if temporal_query_mode(query) != "semantic" or not any(term in lowered for term in _NUMERIC_QUERY_TERMS):
        return {}
    values = {
        segment.segment_id: float(bool(_NUMERIC_ANSWER_RE.search(_clean_text(segment.text))))
        for group in groups
        for segment in group.segments
        if segment.segment_id in group.candidate_ids
    }
    return values if any(values.values()) else {}


def _metadata_flag(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _explicit_temporal_role(segment: EvoSegment) -> Tuple[str, str]:
    metadata = segment.policy_metadata
    status = str(metadata.get("status") or metadata.get("state") or "").strip().lower()
    if _metadata_flag(metadata.get("is_deleted")) or _metadata_flag(metadata.get("is_deprecated")):
        return "invalid", "metadata_invalid"
    if status == "superseded" or metadata.get("valid_to") or metadata.get("effective_to"):
        return "superseded", "metadata_ended"
    if status in _INVALID_METADATA_STATUSES:
        return "invalid", "metadata_status"
    if _metadata_flag(metadata.get("is_current")) or status in _CURRENT_METADATA_STATUSES:
        return "current_authority", "metadata_current"

    lowered = _clean_text(segment.text).lower()
    # Explicit current wording is an authoritative negative state too, e.g.
    # "current deployment is not complete". It therefore precedes invalid
    # substring checks.
    if any(term in lowered for term in _CURRENT_QUERY_TERMS):
        return "current_authority", "text_current"
    if any(term in lowered for term in _INVALID_STATE_TERMS):
        return "invalid", "text_invalid"
    if any(term in lowered for term in _SUPERSEDED_STATE_TERMS):
        return "superseded", "text_superseded"
    if any(term in lowered for term in _POSITIVE_STATE_TERMS):
        return "current_authority", "text_authoritative"
    return "unknown", "none"


def _temporal_authority_decisions(
    query: str,
    groups: Sequence[EvoGroup],
    authority_scores: Dict[str, float],
) -> Dict[str, Dict[str, Any]]:
    """Infer temporal roles within each stream; never compare across streams."""
    mode = temporal_query_mode(query)
    if mode == "historical":
        target = _query_date(query)
        if target is None:
            return {}
        decisions: Dict[str, Dict[str, Any]] = {}
        for group in groups:
            by_id = {segment.segment_id: segment for segment in group.segments}
            dated = {
                candidate_id: _segment_date(by_id[candidate_id])
                for candidate_id in group.candidate_ids
                if candidate_id in by_id and _segment_date(by_id[candidate_id]) is not None
            }
            eligible = [candidate_id for candidate_id, date in dated.items() if date <= target]
            if not eligible:
                continue
            anchor_id = max(eligible, key=lambda value: (dated[value], int(by_id[value].order)))
            orders = [int(segment.order) for segment in group.segments]
            low, high = min(orders), max(orders)
            for candidate_id in group.candidate_ids:
                segment = by_id.get(candidate_id)
                if segment is None:
                    continue
                recency = 0.5 if high == low else (int(segment.order) - low) / (high - low)
                explicit_role, explicit_reason = _explicit_temporal_role(segment)
                if candidate_id == anchor_id:
                    role, reason, score = "historical_authority", "as_of_anchor", 1.0
                elif explicit_role == "invalid":
                    role, reason, score = "invalid", explicit_reason, 0.0
                elif explicit_role == "current_authority" and dated.get(candidate_id) is None:
                    role, reason, score = "out_of_time", "undated_current_after_as_of", 0.0
                elif dated.get(candidate_id) and dated[candidate_id] > target:
                    role, reason, score = "out_of_time", "after_query_time", 0.0
                else:
                    role, reason, score = "support", "historical_context", 0.35 + (0.45 * recency)
                decisions[candidate_id] = {
                    "role": role,
                    "reason": reason,
                    "score": round(score, 6),
                    "stream_hash": _sha256_text(group.stream_id),
                }
        return decisions
    if mode != "latest":
        return {}
    decisions: Dict[str, Dict[str, Any]] = {}
    for group in groups:
        if not group.segments:
            continue
        orders = [int(segment.order) for segment in group.segments]
        low, high = min(orders), max(orders)
        by_id = {segment.segment_id: segment for segment in group.segments}
        explicit = {
            candidate_id: _explicit_temporal_role(by_id[candidate_id])
            for candidate_id in group.candidate_ids
            if candidate_id in by_id
        }
        current_ids = [
            candidate_id for candidate_id, (role, _) in explicit.items()
            if role == "current_authority"
        ]
        anchor_id = max(current_ids, key=lambda value: int(by_id[value].order)) if current_ids else ""
        if not anchor_id:
            # Inference is deliberately conservative: only the final ordered
            # candidate may become an implicit anchor, and only when it is one
            # of the two strongest authority signals.
            eligible = [
                candidate_id for candidate_id, (role, _) in explicit.items()
                if role not in {"invalid", "superseded"}
            ]
            ranked_signal = sorted(
                eligible,
                key=lambda value: authority_scores.get(value, 0.0),
                reverse=True,
            )
            final_id = max(eligible, key=lambda value: int(by_id[value].order)) if eligible else ""
            if (
                final_id
                and len(eligible) >= 2
                and final_id in ranked_signal[:2]
                and authority_scores.get(final_id, 0.0) >= 0.60
            ):
                anchor_id = final_id
                explicit[anchor_id] = ("current_authority", "order_semantic_anchor")
        if not anchor_id:
            continue
        anchor_order = int(by_id[anchor_id].order)
        for candidate_id in group.candidate_ids:
            segment = by_id.get(candidate_id)
            if segment is None:
                continue
            recency = 0.5 if high == low else (int(segment.order) - low) / (high - low)
            explicit_role, reason = explicit.get(candidate_id, ("unknown", "none"))
            if candidate_id == anchor_id:
                role, reason, score = "current_authority", reason, 1.0
            elif explicit_role == "invalid":
                role, score = "invalid", 0.0
            elif explicit_role in {"current_authority", "superseded"} and int(segment.order) < anchor_order:
                role, reason, score = "superseded", "earlier_authority", 0.05 * recency
            elif (
                int(segment.order) < anchor_order
                and authority_scores.get(candidate_id, 0.0) >= 0.50
                and _is_state_assertion(segment.text)
            ):
                role, reason, score = "superseded", "semantic_state_superseded", 0.05 * recency
            else:
                role, reason, score = "support", "context_support", 0.35 + (0.45 * recency)
            decisions[candidate_id] = {
                "role": role,
                "reason": reason,
                "score": round(score, 6),
                "stream_hash": _sha256_text(group.stream_id),
            }
    return decisions


def _subject_safe_temporal_authority_decisions(
    query: str,
    groups: Sequence[EvoGroup],
    authority_scores: Dict[str, float],
) -> Dict[str, Dict[str, Any]]:
    """Infer authority only between candidates proven to describe one subject."""
    mode = temporal_query_mode(query)
    query_identifiers = _explicit_identifiers(query)
    decisions: Dict[str, Dict[str, Any]] = {}
    if mode == "historical":
        target = _query_date(query)
        if target is None:
            return decisions
        for group in groups:
            by_id = {segment.segment_id: segment for segment in group.segments}
            clusters: Dict[str, List[str]] = {}
            for candidate_id in group.candidate_ids:
                segment = by_id.get(candidate_id)
                if segment is None:
                    continue
                if not _matches_explicit_query_subject(segment, query_identifiers):
                    continue
                key = _subject_cluster_key(segment, query)
                if key:
                    clusters.setdefault(key, []).append(candidate_id)
            for authority_key, candidate_ids in clusters.items():
                dated = {
                    candidate_id: _segment_date(by_id[candidate_id])
                    for candidate_id in candidate_ids
                    if _segment_date(by_id[candidate_id]) is not None
                }
                eligible = [candidate_id for candidate_id, date in dated.items() if date <= target]
                if not eligible:
                    continue
                anchor_id = max(
                    eligible,
                    key=lambda value: (dated[value], int(by_id[value].order)),
                )
                orders = [int(by_id[value].order) for value in candidate_ids]
                low, high = min(orders), max(orders)
                for candidate_id in candidate_ids:
                    segment = by_id[candidate_id]
                    recency = 0.5 if high == low else (int(segment.order) - low) / (high - low)
                    explicit_role, explicit_reason = _explicit_temporal_role(segment)
                    if candidate_id == anchor_id:
                        role, reason, score = "historical_authority", "as_of_anchor", 1.0
                    elif explicit_role == "invalid":
                        role, reason, score = "invalid", explicit_reason, 0.0
                    elif explicit_role == "current_authority" and dated.get(candidate_id) is None:
                        role, reason, score = "out_of_time", "undated_current_after_as_of", 0.0
                    elif dated.get(candidate_id) and dated[candidate_id] > target:
                        role, reason, score = "out_of_time", "after_query_time", 0.0
                    else:
                        role, reason, score = "support", "historical_context", 0.35 + (0.45 * recency)
                    decisions[candidate_id] = {
                        "role": role,
                        "reason": reason,
                        "score": round(score, 6),
                        "stream_hash": _sha256_text(group.stream_id),
                        "authority_key_hash": _sha256_text(authority_key),
                    }
        return decisions
    if mode != "latest":
        return decisions

    for group in groups:
        if not group.segments:
            continue
        by_id = {segment.segment_id: segment for segment in group.segments}
        explicit = {
            candidate_id: _explicit_temporal_role(by_id[candidate_id])
            for candidate_id in group.candidate_ids
            if candidate_id in by_id
        }
        anchors = [
            candidate_id for candidate_id, (role, _) in explicit.items()
            if role == "current_authority"
            and _matches_explicit_query_subject(by_id[candidate_id], query_identifiers)
        ]
        if not anchors:
            eligible = [
                candidate_id for candidate_id, (role, _) in explicit.items()
                if role not in {"invalid", "superseded"}
                and _is_state_assertion(by_id[candidate_id].text)
                and _matches_explicit_query_subject(by_id[candidate_id], query_identifiers)
            ]
            ranked_signal = sorted(
                eligible,
                key=lambda value: authority_scores.get(value, 0.0),
                reverse=True,
            )
            final_id = max(eligible, key=lambda value: int(by_id[value].order)) if eligible else ""
            if (
                final_id
                and len(eligible) >= 2
                and final_id in ranked_signal[:2]
                and authority_scores.get(final_id, 0.0) >= 0.60
            ):
                anchors = [final_id]
                explicit[final_id] = ("current_authority", "order_semantic_anchor")

        for anchor_id in anchors:
            anchor = by_id[anchor_id]
            metadata_key = _metadata_authority_key(anchor)
            anchor_key = (
                f"metadata:{metadata_key[0]}:{metadata_key[1]}"
                if metadata_key else _subject_cluster_key(anchor, query)
            )
            if not anchor_key:
                anchor_key = f"anchor:{anchor_id}"
            decisions[anchor_id] = {
                "role": "current_authority",
                "reason": explicit[anchor_id][1],
                "score": 1.0,
                "stream_hash": _sha256_text(group.stream_id),
                "authority_key_hash": _sha256_text(anchor_key),
            }

        for candidate_id in group.candidate_ids:
            if candidate_id in decisions or candidate_id not in by_id:
                continue
            candidate = by_id[candidate_id]
            matching: List[Tuple[int, str, str]] = []
            for anchor_id in anchors:
                matches, authority_key = _subject_match(candidate, by_id[anchor_id], query)
                if matches:
                    matching.append((int(by_id[anchor_id].order), anchor_id, authority_key))
            if not matching:
                continue
            _, anchor_id, authority_key = max(matching)
            anchor_order = int(by_id[anchor_id].order)
            orders = [int(segment.order) for segment in group.segments]
            low, high = min(orders), max(orders)
            recency = 0.5 if high == low else (int(candidate.order) - low) / (high - low)
            explicit_role, reason = explicit.get(candidate_id, ("unknown", "none"))
            if explicit_role == "invalid":
                role, score = "invalid", 0.0
            elif explicit_role in {"current_authority", "superseded"} and int(candidate.order) < anchor_order:
                role, reason, score = "superseded", "earlier_authority", 0.05 * recency
            elif (
                int(candidate.order) < anchor_order
                and authority_scores.get(candidate_id, 0.0) >= 0.50
                and _is_state_assertion(candidate.text)
            ):
                role, reason, score = "superseded", "semantic_state_superseded", 0.05 * recency
            else:
                role, reason, score = "support", "context_support", 0.35 + (0.45 * recency)
            decisions[candidate_id] = {
                "role": role,
                "reason": reason,
                "score": round(score, 6),
                "stream_hash": _sha256_text(group.stream_id),
                "authority_key_hash": _sha256_text(authority_key),
            }
    return decisions


def fuse_evo_scores(
    *,
    query: str,
    groups: Sequence[EvoGroup],
    base_scores: Dict[str, float],
    evo_scores: Dict[str, float],
    evo_weight: float,
    temporal_weight: float,
    temporal_policy_enabled: bool = True,
    authority_signal: str = "evo",
) -> Tuple[Dict[str, float], Dict[str, Any]]:
    """Calibrate and fuse base, Evo semantic, and optional temporal scores.

    Only candidates with an Evo response are returned. Callers must preserve
    the original score/order for candidates outside the selected Evo streams.
    """
    if not 0.0 <= evo_weight <= 1.0 or not 0.0 <= temporal_weight <= 1.0:
        raise ValueError("Evo fusion weights must be between 0 and 1")
    if authority_signal not in {"evo", "base"}:
        raise ValueError("authority_signal must be evo or base")
    candidate_ids = [item_id for item_id in base_scores if item_id in evo_scores]
    calibrated_base = _normalize_score_map({item_id: base_scores[item_id] for item_id in candidate_ids})
    calibrated_evo = _normalize_score_map({item_id: evo_scores[item_id] for item_id in candidate_ids})
    specificity = _numeric_specificity(query, groups)
    contextual_evo = dict(calibrated_evo)
    group_penalties: Dict[str, float] = {}
    if specificity:
        for group in groups:
            group_ids = [item_id for item_id in group.candidate_ids if item_id in calibrated_evo]
            if not group_ids:
                continue
            group_max = max(calibrated_evo[item_id] for item_id in group_ids)
            negated_scope = any(
                any(term in _clean_text(segment.text).lower() for term in _NEGATED_SCOPE_TERMS)
                for segment in group.segments
            )
            for item_id in group_ids:
                contextual_evo[item_id] = round(
                    (0.40 * calibrated_evo[item_id]) + (0.60 * group_max), 6
                )
                group_penalties[item_id] = 0.15 if negated_scope else 0.0
    authority_scores = calibrated_evo if authority_signal == "evo" else calibrated_base
    decisions = (
        _subject_safe_temporal_authority_decisions(query, groups, authority_scores)
        if temporal_policy_enabled else {}
    )
    temporal_applied = bool(decisions)
    final_scores: Dict[str, float] = {}
    rows: List[Dict[str, Any]] = []
    for item_id in candidate_ids:
        semantic = (
            ((1.0 - evo_weight) * calibrated_base[item_id])
            + (evo_weight * contextual_evo[item_id])
        )
        if specificity:
            semantic = (0.60 * semantic) + (0.40 * specificity.get(item_id, 0.0))
            semantic = max(0.0, semantic - group_penalties.get(item_id, 0.0))
        decision = decisions.get(item_id)
        temporal = decision.get("score") if decision else None
        final = semantic
        if temporal is not None:
            final = ((1.0 - temporal_weight) * semantic) + (temporal_weight * temporal)
        final_scores[item_id] = round(final, 6)
        rows.append({
            "segment_id": item_id,
            "base_normalized": calibrated_base[item_id],
            "evo_normalized": calibrated_evo[item_id],
            "evo_contextual": contextual_evo[item_id],
            "answer_specificity": specificity.get(item_id),
            "group_scope_penalty": group_penalties.get(item_id),
            "semantic_fused": round(semantic, 6),
            "temporal_score": temporal,
            "temporal_role": decision.get("role") if decision else None,
            "suppression_reason": decision.get("reason") if decision else None,
            "authority_key_hash": decision.get("authority_key_hash") if decision else None,
            "final_score": final_scores[item_id],
        })
    return final_scores, {
        "score_calibration": "candidate_minmax",
        "evo_weight": evo_weight,
        "temporal_weight": temporal_weight,
        "fusion_profile": fusion_profile(query),
        "temporal_query_mode": temporal_query_mode(query),
        "temporal_applied": temporal_applied,
        "fused_scores": rows,
    }


def select_fused_candidate_ids(
    ranked_ids: Sequence[str],
    fusion_trace: Dict[str, Any],
    *,
    return_budget: Optional[int] = None,
    control_ids: Optional[Sequence[str]] = None,
    admission_policy: str = "legacy_open",
    preserve_tail: bool = False,
) -> List[str]:
    """Apply authority suppression and optional protected Top-K admission."""
    if admission_policy not in EVO_ADMISSION_POLICIES:
        raise ValueError("unknown Evo admission policy")
    rows = {
        str(row.get("segment_id") or ""): row
        for row in fusion_trace.get("fused_scores") or []
    }
    has_current = any(
        row.get("temporal_role") in {"current_authority", "historical_authority"}
        for row in rows.values()
    )
    suppressed = {
        item_id for item_id in ranked_ids
        if has_current and (rows.get(item_id) or {}).get("temporal_role") in {
            "invalid", "superseded", "out_of_time"
        }
    }
    open_selected = [
        item_id for item_id in ranked_ids
        if item_id not in suppressed
    ]
    if admission_policy == "legacy_open" or not control_ids:
        fusion_trace.update({
            "admission_policy": "legacy_open",
            "protected_ids": [],
            "admitted_ids": open_selected[: max(0, int(return_budget))] if return_budget is not None else list(open_selected),
            "backfilled_ids": [],
            "admission_reason": "legacy_open_order",
        })
        return (
            open_selected[: max(0, int(return_budget))]
            if return_budget is not None else open_selected
        )

    control_order = list(dict.fromkeys(str(value) for value in control_ids))
    budget = len(control_order) if return_budget is None else max(0, int(return_budget))
    protected = control_order[:budget]
    protected_set = set(protected)
    ranked_protected = [item_id for item_id in open_selected if item_id in protected_set]
    admitted = ranked_protected + [
        item_id for item_id in protected
        if item_id not in ranked_protected and item_id not in suppressed
    ]
    backfilled: List[str] = []
    if has_current and len(admitted) < budget:
        for item_id in control_order[budget:]:
            if item_id in suppressed or item_id in admitted:
                continue
            admitted.append(item_id)
            backfilled.append(item_id)
            if len(admitted) >= budget:
                break
    admitted = admitted[:budget]
    tail = [
        item_id for item_id in control_order
        if item_id not in admitted and item_id not in suppressed
    ]
    tail.extend(
        item_id for item_id in open_selected
        if item_id not in admitted and item_id not in tail
    )
    fusion_trace.update({
        "admission_policy": "protected_top_k",
        "protected_ids": protected,
        "admitted_ids": admitted,
        "backfilled_ids": backfilled,
        "admission_reason": (
            "temporal_authority_backfill" if has_current else "semantic_protected_pool"
        ),
    })
    return admitted + tail if preserve_tail else admitted


def _normalize_values(items: Sequence[Dict[str, Any]], field_name: str) -> Dict[str, float]:
    return _normalize_score_map({
        _candidate_id(item): float(item.get(field_name) or 0.0)
        for item in items
    })


class EvoDocumentReranker:
    def __init__(self, config: Optional[EvoRerankConfig] = None, *, transport: Any = None) -> None:
        self.config = config or EvoRerankConfig.from_env("document")
        self.client = EvoRerankerClient(self.config, transport=transport)

    @property
    def enabled(self) -> bool:
        return self.client.enabled

    async def rerank(
        self,
        *,
        query: str,
        intent: str,
        candidates: Sequence[Dict[str, Any]],
        context_items: Optional[Sequence[Dict[str, Any]]] = None,
        return_budget: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        control = [dict(item) for item in candidates]
        allowed, reason = should_rerank_document(intent, query, control)
        if not self.enabled or not allowed:
            return control, {"status": "disabled" if not self.enabled else "bypassed", "reason": reason}
        groups = build_document_groups(control, context_items, self.config, query=query)
        outcome = await self.client.rerank(query, groups)
        trace = dict(outcome.trace)
        trace["surface"] = "document"
        trace["group_stream_hashes"] = [_sha256_text(group.stream_id) for group in groups]
        trace["control_ids"] = [_candidate_id(item) for item in control]
        if outcome.failed or not outcome.scores:
            trace["treatment_ids"] = list(trace["control_ids"])
            return control, trace

        trace["candidate_scores"] = [
            {
                "segment_id": segment_id,
                "score": outcome.scores[segment_id],
                "raw_score": outcome.raw_scores[segment_id],
                "rank": outcome.ranks.get(segment_id, 0),
            }
            for segment_id in outcome.scores
        ]

        base_scores = {
            _candidate_id(item): float(item.get("_evo_base_relevance") or 0.0)
            for item in control
        }
        final_scores, fusion_trace = fuse_evo_scores(
            query=query,
            groups=groups,
            base_scores=base_scores,
            evo_scores=outcome.scores,
            evo_weight=effective_evo_weight(self.config, query),
            temporal_weight=self.config.temporal_weight,
        )
        trace.update(fusion_trace)

        treatment: List[Dict[str, Any]] = []
        fused_rows = {
            str(row.get("segment_id") or ""): row
            for row in fusion_trace.get("fused_scores") or []
        }
        original_index = {_candidate_id(item): index for index, item in enumerate(control)}
        for item in control:
            clone = dict(item)
            item_id = _candidate_id(clone)
            if item_id in final_scores:
                evo = outcome.scores[item_id]
                clone["evo_relevance"] = evo
                clone["evo_raw_score"] = outcome.raw_scores[item_id]
                clone["evo_rank"] = outcome.ranks.get(item_id, 0)
                clone["evo_final_relevance"] = final_scores[item_id]
                clone["evo_temporal_role"] = fused_rows[item_id].get("temporal_role")
                clone["evo_suppression_reason"] = fused_rows[item_id].get("suppression_reason")
            treatment.append(clone)
        treatment.sort(
            key=lambda item: (
                float(item.get("evo_final_relevance", item.get("_evo_base_relevance") or 0.0)),
                -original_index[_candidate_id(item)],
            ),
            reverse=True,
        )
        treatment_ids = select_fused_candidate_ids(
            [_candidate_id(item) for item in treatment],
            fusion_trace,
            return_budget=return_budget,
            control_ids=trace["control_ids"],
            admission_policy=self.config.admission_policy,
            preserve_tail=True,
        )
        trace.update(fusion_trace)
        treatment_by_id = {_candidate_id(item): item for item in treatment}
        treatment = [treatment_by_id[item_id] for item_id in treatment_ids]
        trace["treatment_ids"] = treatment_ids
        trace["changed"] = trace["control_ids"] != trace["treatment_ids"]
        return (treatment if self.config.mode == "enforce" else control), trace


class EvoMemoryReranker:
    def __init__(self, config: Optional[EvoRerankConfig] = None, *, transport: Any = None) -> None:
        self.config = config or EvoRerankConfig.from_env("agent_memory")
        self.client = EvoRerankerClient(self.config, transport=transport)

    @property
    def enabled(self) -> bool:
        return self.client.enabled

    async def rerank(
        self,
        *,
        query: str,
        items: Sequence[Dict[str, Any]],
        return_budget: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        control = [dict(item) for item in items]
        if not self.enabled or len(control) < 2:
            return control, {
                "status": "disabled" if not self.enabled else "bypassed",
                "reason": "fewer_than_two_candidates" if len(control) < 2 else "disabled",
                "surface": "agent_memory",
            }
        groups = build_memory_groups(control, self.config, query=query)
        outcome = await self.client.rerank(query, groups)
        trace = dict(outcome.trace)
        trace["surface"] = "agent_memory"
        trace["group_stream_hashes"] = [_sha256_text(group.stream_id) for group in groups]
        trace["control_ids"] = [_candidate_id(item) for item in control]
        if outcome.failed or not outcome.scores:
            trace["treatment_ids"] = list(trace["control_ids"])
            return control, trace

        trace["candidate_scores"] = [
            {
                "segment_id": segment_id,
                "score": outcome.scores[segment_id],
                "raw_score": outcome.raw_scores[segment_id],
                "rank": outcome.ranks.get(segment_id, 0),
            }
            for segment_id in outcome.scores
        ]

        policy_scores = {
            _candidate_id(item): float(item.get("rank_score") or 0.0)
            for item in control
        }
        final_scores, fusion_trace = fuse_evo_scores(
            query=query,
            groups=groups,
            base_scores=policy_scores,
            evo_scores=outcome.scores,
            evo_weight=effective_evo_weight(self.config, query),
            temporal_weight=self.config.temporal_weight,
        )
        trace.update(fusion_trace)
        normalized_policy = _normalize_values(control, "rank_score")
        treatment: List[Dict[str, Any]] = []
        fused_rows = {
            str(row.get("segment_id") or ""): row
            for row in fusion_trace.get("fused_scores") or []
        }
        original_index = {_candidate_id(item): index for index, item in enumerate(control)}
        for item in control:
            clone = dict(item)
            item_id = _candidate_id(clone)
            if item_id in final_scores:
                evo = outcome.scores[item_id]
                clone["evo_relevance"] = evo
                clone["evo_raw_score"] = outcome.raw_scores[item_id]
                clone["evo_rank"] = outcome.ranks.get(item_id, 0)
                clone["evo_final_score"] = final_scores[item_id]
                clone["evo_temporal_role"] = fused_rows[item_id].get("temporal_role")
                clone["evo_suppression_reason"] = fused_rows[item_id].get("suppression_reason")
            treatment.append(clone)
        treatment.sort(
            key=lambda item: (
                float(item.get("evo_final_score", normalized_policy.get(_candidate_id(item), 0.0))),
                -original_index[_candidate_id(item)],
            ),
            reverse=True,
        )
        treatment_ids = select_fused_candidate_ids(
            [_candidate_id(item) for item in treatment],
            fusion_trace,
            return_budget=return_budget,
            control_ids=trace["control_ids"],
            admission_policy=self.config.admission_policy,
            preserve_tail=True,
        )
        trace.update(fusion_trace)
        treatment_by_id = {_candidate_id(item): item for item in treatment}
        treatment = [treatment_by_id[item_id] for item_id in treatment_ids]
        trace["treatment_ids"] = treatment_ids
        trace["changed"] = trace["control_ids"] != trace["treatment_ids"]
        return (treatment if self.config.mode == "enforce" else control), trace


def trace_safe_groups(groups: Iterable[EvoGroup]) -> List[Dict[str, Any]]:
    """Expose identifiers and hashes only; never return segment/query bodies."""
    return [
        {
            "stream_hash": _sha256_text(group.stream_id),
            "segment_ids": [segment.segment_id for segment in group.segments],
            "candidate_ids": list(group.candidate_ids),
            "truncated": group.truncated,
        }
        for group in groups
    ]
