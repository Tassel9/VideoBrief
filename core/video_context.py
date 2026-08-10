from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split()).strip()


def format_timestamp(timestamp_ms: int) -> str:
    total_seconds = max(int(timestamp_ms), 0) // 1000
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


@dataclass(frozen=True)
class TranscriptSpan:
    start_ms: int
    end_ms: int
    text: str
    provider: str = ""
    model: str = ""
    confidence: Optional[float] = None

    def __post_init__(self) -> None:
        if self.start_ms < 0 or self.end_ms <= self.start_ms:
            raise ValueError("invalid transcript span range")
        object.__setattr__(self, "text", _clean_text(self.text))
        object.__setattr__(self, "provider", _clean_text(self.provider))
        object.__setattr__(self, "model", _clean_text(self.model))


@dataclass(frozen=True)
class FrameEvidence:
    timestamp_ms: int
    frame_ref: str
    ocr_text: str = ""
    caption: str = ""
    perceptual_hash: str = ""
    provider: str = ""
    model: str = ""

    def __post_init__(self) -> None:
        if self.timestamp_ms < 0:
            raise ValueError("frame timestamp cannot be negative")
        if not _clean_text(self.frame_ref):
            raise ValueError("frame_ref is required")
        for name in ("frame_ref", "ocr_text", "caption", "perceptual_hash", "provider", "model"):
            object.__setattr__(self, name, _clean_text(getattr(self, name)))

    @property
    def text(self) -> str:
        parts = []
        if self.ocr_text:
            parts.append(f"OCR: {self.ocr_text}")
        if self.caption:
            parts.append(f"画面: {self.caption}")
        return "；".join(parts)


@dataclass(frozen=True)
class VideoSegment:
    start_ms: int
    end_ms: int
    transcript: str = ""
    ocr_texts: tuple[str, ...] = ()
    captions: tuple[str, ...] = ()
    frame_refs: tuple[str, ...] = ()
    evidence: tuple[FrameEvidence, ...] = ()

    def __post_init__(self) -> None:
        if self.start_ms < 0 or self.end_ms <= self.start_ms:
            raise ValueError("invalid video segment range")
        object.__setattr__(self, "transcript", _clean_text(self.transcript))
        object.__setattr__(self, "ocr_texts", _clean_tuple(self.ocr_texts))
        object.__setattr__(self, "captions", _clean_tuple(self.captions))
        object.__setattr__(self, "frame_refs", _clean_tuple(self.frame_refs))
        object.__setattr__(self, "evidence", tuple(self.evidence or ()))
        for item in self.evidence:
            if not self.start_ms <= item.timestamp_ms < self.end_ms:
                raise ValueError("frame evidence is outside its segment")

    @property
    def has_content(self) -> bool:
        return bool(self.transcript or self.ocr_texts or self.captions)

    @property
    def text(self) -> str:
        parts = []
        if self.transcript:
            parts.append(f"ASR: {self.transcript}")
        if self.ocr_texts:
            parts.append("OCR: " + "；".join(self.ocr_texts))
        if self.captions:
            parts.append("画面: " + "；".join(self.captions))
        return "\n".join(parts)

    @property
    def timestamp_label(self) -> str:
        return f"{format_timestamp(self.start_ms)}-{format_timestamp(self.end_ms)}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "transcript": self.transcript,
            "ocr_texts": list(self.ocr_texts),
            "captions": list(self.captions),
            "frame_refs": list(self.frame_refs),
            "evidence": [asdict(item) for item in self.evidence],
        }

    @classmethod
    def from_dict(cls, value: Dict[str, Any]) -> "VideoSegment":
        evidence = tuple(
            FrameEvidence(**item)
            for item in (value.get("evidence") or [])
            if isinstance(item, dict)
        )
        return cls(
            start_ms=int(value.get("start_ms") or 0),
            end_ms=int(value.get("end_ms") or 0),
            transcript=str(value.get("transcript") or ""),
            ocr_texts=tuple(value.get("ocr_texts") or ()),
            captions=tuple(value.get("captions") or ()),
            frame_refs=tuple(value.get("frame_refs") or ()),
            evidence=evidence,
        )


