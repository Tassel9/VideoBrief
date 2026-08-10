"""Local BGE cross-encoder reranking with safe rollout and fallback.

The model is loaded lazily so importing the retrieval stack does not require
PyTorch or Transformers.  This keeps lightweight development/test paths
usable while allowing production to opt into a purpose-built reranker.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple


logger = logging.getLogger(__name__)

RERANKER_MODES = {"disabled", "shadow", "enforce"}
DEFAULT_RERANKER_MODEL = "BAAI/bge-reranker-v2-m3"
ScoreFunction = Callable[[str, Sequence[str]], Sequence[float]]


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _stable_sigmoid(value: float) -> float:
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-value))
    exp_value = math.exp(value)
    return exp_value / (1.0 + exp_value)


@dataclass(frozen=True)
class CrossEncoderRerankerConfig:
    """Immutable BGE reranker configuration used in traces and cache keys."""

    mode: str = "disabled"
    model_name: str = DEFAULT_RERANKER_MODEL
    device: str = "auto"
    max_length: int = 512
    batch_size: int = 8
    max_candidates: int = 20
    timeout_seconds: float = 3.0
    warmup: bool = True
    warmup_timeout_seconds: float = 120.0
    normalize_scores: bool = True
    use_fp16: bool = True
    local_files_only: bool = False

    def __post_init__(self) -> None:
        if self.mode not in RERANKER_MODES:
            raise ValueError("RERANKER_MODE must be disabled, shadow, or enforce")
        if not self.model_name.strip():
            raise ValueError("RERANKER_MODEL must not be empty")
        if self.device not in {"auto", "cpu", "cuda"} and not self.device.startswith("cuda:"):
            raise ValueError("RERANKER_DEVICE must be auto, cpu, cuda, or cuda:<index>")
        if min(self.max_length, self.batch_size, self.max_candidates) < 1:
            raise ValueError("Reranker length, batch size, and candidate limit must be positive")
        if self.timeout_seconds <= 0 or self.warmup_timeout_seconds <= 0:
            raise ValueError("Reranker timeout values must be positive")

    @classmethod
    def from_env(cls) -> "CrossEncoderRerankerConfig":
        raw_mode = os.getenv("RERANKER_MODE")
        if raw_mode is None:
            # Compatibility with the R-RAG12 design's original boolean switch.
            mode = "enforce" if _env_bool("RERANKER_ENABLED", False) else "disabled"
        else:
            mode = raw_mode.strip().lower()
        return cls(
            mode=mode,
            model_name=os.getenv("RERANKER_MODEL", DEFAULT_RERANKER_MODEL).strip(),
            device=os.getenv("RERANKER_DEVICE", "auto").strip().lower(),
            max_length=int(os.getenv("RERANKER_MAX_LENGTH", "512")),
            batch_size=int(os.getenv("RERANKER_BATCH_SIZE", "8")),
            max_candidates=int(os.getenv("RERANKER_MAX_CANDIDATES", "20")),
            timeout_seconds=float(os.getenv("RERANKER_TIMEOUT_SECONDS", "3.0")),
            warmup=_env_bool("RERANKER_WARMUP", True),
            warmup_timeout_seconds=float(
                os.getenv("RERANKER_WARMUP_TIMEOUT_SECONDS", "120.0")
            ),
            normalize_scores=_env_bool("RERANKER_NORMALIZE_SCORES", True),
            use_fp16=_env_bool("RERANKER_USE_FP16", True),
            local_files_only=_env_bool("RERANKER_LOCAL_FILES_ONLY", False),
        )

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "model_name": self.model_name,
            "device": self.device,
            "max_length": self.max_length,
            "batch_size": self.batch_size,
            "max_candidates": self.max_candidates,
            "timeout_seconds": self.timeout_seconds,
            "warmup": self.warmup,
            "warmup_timeout_seconds": self.warmup_timeout_seconds,
            "normalize_scores": self.normalize_scores,
            "use_fp16": self.use_fp16,
            "local_files_only": self.local_files_only,
        }

    def config_hash(self) -> str:
        canonical = json.dumps(self.to_public_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class CrossEncoderReranker:
    """Rerank query/passage pairs with a local BGE sequence classifier.

    ``score_function`` is injectable for deterministic tests and alternate
    serving backends.  The default implementation uses the official
    ``AutoModelForSequenceClassification`` interface supported by BGE.
    """

    def __init__(
        self,
        config: Optional[CrossEncoderRerankerConfig] = None,
        *,
        score_function: Optional[ScoreFunction] = None,
    ) -> None:
        self.config = config or CrossEncoderRerankerConfig.from_env()
        self._score_function = score_function
        self._tokenizer: Any = None
        self._model: Any = None
        self._torch: Any = None
        self._resolved_device = ""
        self._load_error: Optional[BaseException] = None
        self._load_lock = threading.Lock()
        self._inference_lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.config.mode != "disabled"

    @staticmethod
    def _passage(item: Dict[str, Any]) -> str:
        return str(
            item.get("content")
            or item.get("content_preview")
            or item.get("text")
            or ""
        ).strip()

    @staticmethod
    def _candidate_id(item: Dict[str, Any], index: int) -> str:
        return str(item.get("chunk_id") or item.get("doc_id") or f"candidate:{index}")

    def _load_model(self) -> None:
        if self._model is not None:
            return
        if self._load_error is not None:
            raise RuntimeError("BGE reranker model is unavailable") from self._load_error

        with self._load_lock:
            if self._model is not None:
                return
            if self._load_error is not None:
                raise RuntimeError("BGE reranker model is unavailable") from self._load_error
            try:
                import torch
                from transformers import AutoModelForSequenceClassification, AutoTokenizer

                requested_device = self.config.device
                if requested_device == "auto":
                    resolved_device = "cuda" if torch.cuda.is_available() else "cpu"
                else:
                    resolved_device = requested_device
                if resolved_device.startswith("cuda") and not torch.cuda.is_available():
                    raise RuntimeError("CUDA reranker requested but torch.cuda is unavailable")

                tokenizer = AutoTokenizer.from_pretrained(
                    self.config.model_name,
                    local_files_only=self.config.local_files_only,
                )
                model = AutoModelForSequenceClassification.from_pretrained(
                    self.config.model_name,
                    local_files_only=self.config.local_files_only,
                )
                model.eval()
                model.to(resolved_device)
                if resolved_device.startswith("cuda") and self.config.use_fp16:
                    model.half()

                self._torch = torch
                self._tokenizer = tokenizer
                self._model = model
                self._resolved_device = resolved_device
                logger.info(
                    "BGE reranker loaded model=%s device=%s fp16=%s",
                    self.config.model_name,
                    resolved_device,
                    bool(resolved_device.startswith("cuda") and self.config.use_fp16),
                )
            except BaseException as exc:
                self._load_error = exc
                logger.warning(
                    "BGE reranker load failed model=%s error=%s",
                    self.config.model_name,
                    type(exc).__name__,
                )
                raise

    def _model_scores(self, query: str, passages: Sequence[str]) -> List[float]:
        self._load_model()
        scores: List[float] = []
        torch = self._torch
        with self._inference_lock, torch.inference_mode():
            for start in range(0, len(passages), self.config.batch_size):
                batch = list(passages[start:start + self.config.batch_size])
                encoded = self._tokenizer(
                    [query] * len(batch),
                    batch,
                    padding=True,
                    truncation=True,
                    max_length=self.config.max_length,
                    return_tensors="pt",
                )
                encoded = {key: value.to(self._resolved_device) for key, value in encoded.items()}
                logits = self._model(**encoded, return_dict=True).logits.reshape(-1)
                scores.extend(float(value) for value in logits.float().cpu().tolist())
        return scores

    def score(self, query: str, passages: Sequence[str]) -> List[float]:
        if not query.strip():
            raise ValueError("Reranker query must not be empty")
        if not passages:
            return []
        raw_scores = list(
            self._score_function(query, passages)
            if self._score_function is not None
            else self._model_scores(query, passages)
        )
        if len(raw_scores) != len(passages):
            raise ValueError("Reranker returned a different number of scores than passages")
        values = [float(score) for score in raw_scores]
        if any(not math.isfinite(score) for score in values):
            raise ValueError("Reranker returned a non-finite score")
        if self.config.normalize_scores:
            return [_stable_sigmoid(score) for score in values]
        return values

    async def warmup_async(self) -> Dict[str, Any]:
        """Load the configured model before traffic reaches the retrieval path."""
        if not self.enabled:
            return {"status": "disabled"}
        if not self.config.warmup:
            return {"status": "skipped", "reason": "warmup_disabled"}

        started = time.monotonic()
        try:
            await asyncio.wait_for(
                asyncio.to_thread(
                    self.score,
                    "这段文档是否与查询相关？",
                    ["相关文档包含可以回答查询的信息。"],
                ),
                timeout=self.config.warmup_timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "BGE reranker warmup timed out model=%s timeout=%.1fs",
                self.config.model_name,
                self.config.warmup_timeout_seconds,
            )
            return {
                "status": "fallback",
                "reason": "timeout",
                "duration_ms": round((time.monotonic() - started) * 1000, 3),
            }
        except Exception as exc:
            logger.warning(
                "BGE reranker warmup failed model=%s error=%s",
                self.config.model_name,
                type(exc).__name__,
            )
            return {
                "status": "fallback",
                "reason": "load_error",
                "failure_type": type(exc).__name__,
                "duration_ms": round((time.monotonic() - started) * 1000, 3),
            }
        return {
            "status": "ready",
            "model_name": self.config.model_name,
            "device": self._resolved_device or ("injected" if self._score_function else "unknown"),
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
        }

    async def rerank_async(
        self,
        query: str,
        items: Sequence[Dict[str, Any]],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        control = [dict(item) for item in items]
        control_ids = [self._candidate_id(item, index) for index, item in enumerate(control)]
        base_trace: Dict[str, Any] = {
            "status": "disabled" if not self.enabled else "bypassed",
            "model_name": self.config.model_name,
            "mode": self.config.mode,
            "candidate_count": len(control),
            "scored_count": 0,
            "control_chunk_ids": control_ids,
            "treatment_chunk_ids": list(control_ids),
            "changed": False,
        }
        if not self.enabled:
            return control, base_trace
        if not query.strip():
            base_trace["reason"] = "empty_query"
            return control, base_trace
        if len(control) < 2:
            base_trace["reason"] = "fewer_than_two_candidates"
            return control, base_trace

        head_size = min(len(control), self.config.max_candidates)
        head = [dict(item) for item in control[:head_size]]
        passages = [self._passage(item) for item in head]
        started = time.monotonic()
        try:
            scores = await asyncio.wait_for(
                asyncio.to_thread(self.score, query, passages),
                timeout=self.config.timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "BGE reranker timed out model=%s candidates=%d timeout=%.3fs",
                self.config.model_name,
                head_size,
                self.config.timeout_seconds,
            )
            return control, {
                **base_trace,
                "status": "fallback",
                "reason": "timeout",
                "duration_ms": round((time.monotonic() - started) * 1000, 3),
            }
        except Exception as exc:
            logger.warning(
                "BGE reranker failed model=%s candidates=%d error=%s",
                self.config.model_name,
                head_size,
                type(exc).__name__,
            )
            return control, {
                **base_trace,
                "status": "fallback",
                "reason": "inference_error",
                "failure_type": type(exc).__name__,
                "duration_ms": round((time.monotonic() - started) * 1000, 3),
            }

        ranked_head: List[Tuple[int, Dict[str, Any]]] = []
        for index, (item, score) in enumerate(zip(head, scores)):
            item["rerank_score"] = round(float(score), 8)
            item["reranker_model"] = self.config.model_name
            ranked_head.append((index, item))
        ranked_head.sort(key=lambda pair: (float(pair[1]["rerank_score"]), -pair[0]), reverse=True)

        treatment = [item for _, item in ranked_head] + [dict(item) for item in control[head_size:]]
        for rank, item in enumerate(treatment[:head_size], start=1):
            item["rerank_rank"] = rank
        treatment_ids = [self._candidate_id(item, index) for index, item in enumerate(treatment)]
        score_rows = [
            {
                "rank": rank,
                "chunk_id": self._candidate_id(item, rank - 1),
                "rerank_score": item.get("rerank_score"),
            }
            for rank, item in enumerate(treatment[:head_size], start=1)
        ]
        trace = {
            **base_trace,
            "status": "shadow" if self.config.mode == "shadow" else "enforced",
            "scored_count": head_size,
            "treatment_chunk_ids": treatment_ids,
            "changed": control_ids != treatment_ids,
            "scores": score_rows,
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
            "device": self._resolved_device or ("injected" if self._score_function else "unknown"),
        }
        return (treatment if self.config.mode == "enforce" else control), trace
