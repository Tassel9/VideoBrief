from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional


class InputModality(Enum):
    TEXT = "text"
    AUDIO = "audio"
    IMAGE = "image"
    VIDEO = "video"
    UNKNOWN = "unknown"


class ProcessingStatus(Enum):
    READY = "ready"
    NEEDS_EXTRACTION = "needs_extraction"
    UNSUPPORTED = "unsupported"


@dataclass
class ContentBlock:
    """Normalized user input unit before downstream RAG or tool routing."""

    modality: InputModality
    status: ProcessingStatus
    text: str = ""
    filename: str = ""
    content_type: str = ""
    size_bytes: int = 0
    digest: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["modality"] = self.modality.value
        data["status"] = self.status.value
        return data


class MultimodalInputNormalizer:
    """Classifies text/audio/image/video input and produces ContentBlock records.

    Text is decoded locally. Audio/image/video are first marked as needing
    extraction; core.multimodal_extraction can then run provider adapters.
    """

    TEXT_EXTENSIONS = {".txt", ".md", ".json", ".csv", ".log"}
    AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
    IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tiff"}
    VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}

    def from_text(self, text: str, metadata: Optional[Dict[str, Any]] = None) -> ContentBlock:
        clean = self._clean(text)
        return ContentBlock(
            modality=InputModality.TEXT,
            status=ProcessingStatus.READY,
            text=clean,
            size_bytes=len(clean.encode("utf-8")),
            digest=self._digest(clean.encode("utf-8")),
            metadata=metadata or {},
        )

    def from_upload(
        self,
        *,
        filename: str,
        content_type: str = "",
        content: bytes = b"",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ContentBlock:
        modality = self.detect_modality(filename=filename, content_type=content_type)
        digest = self._digest(content)
        common = {
            "filename": filename or "",
            "content_type": content_type or "",
            "size_bytes": len(content or b""),
            "digest": digest,
            "metadata": metadata or {},
        }

        if modality == InputModality.TEXT:
            return ContentBlock(
                modality=modality,
                status=ProcessingStatus.READY,
                text=self._clean((content or b"").decode("utf-8", errors="ignore")),
                **common,
            )

        if modality in {InputModality.AUDIO, InputModality.IMAGE, InputModality.VIDEO}:
            return ContentBlock(
                modality=modality,
                status=ProcessingStatus.NEEDS_EXTRACTION,
                text="",
                metadata={
                    **(metadata or {}),
                    "required_pipeline": self.required_pipeline(modality),
                },
                filename=common["filename"],
                content_type=common["content_type"],
                size_bytes=common["size_bytes"],
                digest=common["digest"],
            )

        return ContentBlock(
            modality=InputModality.UNKNOWN,
            status=ProcessingStatus.UNSUPPORTED,
            text="",
            **common,
        )

    def normalize_message(
        self,
        *,
        text: str = "",
        uploads: Optional[List[Dict[str, Any]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> List[ContentBlock]:
        blocks: List[ContentBlock] = []
        if text.strip():
            blocks.append(self.from_text(text, metadata=metadata))
        for item in uploads or []:
            blocks.append(self.from_upload(
                filename=str(item.get("filename", "")),
                content_type=str(item.get("content_type", "")),
                content=item.get("content", b"") or b"",
                metadata=metadata,
            ))
        return blocks

    def prompt_context(self, blocks: List[ContentBlock]) -> str:
        if not blocks:
            return ""
        parts = ["[Multimodal input summary]"]
        for i, block in enumerate(blocks, start=1):
            parts.append(
                f"{i}. modality={block.modality.value} status={block.status.value} "
                f"filename={block.filename or '-'} content_type={block.content_type or '-'} "
                f"size={block.size_bytes}"
            )
            if block.text:
                parts.append(f"   text={block.text[:600]}")
            pipeline = block.metadata.get("required_pipeline")
            if pipeline:
                parts.append(f"   required_pipeline={pipeline}")
        return "\n".join(parts)

    @classmethod
    def detect_modality(cls, *, filename: str = "", content_type: str = "") -> InputModality:
        mime = (content_type or "").lower().strip()
        if mime.startswith("text/") or mime in {"application/json", "application/xml"}:
            return InputModality.TEXT
        if mime.startswith("audio/"):
            return InputModality.AUDIO
        if mime.startswith("image/"):
            return InputModality.IMAGE
        if mime.startswith("video/"):
            return InputModality.VIDEO

        suffix = Path(filename or "").suffix.lower()
        if suffix in cls.TEXT_EXTENSIONS:
            return InputModality.TEXT
        if suffix in cls.AUDIO_EXTENSIONS:
            return InputModality.AUDIO
        if suffix in cls.IMAGE_EXTENSIONS:
            return InputModality.IMAGE
        if suffix in cls.VIDEO_EXTENSIONS:
            return InputModality.VIDEO
        return InputModality.UNKNOWN

    @staticmethod
    def required_pipeline(modality: InputModality) -> str:
        return {
            InputModality.AUDIO: "asr",
            InputModality.IMAGE: "ocr_caption",
            InputModality.VIDEO: "audio_asr_frame_caption",
        }.get(modality, "")

    @staticmethod
    def _digest(content: bytes) -> str:
        return hashlib.sha256(content or b"").hexdigest()

    @staticmethod
    def _clean(value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            value = str(value)
        return value.encode("utf-8", errors="ignore").decode("utf-8")