@dataclass(frozen=True)
class VideoContext:
    media_id: str
    source: str
    duration_ms: int
    segments: tuple[VideoSegment, ...]
    user_goal: str = ""
    summary: str = ""
    warnings: tuple[str, ...] = ()
    pipeline_version: str = "video-context-v1"

    def __post_init__(self) -> None:
        if not _clean_text(self.media_id):
            raise ValueError("media_id is required")
        if not _clean_text(self.source):
            raise ValueError("video source is required")
        if self.duration_ms <= 0:
            raise ValueError("duration_ms must be positive")
        ordered = tuple(sorted(self.segments or (), key=lambda item: (item.start_ms, item.end_ms)))
        if not ordered:
            raise ValueError("video context requires at least one segment")
        if any(item.end_ms > self.duration_ms + 1000 for item in ordered):
            raise ValueError("video segment exceeds declared duration")
        object.__setattr__(self, "media_id", _clean_text(self.media_id))
        object.__setattr__(self, "source", str(self.source).strip())
        object.__setattr__(self, "segments", ordered)
        object.__setattr__(self, "user_goal", _clean_text(self.user_goal))
        object.__setattr__(self, "summary", _clean_text(self.summary))
        object.__setattr__(self, "warnings", _clean_tuple(self.warnings))
        object.__setattr__(self, "pipeline_version", _clean_text(self.pipeline_version))

    @property
    def transcript_text(self) -> str:
        return "\n".join(item.transcript for item in self.segments if item.transcript)

    def to_index_text(self) -> str:
        lines = []
        if self.summary:
            lines.append(f"[视频摘要]\n{self.summary}")
        for segment in self.segments:
            if segment.has_content:
                lines.append(f"[{segment.timestamp_label}]\n{segment.text}")
        return "\n\n".join(lines)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "media_id": self.media_id,
            "source": self.source,
            "duration_ms": self.duration_ms,
            "segments": [item.to_dict() for item in self.segments],
            "user_goal": self.user_goal,
            "summary": self.summary,
            "warnings": list(self.warnings),
            "pipeline_version": self.pipeline_version,
        }

    @classmethod
    def from_dict(cls, value: Dict[str, Any]) -> "VideoContext":
        return cls(
            media_id=str(value.get("media_id") or ""),
            source=str(value.get("source") or ""),
            duration_ms=int(value.get("duration_ms") or 0),
            segments=tuple(
                VideoSegment.from_dict(item)
                for item in (value.get("segments") or [])
                if isinstance(item, dict)
            ),
            user_goal=str(value.get("user_goal") or ""),
            summary=str(value.get("summary") or ""),
            warnings=tuple(value.get("warnings") or ()),
            pipeline_version=str(value.get("pipeline_version") or "video-context-v1"),
        )


@dataclass(frozen=True)
class SelectedVideoContext:
    summary: str
    recent_segments: tuple[VideoSegment, ...]
    recalled_segments: tuple[VideoSegment, ...]
    selected_segments: tuple[VideoSegment, ...]
    trace: Dict[str, Any] = field(default_factory=dict)

    def to_prompt_text(self) -> str:
        parts = [f"[全局摘要]\n{self.summary or '暂无摘要'}"]
        if self.recent_segments:
            parts.append("[最近片段]\n" + _segments_text(self.recent_segments))
        if self.recalled_segments:
            parts.append("[目标相关召回]\n" + _segments_text(self.recalled_segments))
        return "\n\n".join(parts)


SemanticScorer = Callable[[str, VideoSegment], float]


class LongVideoContextSelector:
    """Select global summary + recent timeline + goal-relevant segments.

    The selector is deterministic by default. A production embedding/RAG scorer
    can be injected through ``semantic_scorer`` without changing the context
    contract or the trace shape.
    """

    def __init__(
        self,
        *,
        recent_window_ms: int = 5 * 60_000,
        recent_limit: int = 4,
        recall_limit: int = 6,
        total_limit: int = 10,
        semantic_scorer: Optional[SemanticScorer] = None,
    ) -> None:
        if recent_window_ms <= 0 or recent_limit < 0 or recall_limit < 0 or total_limit <= 0:
            raise ValueError("invalid long-video context limits")
        self.recent_window_ms = recent_window_ms
        self.recent_limit = recent_limit
        self.recall_limit = recall_limit
        self.total_limit = total_limit
        self.semantic_scorer = semantic_scorer or _lexical_score

    def select(self, context: VideoContext, goal: str = "") -> SelectedVideoContext:
        clean_goal = _clean_text(goal or context.user_goal)
        recent_cutoff = max(0, context.duration_ms - self.recent_window_ms)
        recent_candidates = [item for item in context.segments if item.end_ms > recent_cutoff]
        recent = tuple(recent_candidates[-self.recent_limit :]) if self.recent_limit else ()
        recent_keys = {_segment_key(item) for item in recent}

        scored: List[tuple[float, VideoSegment]] = []
        if clean_goal and self.recall_limit:
            for segment in context.segments:
                if _segment_key(segment) in recent_keys or not segment.has_content:
                    continue
                try:
                    score = float(self.semantic_scorer(clean_goal, segment))
                except Exception:
                    score = 0.0
                if math.isfinite(score) and score > 0:
                    scored.append((score, segment))
        scored.sort(key=lambda item: (-item[0], item[1].start_ms, item[1].end_ms))
        recalled = tuple(item[1] for item in scored[: self.recall_limit])

        combined: List[VideoSegment] = []
        seen = set()
        for segment in (*recent, *recalled):
            key = _segment_key(segment)
            if key in seen:
                continue
            seen.add(key)
            combined.append(segment)
            if len(combined) >= self.total_limit:
                break
        combined.sort(key=lambda item: (item.start_ms, item.end_ms))

        summary = context.summary or _deterministic_summary(context.segments)
        return SelectedVideoContext(
            summary=summary,
            recent_segments=recent,
            recalled_segments=recalled,
            selected_segments=tuple(combined),
            trace={
                "strategy": "summary_recent_semantic",
                "goal": clean_goal,
                "summary_source": "stored" if context.summary else "deterministic_fallback",
                "recent_cutoff_ms": recent_cutoff,
                "recent_ranges": [_range_dict(item) for item in recent],
                "recalled_ranges": [
                    {**_range_dict(item), "score": round(score, 6)}
                    for score, item in scored[: self.recall_limit]
                ],
                "selected_ranges": [_range_dict(item) for item in combined],
                "total_limit": self.total_limit,
            },
        )


