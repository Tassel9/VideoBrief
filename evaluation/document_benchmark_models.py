from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence


SCHEMA_VERSION = "multidoc-eval-v1"
PAIRED_DATASET = "DocFlow-Paired-Bench"
PUBLIC_DATASETS = {
    "OfficeComprehensionBenchmark",
    "OmniDocBench",
    "MP-DocVQA",
    "DocPTBench",
    "XFUND",
    "HiTab",
}
VALID_SPLITS = {"experience_build", "frozen_baseline", "held_out_transfer", "smoke", "release", "regression_forgetting"}
VALID_LANGUAGES = {"zh", "en", "multilingual"}
VALID_MODALITIES = {"pdf_native", "docx", "xlsx", "pdf_scan", "photo", "legacy"}
VALID_ANSWER_TYPES = {"text", "number", "list", "boolean", "rubric", "no_answer", "conflict"}


class BenchmarkSchemaError(ValueError):
    pass


@dataclass(frozen=True)
class EvidenceRef:
    source_id: str
    page_number: Optional[int] = None
    paragraph_index: Optional[int] = None
    sheet_name: Optional[str] = None
    cell_range: Optional[str] = None
    bbox: Optional[Sequence[float]] = None
    block_id: Optional[str] = None

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EvidenceRef":
        bbox = data.get("bbox")
        if bbox is not None:
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                raise BenchmarkSchemaError("evidence bbox must contain four coordinates")
            bbox = tuple(float(value) for value in bbox)
        return cls(
            source_id=str(data.get("source_id") or "").strip(),
            page_number=_optional_int(data.get("page_number", data.get("page"))),
            paragraph_index=_optional_int(data.get("paragraph_index", data.get("paragraph"))),
            sheet_name=_optional_str(data.get("sheet_name", data.get("sheet"))),
            cell_range=_optional_str(data.get("cell_range", data.get("cells"))),
            bbox=bbox,
            block_id=_optional_str(data.get("block_id", data.get("block"))),
        )


