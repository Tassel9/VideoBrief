from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterable, List, Sequence


_RANGE_PATTERN = re.compile(
    r"(?<!\d)(?P<start>(?:\d{1,2}:)?\d{1,2}:\d{2})\s*[-–—~至]\s*"
    r"(?P<end>(?:\d{1,2}:)?\d{1,2}:\d{2})(?!\d)"
)


@dataclass(frozen=True)
class EvidenceRange:
    start_ms: int
    end_ms: int
    label: str


@dataclass(frozen=True)
class VideoEvidenceValidation:
    applies: bool
    valid: bool
    citation_count: int
    valid_citation_count: int
    covered_range_count: int
    invalid_citations: tuple[str, ...]
    available_ranges: tuple[EvidenceRange, ...]
    grounding_score: float
    coverage_score: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class VideoEvidenceValidator:
    """Deterministically checks answer timestamps against retrieved video evidence."""

    def validate(
        self,
        response: str,
        evidence_items: Sequence[Dict[str, Any]],
    ) -> VideoEvidenceValidation:
        video_items = [item for item in evidence_items if str(item.get("modality") or "") == "video"]
        available = self._available_ranges(video_items)
        if not video_items:
            return VideoEvidenceValidation(False, True, 0, 0, 0, (), (), 1.0, 1.0)
        citations = []
        for match in _RANGE_PATTERN.finditer(str(response or "")):
            start_ms = _timestamp_ms(match.group("start"))
            end_ms = _timestamp_ms(match.group("end"))
            citations.append(EvidenceRange(start_ms, end_ms, match.group(0)))
        valid_count = 0
        covered_ranges = set()
        invalid: List[str] = []
        for citation in citations:
            overlaps = {
                index
                for index, item in enumerate(available)
                if citation.end_ms > item.start_ms and citation.start_ms < item.end_ms
            }
            if citation.end_ms <= citation.start_ms or not overlaps:
                invalid.append(citation.label)
            else:
                valid_count += 1
                covered_ranges.update(overlaps)
        citation_count = len(citations)
        grounding_score = valid_count / citation_count if citation_count else 0.0
        coverage_score = len(covered_ranges) / len(available) if available else 0.0
        return VideoEvidenceValidation(
            applies=True,
            valid=bool(available) and citation_count > 0 and not invalid,
            citation_count=citation_count,
            valid_citation_count=valid_count,
            covered_range_count=len(covered_ranges),
            invalid_citations=tuple(invalid),
            available_ranges=tuple(available),
            grounding_score=grounding_score,
            coverage_score=coverage_score,
        )

    @staticmethod
    def _available_ranges(items: Iterable[Dict[str, Any]]) -> List[EvidenceRange]:
        result: List[EvidenceRange] = []
        seen = set()
        for item in items:
            start = item.get("start_ms")
            end = item.get("end_ms")
            if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end > start:
                key = (int(start), int(end))
                if key not in seen:
                    seen.add(key)
                    result.append(EvidenceRange(key[0], key[1], str(item.get("timecode") or "")))
            for match in _RANGE_PATTERN.finditer(str(item.get("content_preview") or item.get("content") or "")):
                key = (_timestamp_ms(match.group("start")), _timestamp_ms(match.group("end")))
                if key[1] > key[0] and key not in seen:
                    seen.add(key)
                    result.append(EvidenceRange(key[0], key[1], match.group(0)))
        result.sort(key=lambda value: (value.start_ms, value.end_ms))
        return result


def _timestamp_ms(value: str) -> int:
    parts = [int(part) for part in str(value).split(":")]
    if len(parts) == 2:
        minutes, seconds = parts
        hours = 0
    elif len(parts) == 3:
        hours, minutes, seconds = parts
    else:
        return 0
    return max((hours * 3600 + minutes * 60 + seconds) * 1000, 0)