def merge_timeline(
    transcripts: Iterable[TranscriptSpan],
    frames: Iterable[FrameEvidence],
    *,
    duration_ms: int,
    segment_ms: int = 60_000,
) -> tuple[VideoSegment, ...]:
    if duration_ms <= 0 or segment_ms <= 0:
        raise ValueError("duration_ms and segment_ms must be positive")
    windows: Dict[int, Dict[str, Any]] = {}

    def bucket(timestamp_ms: int) -> Dict[str, Any]:
        start = max(timestamp_ms, 0) // segment_ms * segment_ms
        return windows.setdefault(start, {"transcripts": [], "frames": []})

    for span in transcripts:
        bucket(span.start_ms)["transcripts"].append(span)
    for frame in frames:
        if frame.timestamp_ms <= duration_ms:
            bucket(min(frame.timestamp_ms, max(duration_ms - 1, 0)))["frames"].append(frame)

    segments = []
    for start_ms, content in sorted(windows.items()):
        end_ms = min(start_ms + segment_ms, duration_ms)
        if end_ms <= start_ms:
            continue
        transcript = " ".join(span.text for span in content["transcripts"] if span.text)
        frame_items = tuple(sorted(content["frames"], key=lambda item: item.timestamp_ms))
        segment = VideoSegment(
            start_ms=start_ms,
            end_ms=end_ms,
            transcript=transcript,
            ocr_texts=tuple(item.ocr_text for item in frame_items if item.ocr_text),
            captions=tuple(item.caption for item in frame_items if item.caption),
            frame_refs=tuple(item.frame_ref for item in frame_items),
            evidence=frame_items,
        )
        if segment.has_content:
            segments.append(segment)
    return tuple(segments)


def _clean_tuple(values: Sequence[Any]) -> tuple[str, ...]:
    result = []
    seen = set()
    for value in values or ():
        clean = _clean_text(value)
        if clean and clean not in seen:
            seen.add(clean)
            result.append(clean)
    return tuple(result)


def _segments_text(segments: Sequence[VideoSegment]) -> str:
    return "\n\n".join(f"[{item.timestamp_label}]\n{item.text}" for item in segments if item.has_content)


def _segment_key(segment: VideoSegment) -> tuple[int, int]:
    return segment.start_ms, segment.end_ms


def _range_dict(segment: VideoSegment) -> Dict[str, int]:
    return {"start_ms": segment.start_ms, "end_ms": segment.end_ms}


def _deterministic_summary(segments: Sequence[VideoSegment], limit: int = 1200) -> str:
    snippets = []
    for item in segments:
        text = item.transcript or (item.ocr_texts[0] if item.ocr_texts else "") or (
            item.captions[0] if item.captions else ""
        )
        clean = _clean_text(text)
        if clean:
            snippets.append(f"[{format_timestamp(item.start_ms)}] {clean[:180]}")
        if sum(len(value) for value in snippets) >= limit:
            break
    return "；".join(snippets)[:limit]


def _lexical_score(goal: str, segment: VideoSegment) -> float:
    goal_tokens = _tokens(goal)
    segment_tokens = _tokens(segment.text)
    if not goal_tokens or not segment_tokens:
        return 0.0
    overlap = goal_tokens & segment_tokens
    if not overlap:
        return 0.0
    return len(overlap) / math.sqrt(len(goal_tokens) * len(segment_tokens))


def _tokens(value: str) -> set[str]:
    clean = _clean_text(value).lower()
    words = set(re.findall(r"[a-z0-9_]+", clean))
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", clean))
    chars = set(chinese)
    bigrams = {chinese[index : index + 2] for index in range(max(len(chinese) - 1, 0))}
    return words | chars | bigrams