@dataclass(frozen=True)
class DocumentBenchmarkCase:
    case_id: str
    dataset: str
    dataset_version: str
    split: str
    language: str
    modality: str
    quality_level: str
    source_group_id: str
    input_file: str
    input_sha256: str
    question: str
    answer_type: str
    gold_answers: Sequence[str]
    numeric_tolerance: Optional[float] = None
    no_answer: bool = False
    expected_source_ids: Sequence[str] = field(default_factory=tuple)
    gold_facts: Sequence[str] = field(default_factory=tuple)
    evidence_refs: Sequence[EvidenceRef] = field(default_factory=tuple)
    tags: Sequence[str] = field(default_factory=tuple)
    difficulty: str = "medium"
    requires_ocr: bool = False
    schema_version: str = SCHEMA_VERSION
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise BenchmarkSchemaError(f"unsupported schema_version: {self.schema_version}")
        required = {
            "case_id": self.case_id,
            "dataset": self.dataset,
            "dataset_version": self.dataset_version,
            "split": self.split,
            "language": self.language,
            "modality": self.modality,
            "source_group_id": self.source_group_id,
            "input_file": self.input_file,
            "question": self.question,
            "answer_type": self.answer_type,
        }
        missing = [name for name, value in required.items() if not str(value).strip()]
        if missing:
            raise BenchmarkSchemaError(f"missing required fields: {', '.join(missing)}")
        if self.split not in VALID_SPLITS:
            raise BenchmarkSchemaError(f"invalid split: {self.split}")
        if self.language not in VALID_LANGUAGES:
            raise BenchmarkSchemaError(f"invalid language: {self.language}")
        if self.modality not in VALID_MODALITIES:
            raise BenchmarkSchemaError(f"invalid modality: {self.modality}")
        if self.answer_type not in VALID_ANSWER_TYPES:
            raise BenchmarkSchemaError(f"invalid answer_type: {self.answer_type}")
        if self.no_answer and self.answer_type not in {"no_answer", "conflict"}:
            raise BenchmarkSchemaError("no_answer cases must use no_answer or conflict answer_type")
        if not self.no_answer and not list(self.gold_answers):
            raise BenchmarkSchemaError("answerable case must provide gold_answers")
        if self.input_sha256 and not _is_sha256(self.input_sha256):
            raise BenchmarkSchemaError("input_sha256 must be a 64-character hexadecimal digest")
        if self.dataset in PUBLIC_DATASETS and self.split == "experience_build":
            raise BenchmarkSchemaError("public benchmark cases cannot enter experience_build")
        if self.dataset in PUBLIC_DATASETS and bool(self.metadata.get("allow_self_evolution")):
            raise BenchmarkSchemaError("public benchmark cases cannot be exposed to self-evolution")

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DocumentBenchmarkCase":
        if data.get("schema_version") not in (None, SCHEMA_VERSION):
            raise BenchmarkSchemaError(f"unsupported schema_version: {data.get('schema_version')}")
        return cls(
            case_id=str(data.get("case_id") or data.get("id") or "").strip(),
            dataset=str(data.get("dataset") or "").strip(),
            dataset_version=str(data.get("dataset_version") or data.get("version") or "").strip(),
            split=str(data.get("split") or data.get("partition") or "").strip(),
            language=str(data.get("language") or "").strip(),
            modality=str(data.get("modality") or "").strip(),
            quality_level=str(data.get("quality_level") or data.get("quality") or "standard").strip(),
            source_group_id=str(data.get("source_group_id") or "").strip(),
            input_file=str(data.get("input_file") or "").strip(),
            input_sha256=str(data.get("input_sha256") or "").strip().lower(),
            question=str(data.get("question") or data.get("query") or "").strip(),
            answer_type=str(data.get("answer_type") or "text").strip(),
            gold_answers=tuple(str(value) for value in data.get("gold_answers", data.get("answers", []))),
            numeric_tolerance=_optional_float(data.get("numeric_tolerance")),
            no_answer=bool(data.get("no_answer", False)),
            expected_source_ids=tuple(str(value) for value in data.get("expected_source_ids", [])),
            gold_facts=tuple(str(value) for value in data.get("gold_facts", [])),
            evidence_refs=tuple(EvidenceRef.from_dict(value) for value in data.get("evidence_refs", [])),
            tags=tuple(str(value) for value in data.get("tags", [])),
            difficulty=str(data.get("difficulty") or "medium"),
            requires_ocr=bool(data.get("requires_ocr", False)),
            schema_version=SCHEMA_VERSION,
            metadata=dict(data.get("metadata") or {}),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def adapt_legacy_case(data: Dict[str, Any], *, dataset_version: str = "legacy-v1") -> DocumentBenchmarkCase:
    """Normalize historical expected_doc_ids/gold_chunk_ids into multidoc-eval-v1."""
    case_id = str(data.get("case_id") or data.get("id") or "").strip()
    expected_doc_ids = [str(value) for value in data.get("expected_doc_ids", [])]
    chunk_ids = [str(value) for value in data.get("gold_chunk_ids", [])]
    expected_source_ids = list(dict.fromkeys(
        [f"doc:{doc_id}" for doc_id in expected_doc_ids]
        + [f"chunk:{chunk_id}" for chunk_id in chunk_ids]
    ))
    answer = data.get("expected_answer", data.get("answer", ""))
    answers = data.get("gold_answers") or ([str(answer)] if str(answer).strip() else [])
    no_answer = bool(data.get("no_answer", False))
    if not answers and not no_answer:
        answers = ["[retrieval-only]"]
    return DocumentBenchmarkCase(
        case_id=case_id,
        dataset=str(data.get("dataset") or "DocFlow-RAG-Regression"),
        dataset_version=dataset_version,
        split="regression_forgetting",
        language=str(data.get("language") or "zh"),
        modality="legacy",
        quality_level="legacy",
        source_group_id=str(data.get("source_group_id") or case_id),
        input_file=str(data.get("input_file") or f"legacy://{case_id}"),
        input_sha256="",
        question=str(data.get("query") or data.get("question") or ""),
        answer_type="no_answer" if no_answer else str(data.get("answer_type") or "text"),
        gold_answers=tuple(str(value) for value in answers),
        no_answer=no_answer,
        expected_source_ids=tuple(expected_source_ids),
        gold_facts=tuple(str(value) for value in data.get("gold_facts", [])),
        tags=tuple(["legacy_adapter", *[str(value) for value in data.get("tags", [])]]),
        metadata={"legacy_case": True, "legacy_payload": data},
    )


def load_cases(path: str | Path, *, allow_legacy: bool = True) -> List[DocumentBenchmarkCase]:
    source = Path(path)
    if source.suffix.lower() == ".jsonl":
        rows = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line.strip()]
    else:
        payload = json.loads(source.read_text(encoding="utf-8"))
        rows = payload.get("cases", []) if isinstance(payload, dict) else payload
    cases: List[DocumentBenchmarkCase] = []
    for row in rows:
        if not isinstance(row, dict):
            raise BenchmarkSchemaError("each benchmark case must be an object")
        is_legacy = "expected_doc_ids" in row or "gold_chunk_ids" in row
        cases.append(adapt_legacy_case(row) if is_legacy and allow_legacy else DocumentBenchmarkCase.from_dict(row))
    validate_partition_isolation(cases)
    return cases


def validate_partition_isolation(cases: Iterable[DocumentBenchmarkCase]) -> None:
    assignments: Dict[str, str] = {}
    case_ids = set()
    for case in cases:
        if case.case_id in case_ids:
            raise BenchmarkSchemaError(f"duplicate case_id: {case.case_id}")
        case_ids.add(case.case_id)
        previous = assignments.setdefault(case.source_group_id, case.split)
        if previous != case.split:
            raise BenchmarkSchemaError(
                f"source_group_id {case.source_group_id} leaks across splits: {previous}, {case.split}"
            )


def benchmark_case_hash(cases: Iterable[DocumentBenchmarkCase]) -> str:
    canonical = [case.to_dict() for case in sorted(cases, key=lambda item: item.case_id)]
    payload = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(char in "0123456789abcdef" for char in value.lower())


def _optional_str(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text or None


def _optional_int(value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    return int(value)


def _optional_float(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    return float(value)
