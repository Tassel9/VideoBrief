from __future__ import annotations

import asyncio
import importlib.metadata
import math
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence


SUPPORTED_RAGAS_METRICS = (
    "faithfulness",
    "context_precision",
    "context_recall",
    "factual_correctness",
)


@dataclass(frozen=True)
class RagasConfig:
    base_url: str
    api_key: str
    model: str
    provider: str = "openai-compatible"
    llm_provider: str = "openai"
    metrics: Sequence[str] = SUPPORTED_RAGAS_METRICS
    timeout_seconds: float = 90.0
    max_retries: int = 2
    max_tokens: int = 4096
    thinking: str = ""

    @classmethod
    def from_env(cls) -> "RagasConfig":
        metrics = _configured_metrics(os.getenv("DOCUMENT_EVAL_RAGAS_METRICS", ""))
        config = cls(
            base_url=(
                os.getenv("DOCUMENT_EVAL_RAGAS_BASE_URL", "")
                or os.getenv("DOCUMENT_EVAL_JUDGE_BASE_URL", "")
            ).rstrip("/"),
            api_key=(
                os.getenv("DOCUMENT_EVAL_RAGAS_API_KEY", "")
                or os.getenv("DOCUMENT_EVAL_JUDGE_API_KEY", "")
            ),
            model=(
                os.getenv("DOCUMENT_EVAL_RAGAS_MODEL", "")
                or os.getenv("DOCUMENT_EVAL_JUDGE_MODEL", "")
            ),
            provider=(
                os.getenv("DOCUMENT_EVAL_RAGAS_PROVIDER", "")
                or os.getenv("DOCUMENT_EVAL_JUDGE_PROVIDER", "")
                or "openai-compatible"
            ),
            llm_provider=os.getenv("DOCUMENT_EVAL_RAGAS_LLM_PROVIDER", "openai"),
            metrics=metrics,
            timeout_seconds=max(float(os.getenv("DOCUMENT_EVAL_RAGAS_TIMEOUT_SECONDS", "90")), 5.0),
            max_retries=max(int(os.getenv("DOCUMENT_EVAL_RAGAS_MAX_RETRIES", "2")), 0),
            max_tokens=max(int(os.getenv("DOCUMENT_EVAL_RAGAS_MAX_TOKENS", "4096")), 256),
            thinking=os.getenv("DOCUMENT_EVAL_RAGAS_THINKING", "").strip().lower(),
        )
        if config.thinking not in {"", "enabled", "disabled"}:
            raise ValueError("DOCUMENT_EVAL_RAGAS_THINKING must be enabled or disabled")
        missing = [
            name
            for name, value in (
                ("DOCUMENT_EVAL_RAGAS_BASE_URL", config.base_url),
                ("DOCUMENT_EVAL_RAGAS_API_KEY", config.api_key),
                ("DOCUMENT_EVAL_RAGAS_MODEL", config.model),
            )
            if not str(value).strip()
        ]
        if missing:
            raise RuntimeError(
                "Ragas evaluation requires "
                + ", ".join(missing)
                + " (DOCUMENT_EVAL_JUDGE_* may be used as fallback)"
            )
        return config


@dataclass(frozen=True)
class RagasSample:
    user_input: str
    response: str
    retrieved_contexts: Sequence[str]
    reference: str
    no_answer: bool = False


@dataclass(frozen=True)
class RagasEvaluationResult:
    scores: Dict[str, Optional[float]]
    errors: Dict[str, str] = field(default_factory=dict)
    not_applicable: Dict[str, str] = field(default_factory=dict)
    latency_ms: float = 0.0

    @property
    def failed(self) -> bool:
        return bool(self.errors)

    def to_dict(self) -> Dict[str, Any]:
        return {
            **self.scores,
            "errors": dict(self.errors),
            "not_applicable": dict(self.not_applicable),
            "latency_ms": round(float(self.latency_ms), 2),
        }


