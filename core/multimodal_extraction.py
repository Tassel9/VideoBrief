from __future__ import annotations

import asyncio
import base64
import os
import tempfile
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple

import httpx

from core.multimodal_input import ContentBlock, InputModality, MultimodalInputNormalizer, ProcessingStatus


def _configured(value: str) -> bool:
    clean = (value or "").strip()
    return bool(clean) and not clean.lower().startswith("your_")


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name, "").strip().lower()
    if not value:
        return default
    return value in {"1", "true", "yes", "on"}


def _chat_completion_text(payload: Dict[str, Any]) -> str:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""

    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        return ""

    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if not isinstance(item, dict):
                continue
            text = item.get("text") or item.get("content")
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
        return "\n".join(parts)
    return ""


class ExtractionStatus(Enum):
    SUCCESS = "success"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class ExtractionResult:
    modality: InputModality
    pipeline: str
    provider: str
    model: str = ""
    status: ExtractionStatus = ExtractionStatus.SUCCESS
    text: str = ""
    confidence: Optional[float] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.status == ExtractionStatus.SUCCESS and bool(self.text.strip())

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["modality"] = self.modality.value
        data["status"] = self.status.value
        return data


class ASRAdapter(Protocol):
    async def transcribe(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        ...


class OCRAdapter(Protocol):
    async def extract_text(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        ...


class CaptionAdapter(Protocol):
    async def caption(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        ...


class OpenAITranscribeAdapter:
    provider = "openai"

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout_s: float = 90.0,
        http_client: Optional[Any] = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        self.model = model or os.getenv("ASR_MODEL", "gpt-4o-mini-transcribe")
        self.base_url = (base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.timeout_s = timeout_s
        self.http_client = http_client

    async def transcribe(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        if not _configured(self.api_key):
            return self._unavailable("OPENAI_API_KEY is not configured")
        if not content:
            return self._failed("audio content is empty")

        files = {
            "file": (
                filename or "audio.wav",
                content,
                content_type or "application/octet-stream",
            )
        }
        data = {"model": self.model, "response_format": "json"}
        headers = {"Authorization": f"Bearer {self.api_key}"}

        try:
            response = await self._post(
                f"{self.base_url}/audio/transcriptions",
                headers=headers,
                data=data,
                files=files,
            )
            self._raise_for_status(response)
            payload = self._json(response)
            text = str(payload.get("text", "")).strip()
            metadata = {k: v for k, v in payload.items() if k != "text"}
            return ExtractionResult(
                modality=InputModality.AUDIO,
                pipeline="asr",
                provider=self.provider,
                model=self.model,
                status=ExtractionStatus.SUCCESS if text else ExtractionStatus.FAILED,
                text=text,
                metadata=metadata,
                error="" if text else "transcription returned empty text",
            )
        except Exception as ex:  # pragma: no cover - exercised by fake clients in unit tests.
            return self._failed(str(ex))

    async def _post(self, url: str, **kwargs: Any) -> Any:
        if self.http_client is not None:
            return await self.http_client.post(url, **kwargs)
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            return await client.post(url, **kwargs)

    @staticmethod
    def _raise_for_status(response: Any) -> None:
        if hasattr(response, "raise_for_status"):
            response.raise_for_status()

    @staticmethod
    def _json(response: Any) -> Dict[str, Any]:
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    def _unavailable(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.AUDIO,
            pipeline="asr",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.UNAVAILABLE,
            error=error,
        )

    def _failed(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.AUDIO,
            pipeline="asr",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.FAILED,
            error=error,
        )


class QwenASRAdapter:
    provider = "qwen_asr"
    DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout_s: float = 90.0,
        language: Optional[str] = None,
        enable_itn: Optional[bool] = None,
        http_client: Optional[Any] = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("DASHSCOPE_API_KEY", "")
        self.model = model or os.getenv("ASR_MODEL", "qwen3-asr-flash")
        self.base_url = (base_url or os.getenv("DASHSCOPE_BASE_URL", self.DEFAULT_BASE_URL)).rstrip("/")
        self.timeout_s = timeout_s
        self.language = language if language is not None else os.getenv("ASR_LANGUAGE", "").strip()
        self.enable_itn = enable_itn if enable_itn is not None else _env_bool("ASR_ENABLE_ITN", False)
        self.http_client = http_client

    async def transcribe(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        if not _configured(self.api_key):
            return self._unavailable("DASHSCOPE_API_KEY is not configured")
        if not content:
            return self._failed("audio content is empty")

        mime = content_type or self._guess_mime(filename)
        data_url = f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"
        asr_options: Dict[str, Any] = {"enable_itn": self.enable_itn}
        if self.language:
            asr_options["language"] = self.language
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {"data": data_url},
                        }
                    ],
                }
            ],
            "stream": False,
            "asr_options": asr_options,
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

        try:
            response = await self._post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
            OpenAITranscribeAdapter._raise_for_status(response)
            response_payload = OpenAITranscribeAdapter._json(response)
            text = _chat_completion_text(response_payload)
            return ExtractionResult(
                modality=InputModality.AUDIO,
                pipeline="asr",
                provider=self.provider,
                model=self.model,
                status=ExtractionStatus.SUCCESS if text else ExtractionStatus.FAILED,
                text=text,
                metadata={"endpoint": "chat_completions", "usage": response_payload.get("usage")},
                error="" if text else "transcription returned empty text",
            )
        except Exception as ex:  # pragma: no cover - exercised by fake clients in unit tests.
            return self._failed(str(ex))

    async def _post(self, url: str, **kwargs: Any) -> Any:
        if self.http_client is not None:
            return await self.http_client.post(url, **kwargs)
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            return await client.post(url, **kwargs)

    @staticmethod
    def _guess_mime(filename: str) -> str:
        suffix = Path(filename or "").suffix.lower()
        return {
            ".flac": "audio/flac",
            ".m4a": "audio/mp4",
            ".mp3": "audio/mpeg",
            ".ogg": "audio/ogg",
            ".opus": "audio/ogg",
            ".wav": "audio/wav",
            ".webm": "audio/webm",
        }.get(suffix, "application/octet-stream")

    def _unavailable(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.AUDIO,
            pipeline="asr",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.UNAVAILABLE,
            error=error,
        )

    def _failed(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.AUDIO,
            pipeline="asr",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.FAILED,
            error=error,
        )


class FasterWhisperAdapter:
    provider = "faster_whisper"

    def __init__(
        self,
        *,
        model: Optional[str] = None,
        device: Optional[str] = None,
        compute_type: Optional[str] = None,
        model_factory: Optional[Any] = None,
    ) -> None:
        self.model_name = model or os.getenv("ASR_FALLBACK_MODEL", "medium")
        self.device = device or os.getenv("FASTER_WHISPER_DEVICE", "auto")
        self.compute_type = compute_type or os.getenv("FASTER_WHISPER_COMPUTE_TYPE", "default")
        self.model_factory = model_factory
        self._model: Optional[Any] = None

    async def transcribe(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        if not content:
            return self._failed("audio content is empty")

        suffix = Path(filename or "audio.wav").suffix or ".wav"
        tmp_path = ""
        try:
            model = self._load_model()
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(content)
                tmp_path = tmp.name
            text, metadata = await asyncio.to_thread(self._transcribe_file, model, tmp_path)
            return ExtractionResult(
                modality=InputModality.AUDIO,
                pipeline="asr",
                provider=self.provider,
                model=self.model_name,
                status=ExtractionStatus.SUCCESS if text else ExtractionStatus.FAILED,
                text=text,
                metadata=metadata,
                error="" if text else "transcription returned empty text",
            )
        except ImportError as ex:
            return ExtractionResult(
                modality=InputModality.AUDIO,
                pipeline="asr",
                provider=self.provider,
                model=self.model_name,
                status=ExtractionStatus.UNAVAILABLE,
                error=str(ex),
            )
        except Exception as ex:
            return self._failed(str(ex))
        finally:
            if tmp_path:
                Path(tmp_path).unlink(missing_ok=True)

    def _load_model(self) -> Any:
        if self._model is not None:
            return self._model
        kwargs = {"device": self.device}
        if self.compute_type and self.compute_type != "default":
            kwargs["compute_type"] = self.compute_type
        if self.model_factory is not None:
            self._model = self.model_factory(self.model_name, **kwargs)
            return self._model
        try:
            from faster_whisper import WhisperModel
        except ImportError as ex:  # pragma: no cover - depends on optional package.
            raise ImportError("faster-whisper is not installed") from ex
        self._model = WhisperModel(self.model_name, **kwargs)
        return self._model

    @staticmethod
    def _transcribe_file(model: Any, path: str) -> Tuple[str, Dict[str, Any]]:
        segments, info = model.transcribe(path)
        texts = [str(getattr(segment, "text", "")).strip() for segment in segments]
        metadata = {
            "language": getattr(info, "language", None),
            "duration": getattr(info, "duration", None),
        }
        return " ".join(part for part in texts if part), {k: v for k, v in metadata.items() if v is not None}

    def _failed(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.AUDIO,
            pipeline="asr",
            provider=self.provider,
            model=self.model_name,
            status=ExtractionStatus.FAILED,
            error=error,
        )


class CompositeASRAdapter:
    provider = "composite_asr"

    def __init__(self, primary: ASRAdapter, fallback: Optional[ASRAdapter] = None) -> None:
        self.primary = primary
        self.fallback = fallback

    async def transcribe(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        primary_result = await self.primary.transcribe(content, filename=filename, content_type=content_type)
        if primary_result.ok or self.fallback is None:
            return primary_result

        fallback_result = await self.fallback.transcribe(content, filename=filename, content_type=content_type)
        fallback_result.metadata = {
            **fallback_result.metadata,
            "primary_provider": primary_result.provider,
            "primary_status": primary_result.status.value,
            "primary_error": primary_result.error,
        }
        return fallback_result


class PaddleOCRAdapter:
    provider = "paddleocr"

    def __init__(
        self,
        *,
        model: Optional[str] = None,
        lang: Optional[str] = None,
        ocr_factory: Optional[Any] = None,
    ) -> None:
        self.model = model or os.getenv("OCR_MODEL", "ppocrv5")
        self.lang = lang or os.getenv("PADDLEOCR_LANG", "ch")
        self.ocr_factory = ocr_factory
        self._engine: Optional[Any] = None

    async def extract_text(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        if not content:
            return self._failed("image content is empty")

        suffix = Path(filename or "image.png").suffix or ".png"
        tmp_path = ""
        try:
            engine = self._load_engine()
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(content)
                tmp_path = tmp.name
            raw = await asyncio.to_thread(engine.ocr, tmp_path)
            texts = self._collect_texts(raw)
            text = "\n".join(texts)
            return ExtractionResult(
                modality=InputModality.IMAGE,
                pipeline="ocr",
                provider=self.provider,
                model=self.model,
                status=ExtractionStatus.SUCCESS if text else ExtractionStatus.FAILED,
                text=text,
                metadata={"line_count": len(texts)},
                error="" if text else "ocr returned empty text",
            )
        except ImportError as ex:
            return ExtractionResult(
                modality=InputModality.IMAGE,
                pipeline="ocr",
                provider=self.provider,
                model=self.model,
                status=ExtractionStatus.UNAVAILABLE,
                error=str(ex),
            )
        except Exception as ex:
            return self._failed(str(ex))
        finally:
            if tmp_path:
                Path(tmp_path).unlink(missing_ok=True)

    def _load_engine(self) -> Any:
        if self._engine is not None:
            return self._engine
        if self.ocr_factory is not None:
            self._engine = self.ocr_factory(lang=self.lang)
            return self._engine
        try:
            from paddleocr import PaddleOCR
        except ImportError as ex:  # pragma: no cover - depends on optional package.
            raise ImportError("paddleocr is not installed") from ex
        self._engine = PaddleOCR(lang=self.lang)
        return self._engine

    @classmethod
    def _collect_texts(cls, value: Any) -> List[str]:
        texts: List[str] = []
        cls._append_texts(value, texts)
        return [text for text in texts if text.strip()]

    @classmethod
    def _append_texts(cls, value: Any, texts: List[str]) -> None:
        if value is None:
            return
        if isinstance(value, dict):
            for key in ("rec_texts", "texts"):
                items = value.get(key)
                if isinstance(items, Iterable) and not isinstance(items, (str, bytes, dict)):
                    texts.extend(str(item).strip() for item in items if str(item).strip())
            for key in ("text", "transcription"):
                item = value.get(key)
                if isinstance(item, str) and item.strip():
                    texts.append(item.strip())
            for item in value.values():
                if isinstance(item, (list, tuple, dict)):
                    cls._append_texts(item, texts)
            return
        if isinstance(value, (list, tuple)):
            if len(value) >= 2 and isinstance(value[1], (list, tuple)) and value[1]:
                candidate = value[1][0]
                if isinstance(candidate, str) and candidate.strip():
                    texts.append(candidate.strip())
                    return
            for item in value:
                cls._append_texts(item, texts)

    def _failed(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="ocr",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.FAILED,
            error=error,
        )


class RapidOCRAdapter:
    """Local ONNX OCR used by isolated evaluation runs without cloud credentials."""

    provider = "rapidocr"

    def __init__(
        self,
        *,
        model: Optional[str] = None,
        ocr_factory: Optional[Any] = None,
    ) -> None:
        self.model = model or os.getenv("OCR_MODEL", "rapidocr-v3")
        self.ocr_factory = ocr_factory
        self._engine: Optional[Any] = None

    async def extract_text(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        if not content:
            return self._failed("image content is empty")
        try:
            result = await asyncio.to_thread(self._extract_sync, content)
            texts = tuple(str(item).strip() for item in (getattr(result, "txts", None) or ()) if str(item).strip())
            scores = tuple(float(item) for item in (getattr(result, "scores", None) or ()))
            confidence = sum(scores) / len(scores) if scores else None
            text = "\n".join(texts)
            return ExtractionResult(
                modality=InputModality.IMAGE,
                pipeline="ocr",
                provider=self.provider,
                model=self.model,
                status=ExtractionStatus.SUCCESS if text else ExtractionStatus.FAILED,
                text=text,
                confidence=confidence,
                metadata={
                    "line_count": len(texts),
                    "inference_seconds": getattr(result, "elapse", None),
                },
                error="" if text else "ocr returned empty text",
            )
        except ImportError as ex:
            return ExtractionResult(
                modality=InputModality.IMAGE,
                pipeline="ocr",
                provider=self.provider,
                model=self.model,
                status=ExtractionStatus.UNAVAILABLE,
                error=str(ex),
            )
        except Exception as ex:
            return self._failed(str(ex))

    def _load_engine(self) -> Any:
        if self._engine is not None:
            return self._engine
        if self.ocr_factory is not None:
            self._engine = self.ocr_factory()
            return self._engine
        try:
            from rapidocr import RapidOCR
        except ImportError as ex:  # pragma: no cover - optional evaluation dependency.
            raise ImportError(f"rapidocr is unavailable: {ex}") from ex
        self._engine = RapidOCR()
        return self._engine

    def _extract_sync(self, content: bytes) -> Any:
        """Load and run the local OCR engine off the async event loop."""
        return self._load_engine()(content)

    def _failed(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="ocr",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.FAILED,
            error=error,
        )


class QwenOCRAdapter:
    provider = "qwen_ocr"
    DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    DEFAULT_PROMPT = (
        "Extract all readable text from the image. Preserve original language, table structure, "
        "formulas, line breaks, dates, and numbers. Return only the extracted text."
    )

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout_s: float = 90.0,
        prompt: Optional[str] = None,
        http_client: Optional[Any] = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("DASHSCOPE_API_KEY", "")
        self.model = model or os.getenv("OCR_MODEL", "qwen-vl-ocr")
        self.base_url = (base_url or os.getenv("DASHSCOPE_BASE_URL", self.DEFAULT_BASE_URL)).rstrip("/")
        self.timeout_s = timeout_s
        self.prompt = prompt or os.getenv("OCR_PROMPT", self.DEFAULT_PROMPT)
        self.http_client = http_client

    async def extract_text(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        if not _configured(self.api_key):
            return self._unavailable("DASHSCOPE_API_KEY is not configured")
        if not content:
            return self._failed("image content is empty")

        try:
            response_payload = await self._complete_image(content, filename=filename, content_type=content_type)
            text = _chat_completion_text(response_payload)
            return ExtractionResult(
                modality=InputModality.IMAGE,
                pipeline="ocr",
                provider=self.provider,
                model=self.model,
                status=ExtractionStatus.SUCCESS if text else ExtractionStatus.FAILED,
                text=text,
                metadata={"endpoint": "chat_completions", "usage": response_payload.get("usage")},
                error="" if text else "ocr returned empty text",
            )
        except Exception as ex:  # pragma: no cover - exercised by fake clients in unit tests.
            return self._failed(str(ex))

    async def _complete_image(self, content: bytes, *, filename: str = "", content_type: str = "") -> Dict[str, Any]:
        payload = self._image_payload(content, filename=filename, content_type=content_type)
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        response = await self._post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
        OpenAITranscribeAdapter._raise_for_status(response)
        return OpenAITranscribeAdapter._json(response)

    def _image_payload(self, content: bytes, *, filename: str = "", content_type: str = "") -> Dict[str, Any]:
        mime = content_type or OpenAIVisionCaptionAdapter._guess_mime(filename)
        data_url = f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"
        return {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": self.prompt},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
            "stream": False,
        }

    async def _post(self, url: str, **kwargs: Any) -> Any:
        if self.http_client is not None:
            return await self.http_client.post(url, **kwargs)
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            return await client.post(url, **kwargs)

    def _unavailable(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="ocr",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.UNAVAILABLE,
            error=error,
        )

    def _failed(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="ocr",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.FAILED,
            error=error,
        )


class OpenAIVisionCaptionAdapter:
    provider = "openai_vision"

    DEFAULT_PROMPT = (
        "Describe the image for document retrieval. Include visible text, chart/table meaning, "
        "entities, dates, warnings, and any document-relevant context. Be concise and factual."
    )

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout_s: float = 90.0,
        prompt: Optional[str] = None,
        http_client: Optional[Any] = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        self.model = model if model is not None else os.getenv("CAPTION_MODEL", "")
        self.base_url = (base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.timeout_s = timeout_s
        self.prompt = prompt or os.getenv("CAPTION_PROMPT", self.DEFAULT_PROMPT)
        self.http_client = http_client

    async def caption(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        if not _configured(self.api_key):
            return self._unavailable("OPENAI_API_KEY is not configured")
        if not _configured(self.model):
            return self._unavailable("CAPTION_MODEL is not configured")
        if not content:
            return self._failed("image content is empty")

        mime = content_type or self._guess_mime(filename)
        data_url = f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"
        payload = {
            "model": self.model,
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": self.prompt},
                        {"type": "input_image", "image_url": data_url},
                    ],
                }
            ],
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

        try:
            response = await self._post(f"{self.base_url}/responses", headers=headers, json=payload)
            OpenAITranscribeAdapter._raise_for_status(response)
            response_payload = OpenAITranscribeAdapter._json(response)
            text = self._extract_output_text(response_payload)
            return ExtractionResult(
                modality=InputModality.IMAGE,
                pipeline="caption",
                provider=self.provider,
                model=self.model,
                status=ExtractionStatus.SUCCESS if text else ExtractionStatus.FAILED,
                text=text,
                metadata={"endpoint": "responses"},
                error="" if text else "caption returned empty text",
            )
        except Exception as ex:  # pragma: no cover - exercised by fake clients in unit tests.
            return self._failed(str(ex))

    async def _post(self, url: str, **kwargs: Any) -> Any:
        if self.http_client is not None:
            return await self.http_client.post(url, **kwargs)
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            return await client.post(url, **kwargs)

    @staticmethod
    def _guess_mime(filename: str) -> str:
        suffix = Path(filename or "").suffix.lower()
        return {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".bmp": "image/bmp",
            ".tiff": "image/tiff",
        }.get(suffix, "image/png")

    @staticmethod
    def _extract_output_text(payload: Dict[str, Any]) -> str:
        direct = payload.get("output_text")
        if isinstance(direct, str) and direct.strip():
            return direct.strip()

        parts: List[str] = []
        for item in payload.get("output", []) or []:
            for content in item.get("content", []) if isinstance(item, dict) else []:
                if not isinstance(content, dict):
                    continue
                text = content.get("text") or content.get("output_text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
        return "\n".join(parts)

    def _unavailable(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="caption",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.UNAVAILABLE,
            error=error,
        )

    def _failed(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="caption",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.FAILED,
            error=error,
        )


class QwenVisionCaptionAdapter:
    provider = "qwen_vl"
    DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    DEFAULT_PROMPT = (
        "Describe the image for document retrieval. Include visible text, chart/table meaning, "
        "entities, dates, warnings, and any document-relevant context. Be concise and factual."
    )

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout_s: float = 90.0,
        prompt: Optional[str] = None,
        http_client: Optional[Any] = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("DASHSCOPE_API_KEY", "")
        self.model = model if model is not None else os.getenv("CAPTION_MODEL", "qwen3-vl-plus")
        self.base_url = (base_url or os.getenv("DASHSCOPE_BASE_URL", self.DEFAULT_BASE_URL)).rstrip("/")
        self.timeout_s = timeout_s
        self.prompt = prompt or os.getenv("CAPTION_PROMPT", self.DEFAULT_PROMPT)
        self.http_client = http_client

    async def caption(
        self,
        content: bytes,
        *,
        filename: str = "",
        content_type: str = "",
    ) -> ExtractionResult:
        if not _configured(self.api_key):
            return self._unavailable("DASHSCOPE_API_KEY is not configured")
        if not _configured(self.model):
            return self._unavailable("CAPTION_MODEL is not configured")
        if not content:
            return self._failed("image content is empty")

        try:
            response_payload = await self._complete_image(content, filename=filename, content_type=content_type)
            text = _chat_completion_text(response_payload)
            return ExtractionResult(
                modality=InputModality.IMAGE,
                pipeline="caption",
                provider=self.provider,
                model=self.model,
                status=ExtractionStatus.SUCCESS if text else ExtractionStatus.FAILED,
                text=text,
                metadata={"endpoint": "chat_completions", "usage": response_payload.get("usage")},
                error="" if text else "caption returned empty text",
            )
        except Exception as ex:  # pragma: no cover - exercised by fake clients in unit tests.
            return self._failed(str(ex))

    async def _complete_image(self, content: bytes, *, filename: str = "", content_type: str = "") -> Dict[str, Any]:
        payload = self._image_payload(content, filename=filename, content_type=content_type)
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        response = await self._post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
        OpenAITranscribeAdapter._raise_for_status(response)
        return OpenAITranscribeAdapter._json(response)

    def _image_payload(self, content: bytes, *, filename: str = "", content_type: str = "") -> Dict[str, Any]:
        mime = content_type or OpenAIVisionCaptionAdapter._guess_mime(filename)
        data_url = f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"
        return {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": self.prompt},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
            "stream": False,
        }

    async def _post(self, url: str, **kwargs: Any) -> Any:
        if self.http_client is not None:
            return await self.http_client.post(url, **kwargs)
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            return await client.post(url, **kwargs)

    def _unavailable(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="caption",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.UNAVAILABLE,
            error=error,
        )

    def _failed(self, error: str) -> ExtractionResult:
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="caption",
            provider=self.provider,
            model=self.model,
            status=ExtractionStatus.FAILED,
            error=error,
        )


class MultimodalExtractionService:
    def __init__(
        self,
        *,
        asr_adapter: ASRAdapter,
        ocr_adapter: OCRAdapter,
        caption_adapter: CaptionAdapter,
        normalizer: Optional[MultimodalInputNormalizer] = None,
        video_processor: Optional[Any] = None,
    ) -> None:
        self.asr_adapter = asr_adapter
        self.ocr_adapter = ocr_adapter
        self.caption_adapter = caption_adapter
        self.normalizer = normalizer or MultimodalInputNormalizer()
        self.video_processor = video_processor

    @classmethod
    def from_env(cls) -> "MultimodalExtractionService":
        asr_provider = os.getenv("ASR_PROVIDER", "qwen_asr").lower()
        fallback_provider = os.getenv("ASR_FALLBACK_PROVIDER", "").lower()
        ocr_provider = os.getenv("OCR_PROVIDER", "qwen_ocr").lower()
        caption_provider = os.getenv("CAPTION_PROVIDER", "qwen_vl").lower()

        if asr_provider == "faster_whisper":
            primary_asr: ASRAdapter = FasterWhisperAdapter()
            fallback_asr: Optional[ASRAdapter] = None
        elif asr_provider in {"qwen_asr", "dashscope", "dashscope_asr"}:
            primary_asr = QwenASRAdapter()
            fallback_asr = FasterWhisperAdapter() if fallback_provider == "faster_whisper" else None
        else:
            primary_asr = OpenAITranscribeAdapter()
            fallback_asr = FasterWhisperAdapter() if fallback_provider == "faster_whisper" else None

        if ocr_provider in {"paddleocr", "paddle"}:
            ocr_adapter: OCRAdapter = PaddleOCRAdapter()
        elif ocr_provider in {"rapidocr", "rapid_ocr", "onnx"}:
            ocr_adapter = RapidOCRAdapter()
        else:
            ocr_adapter = QwenOCRAdapter()

        if caption_provider in {"openai_vision", "openai"}:
            caption_adapter: CaptionAdapter = OpenAIVisionCaptionAdapter()
        else:
            caption_adapter = QwenVisionCaptionAdapter()

        service = cls(
            asr_adapter=CompositeASRAdapter(primary_asr, fallback_asr),
            ocr_adapter=ocr_adapter,
            caption_adapter=caption_adapter,
        )
        if _env_bool("VIDEO_PROCESSING_ENABLED", False):
            from core.video_processing import VideoContextProcessor

            service.video_processor = VideoContextProcessor.from_extraction_service(service)
        return service

    async def extract_upload(
        self,
        *,
        filename: str,
        content_type: str = "",
        content: bytes = b"",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Tuple[ContentBlock, ExtractionResult]:
        block = self.normalizer.from_upload(
            filename=filename,
            content_type=content_type,
            content=content,
            metadata=metadata,
        )
        result = await self.extract_block(block, content)
        return self._block_with_extraction(block, result), result

    async def extract_block(self, block: ContentBlock, content: bytes) -> ExtractionResult:
        if block.modality == InputModality.TEXT:
            return ExtractionResult(
                modality=InputModality.TEXT,
                pipeline="text",
                provider="local",
                status=ExtractionStatus.SKIPPED,
                text=block.text,
                metadata={"reason": "already_text"},
            )
        if block.modality == InputModality.AUDIO:
            return await self.asr_adapter.transcribe(
                content,
                filename=block.filename,
                content_type=block.content_type,
            )
        if block.modality == InputModality.IMAGE:
            return await self._extract_image(block, content)
        if block.modality == InputModality.VIDEO:
            if self.video_processor is not None:
                result = await self.video_processor.process_bytes(
                    media_id=str(block.metadata.get("media_id") or block.digest or "video"),
                    filename=block.filename or "video.mp4",
                    content=content,
                    user_goal=str(block.metadata.get("user_goal") or ""),
                )
                return result.to_extraction_result()
            return ExtractionResult(
                modality=InputModality.VIDEO,
                pipeline="audio_asr_frame_caption",
                provider="not_configured",
                status=ExtractionStatus.UNAVAILABLE,
                error="video extraction requires the MM-3 worker",
            )
        return ExtractionResult(
            modality=InputModality.UNKNOWN,
            pipeline="unsupported",
            provider="local",
            status=ExtractionStatus.UNAVAILABLE,
            error="unsupported input modality",
        )

    async def _extract_image(self, block: ContentBlock, content: bytes) -> ExtractionResult:
        ocr_result, caption_result = await asyncio.gather(
            self.ocr_adapter.extract_text(content, filename=block.filename, content_type=block.content_type),
            self.caption_adapter.caption(content, filename=block.filename, content_type=block.content_type),
        )
        parts = []
        if ocr_result.ok:
            parts.append(f"[OCR]\n{ocr_result.text}")
        if caption_result.ok:
            parts.append(f"[Caption]\n{caption_result.text}")
        text = "\n\n".join(parts).strip()
        child_results = [ocr_result.to_dict(), caption_result.to_dict()]
        if text:
            status = ExtractionStatus.SUCCESS
            error = ""
        elif all(result.status == ExtractionStatus.UNAVAILABLE for result in (ocr_result, caption_result)):
            status = ExtractionStatus.UNAVAILABLE
            error = "all image extraction adapters are unavailable"
        else:
            status = ExtractionStatus.FAILED
            error = "image extraction returned empty text"
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="ocr_caption",
            provider="composite_image",
            status=status,
            text=text,
            metadata={"children": child_results},
            error=error,
        )

    @staticmethod
    def _block_with_extraction(block: ContentBlock, result: ExtractionResult) -> ContentBlock:
        metadata = {
            **block.metadata,
            "extraction": result.to_dict(),
        }
        if result.ok or (block.modality == InputModality.TEXT and result.text):
            return ContentBlock(
                modality=block.modality,
                status=ProcessingStatus.READY,
                text=result.text,
                filename=block.filename,
                content_type=block.content_type,
                size_bytes=block.size_bytes,
                digest=block.digest,
                metadata=metadata,
            )
        return ContentBlock(
            modality=block.modality,
            status=block.status,
            text=block.text,
            filename=block.filename,
            content_type=block.content_type,
            size_bytes=block.size_bytes,
            digest=block.digest,
            metadata=metadata,
        )