class RagasEvaluator:
    """Optional Ragas semantic scoring layer for the document benchmark.

    Imports are deliberately lazy so parser-only PR evaluation does not require
    the heavyweight evaluation dependency set.
    """

    def __init__(
        self,
        config: RagasConfig,
        *,
        scorers: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.config = config
        self._scorers = dict(scorers) if scorers is not None else self._build_scorers(config)
        self.version = _package_version()

    @classmethod
    def from_env(cls) -> "RagasEvaluator":
        return cls(RagasConfig.from_env())

    async def evaluate(self, sample: RagasSample) -> RagasEvaluationResult:
        scores: Dict[str, Optional[float]] = {name: None for name in self.config.metrics}
        errors: Dict[str, str] = {}
        not_applicable: Dict[str, str] = {}
        started = time.perf_counter()

        async def run_metric(name: str) -> None:
            reason = _not_applicable_reason(name, sample)
            if reason:
                not_applicable[name] = reason
                return
            scorer = self._scorers[name]
            kwargs = _metric_kwargs(name, sample)
            try:
                result = await scorer.ascore(**kwargs)
                value = float(getattr(result, "value", result))
                if not math.isfinite(value) or not 0.0 <= value <= 1.0:
                    raise ValueError(f"metric returned out-of-range score: {value}")
                scores[name] = value
            except Exception as ex:
                errors[name] = f"{type(ex).__name__}: {ex}"[:1000]

        await asyncio.gather(*(run_metric(name) for name in self.config.metrics))
        return RagasEvaluationResult(
            scores=scores,
            errors=errors,
            not_applicable=not_applicable,
            latency_ms=(time.perf_counter() - started) * 1000,
        )

    @staticmethod
    def _build_scorers(config: RagasConfig) -> Dict[str, Any]:
        try:
            from openai import AsyncOpenAI
            from ragas.llms import llm_factory
            from ragas.metrics.collections import (
                ContextPrecision,
                ContextRecall,
                Faithfulness,
                FactualCorrectness,
            )
        except ImportError as ex:
            raise RuntimeError(
                "Ragas evaluation dependencies are unavailable; install requirements-evaluation.txt"
            ) from ex

        client = AsyncOpenAI(
            api_key=config.api_key,
            base_url=config.base_url,
            timeout=config.timeout_seconds,
            max_retries=config.max_retries,
        )
        model_args: Dict[str, Any] = {
            "temperature": 0,
            "max_tokens": config.max_tokens,
        }
        if config.thinking:
            model_args["extra_body"] = {"thinking": {"type": config.thinking}}
        llm = llm_factory(
            config.model,
            provider=config.llm_provider,
            client=client,
            **model_args,
        )
        factories = {
            "faithfulness": lambda: Faithfulness(llm=llm),
            "context_precision": lambda: ContextPrecision(llm=llm),
            "context_recall": lambda: ContextRecall(llm=llm),
            "factual_correctness": lambda: FactualCorrectness(llm=llm),
        }
        return {name: factories[name]() for name in config.metrics}


def build_ragas_sample(
    case: Mapping[str, Any],
    observation: Mapping[str, Any],
) -> RagasSample:
    contexts = tuple(
        value
        for item in observation.get("retrieved", ())
        for value in [str(item.get("content") or item.get("content_preview") or "").strip()]
        if value
    )
    reference_parts = _unique_nonempty(
        [*case.get("gold_answers", ()), *case.get("gold_facts", ())]
    )
    return RagasSample(
        user_input=str(case.get("question") or "").strip(),
        response=str(observation.get("answer") or "").strip(),
        retrieved_contexts=contexts,
        reference="\n".join(reference_parts),
        no_answer=bool(case.get("no_answer", False)),
    )


def _configured_metrics(raw: str) -> Sequence[str]:
    requested = tuple(
        dict.fromkeys(part.strip().lower() for part in raw.split(",") if part.strip())
    ) or SUPPORTED_RAGAS_METRICS
    unknown = sorted(set(requested) - set(SUPPORTED_RAGAS_METRICS))
    if unknown:
        raise ValueError(f"Unsupported Ragas metrics: {', '.join(unknown)}")
    return requested


def _not_applicable_reason(name: str, sample: RagasSample) -> str:
    if not sample.user_input:
        return "question is empty"
    if not sample.response:
        return "response is empty"
    if name in {"context_precision", "context_recall", "faithfulness"}:
        if sample.no_answer:
            return "refusal case is evaluated by refusal_accuracy"
        if not sample.retrieved_contexts:
            return "retrieved contexts are empty"
    if name in {"context_precision", "context_recall", "factual_correctness"} and not sample.reference:
        return "reference answer is empty"
    return ""


def _metric_kwargs(name: str, sample: RagasSample) -> Dict[str, Any]:
    if name == "faithfulness":
        return {
            "user_input": sample.user_input,
            "response": sample.response,
            "retrieved_contexts": list(sample.retrieved_contexts),
        }
    if name in {"context_precision", "context_recall"}:
        return {
            "user_input": sample.user_input,
            "reference": sample.reference,
            "retrieved_contexts": list(sample.retrieved_contexts),
        }
    if name == "factual_correctness":
        return {"response": sample.response, "reference": sample.reference}
    raise ValueError(f"Unsupported Ragas metric: {name}")


def _unique_nonempty(values: Iterable[Any]) -> Sequence[str]:
    output = []
    seen = set()
    for raw in values:
        value = str(raw or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        output.append(value)
    return tuple(output)


def _package_version() -> str:
    try:
        return importlib.metadata.version("ragas")
    except importlib.metadata.PackageNotFoundError:
        return "unavailable"
