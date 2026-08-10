from __future__ import annotations

import json
import asyncio
import hashlib
import os
import random
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Protocol

from agents.cost_tracker import CostTracker


JUDGE_PROMPT_VERSION = "multidoc-judge-v4"
JUDGE_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "boolean"},
        "score": {"type": "number", "minimum": 0, "maximum": 1},
        "faithfulness": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string", "maxLength": 500},
    },
    "required": ["verdict", "score", "faithfulness", "reason"],
    "additionalProperties": False,
}


class SemanticJudgeError(RuntimeError):
    def __init__(self, message: str, *, evidence: Dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.evidence = evidence or {}


class SemanticJudge(Protocol):
    async def judge(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        ...


@dataclass(frozen=True)
class MajorityJudgeResult:
    verdict: bool
    score: float
    agreement: int
    runs: List[Dict[str, Any]]
    faithfulness: float
    prompt_version: str = JUDGE_PROMPT_VERSION


async def judge_three_times(judge: SemanticJudge, payload: Dict[str, Any]) -> MajorityJudgeResult:
    """Run a temperature-0 semantic judge three times and keep the majority verdict."""
    vote_payload = {**payload, "temperature": 0, "prompt_version": JUDGE_PROMPT_VERSION}
    runs = list(await asyncio.gather(*(judge.judge(vote_payload) for _ in range(3))))
    verdicts = [bool(run.get("verdict")) for run in runs]
    verdict, agreement = Counter(verdicts).most_common(1)[0]
    scores = [float(run.get("score", 1.0 if run.get("verdict") else 0.0)) for run in runs if run.get("score") is not None]
    faithfulness = [float(run.get("faithfulness", run.get("score", 0.0))) for run in runs]
    return MajorityJudgeResult(
        verdict=verdict,
        score=sum(scores) / len(scores) if scores else float(verdict),
        agreement=agreement,
        runs=runs,
        faithfulness=sum(faithfulness) / len(faithfulness),
    )


class OpenAICompatibleSemanticJudge:
    """Fixed-prompt, temperature-0 semantic judge for Nightly/Release evaluation."""

    def __init__(self) -> None:
        self.base_url = (
            os.getenv("DOCUMENT_EVAL_JUDGE_BASE_URL", "")
            or os.getenv("DEEPSEEK_BASE_URL", "")
        ).rstrip("/")
        self.api_key = os.getenv("DOCUMENT_EVAL_JUDGE_API_KEY", "") or os.getenv("DEEPSEEK_API_KEY", "")
        self.model = os.getenv("DOCUMENT_EVAL_JUDGE_MODEL", "") or os.getenv("DEEPSEEK_MODEL", "")
        self.provider = os.getenv("DOCUMENT_EVAL_JUDGE_PROVIDER", "openai-compatible")
        if not self.base_url or not self.api_key or not self.model:
            raise RuntimeError(
                "DOCUMENT_EVAL_JUDGE_BASE_URL/API_KEY/MODEL are required "
                "(DEEPSEEK_BASE_URL/API_KEY/MODEL may be used as explicit evaluation fallback)"
            )

    async def judge(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        import httpx

        prompt = (
            "You are a deterministic document-QA evaluator. Compare the answer with the gold answers and "
            "evidence. Return JSON only with verdict (boolean), score (0..1), faithfulness (0..1), reason. "
            "Faithfulness is 1 only when every material answer claim is supported by supplied evidence. "
            "Keep reason under 25 words and do not include analysis or markdown.\n"
            + json.dumps({key: value for key, value in payload.items() if key not in {"temperature", "prompt_version"}}, ensure_ascii=False)
        )
        request = self._request_payload(prompt, model=self.model)
        timeout = max(float(os.getenv("DOCUMENT_EVAL_JUDGE_TIMEOUT_SECONDS", "60")), 5.0)
        attempts: List[Dict[str, Any]] = []
        endpoints = [("primary", self.base_url, self.api_key, self.model, request)]
        repair_request = dict(request)
        retry_base_url = os.getenv("DOCUMENT_EVAL_JUDGE_RETRY_BASE_URL", "").rstrip("/")
        retry_api_key = os.getenv("DOCUMENT_EVAL_JUDGE_RETRY_API_KEY", "")
        retry_model = os.getenv("DOCUMENT_EVAL_JUDGE_RETRY_MODEL", "")
        retry_provider = os.getenv("DOCUMENT_EVAL_JUDGE_RETRY_PROVIDER", "")
        independent_retry = bool(
            retry_base_url and retry_api_key and retry_model and retry_provider
            and retry_model.lower() != self.model.lower()
            and retry_provider.lower() != self.provider.lower()
        )

        async def call(label: str, base_url: str, api_key: str, model: str, body: Dict[str, Any]) -> Dict[str, Any]:
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    response = await client.post(
                        f"{base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}"},
                        json={**body, "model": model},
                    )
                    response.raise_for_status()
                    response_body = response.json()
                choice = response_body["choices"][0]
                content = choice.get("message", {}).get("content")
                evidence = {
                    "attempt": label,
                    "http_status": response.status_code,
                    "finish_reason": choice.get("finish_reason"),
                    "response_hash": hashlib.sha256(str(content).encode("utf-8")).hexdigest(),
                    "model": model,
                }
                attempts.append(evidence)
                result = self._strict_result(content)
                return {"result": result, "response_body": response_body, "evidence": evidence}
            except Exception as ex:
                failure = {
                    "attempt": label,
                    "failure_type": type(ex).__name__,
                    "error": str(ex)[:500],
                }
                attempts.append(failure)
                raise SemanticJudgeError(str(ex), evidence={"attempts": attempts}) from ex

        completed: Dict[str, Any] | None = None
        try:
            completed = await call(*endpoints[0])
        except SemanticJudgeError:
            repair_prompt = (
                "Repair the prior judge response. Return one JSON object matching this schema exactly: "
                + json.dumps(JUDGE_JSON_SCHEMA, sort_keys=True)
                + "\nOriginal evaluation input:\n" + prompt
            )
            repair_request = self._request_payload(repair_prompt, model=self.model)
            try:
                completed = await call("repair", self.base_url, self.api_key, self.model, repair_request)
            except SemanticJudgeError as repair_error:
                if not independent_retry:
                    raise SemanticJudgeError(
                        "semantic judge produced invalid output and no independent retry is configured",
                        evidence={"attempts": attempts},
                    ) from repair_error
                retry_request = self._request_payload(prompt, model=retry_model)
                completed = await call("independent_retry", retry_base_url, retry_api_key, retry_model, retry_request)

        assert completed is not None
        result = completed["result"]
        response_body = completed["response_body"]
        usage = response_body.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0)
        completion_tokens = int(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0)
        billed_model = str(completed["evidence"].get("model") or self.model)
        prices = CostTracker.MODEL_PRICES.get(billed_model, CostTracker.MODEL_PRICES["__default__"])
        estimated_cost = (
            prompt_tokens / 1_000_000 * prices["prompt"]
            + completion_tokens / 1_000_000 * prices["completion"]
        )
        return {
            "verdict": bool(result.get("verdict")),
            "score": max(0.0, min(float(result.get("score", 0.0)), 1.0)),
            "faithfulness": max(0.0, min(float(result.get("faithfulness", 0.0)), 1.0)),
            "reason": str(result.get("reason", ""))[:500],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
            "estimated_cost_usd": estimated_cost,
            "http_status": completed["evidence"].get("http_status"),
            "finish_reason": completed["evidence"].get("finish_reason"),
            "response_hash": completed["evidence"].get("response_hash"),
            "attempt": completed["evidence"].get("attempt"),
            "failure_history": [item for item in attempts if item.get("failure_type")],
        }

    @staticmethod
    def _request_payload(prompt: str, *, model: str) -> Dict[str, Any]:
        provider = os.getenv("DOCUMENT_EVAL_JUDGE_PROVIDER", "openai-compatible").strip().lower()
        thinking = os.getenv("DOCUMENT_EVAL_JUDGE_THINKING", "").strip().lower()
        response_format: Dict[str, Any]
        if provider == "deepseek":
            response_format = {"type": "json_object"}
        else:
            response_format = {
                "type": "json_schema",
                "json_schema": {
                    "name": "document_benchmark_judge",
                    "strict": True,
                    "schema": JUDGE_JSON_SCHEMA,
                },
            }
        request = {
            "model": model,
            "temperature": 0,
            "stream": False,
            "max_tokens": max(int(os.getenv("DOCUMENT_EVAL_JUDGE_MAX_TOKENS", "1024")), 64),
            "response_format": response_format,
            "messages": [
                {"role": "system", "content": f"Document benchmark judge {JUDGE_PROMPT_VERSION}."},
                {"role": "user", "content": prompt},
            ],
        }
        if thinking:
            if thinking not in {"enabled", "disabled"}:
                raise ValueError("DOCUMENT_EVAL_JUDGE_THINKING must be enabled or disabled")
            request["thinking"] = {"type": thinking}
        return request

    @staticmethod
    def _strict_result(content: Any) -> Dict[str, Any]:
        if not isinstance(content, str) or not content.strip():
            raise ValueError("semantic judge returned empty content")
        result = json.loads(content)
        if not isinstance(result, dict) or set(result) != set(JUDGE_JSON_SCHEMA["required"]):
            raise ValueError("semantic judge JSON does not match required fields")
        if not isinstance(result["verdict"], bool):
            raise ValueError("semantic judge verdict must be boolean")
        if not isinstance(result["score"], (int, float)) or isinstance(result["score"], bool):
            raise ValueError("semantic judge score must be numeric")
        if not isinstance(result["faithfulness"], (int, float)) or isinstance(result["faithfulness"], bool):
            raise ValueError("semantic judge faithfulness must be numeric")
        if not 0 <= float(result["score"]) <= 1 or not 0 <= float(result["faithfulness"]) <= 1:
            raise ValueError("semantic judge scores must be between 0 and 1")
        if not isinstance(result["reason"], str) or len(result["reason"]) > 500:
            raise ValueError("semantic judge reason must be a string up to 500 characters")
        return result


def select_human_review_cases(
    rows: Iterable[Dict[str, Any]],
    *,
    sample_rate: float = 0.10,
    seed: int = 20260714,
) -> List[str]:
    """Select deterministic format samples plus every disagreement, gate failure and refusal."""
    grouped: Dict[str, Dict[str, Dict[str, Any]]] = {}
    mandatory = set()
    for row in rows:
        case = row.get("case", {})
        observation = row.get("observation", {})
        case_id = str(case.get("case_id", ""))
        grouped.setdefault(str(case.get("modality", "unknown")), {}).setdefault(case_id, row)
        judge = observation.get("semantic_judge") or {}
        human = observation.get("human_review") or {}
        if judge and human and bool(judge.get("verdict")) != bool(human.get("verdict")):
            mandatory.add(case_id)
        deterministic_answer = (row.get("scores", {}).get("answer_accuracy") or {}).get("value")
        if judge and (
            int(judge.get("agreement", 3)) < 3
            or (
                deterministic_answer is not None
                and bool(judge.get("verdict")) != bool(deterministic_answer)
            )
        ):
            mandatory.add(case_id)
        if observation.get("status") != "success" or case.get("no_answer"):
            mandatory.add(case_id)
        critical_scores = (
            row.get("scores", {}).get(name, {}).get("value")
            for name in ("answer_accuracy", "citation_locator_accuracy", "refusal_accuracy")
        )
        if any(value == 0 for value in critical_scores):
            mandatory.add(case_id)
        if (row.get("scores", {}).get("scope_leakage") or {}).get("value") == 1:
            mandatory.add(case_id)
    rng = random.Random(seed)
    for modality_rows in grouped.values():
        ordered = [modality_rows[key] for key in sorted(modality_rows)]
        count = max(1, int(len(ordered) * sample_rate)) if ordered else 0
        mandatory.update(str(row["case"]["case_id"]) for row in rng.sample(ordered, count))
    return sorted(value for value in mandatory if value)


def human_review_complete(review: Dict[str, Any], *, require_dual: bool = False) -> bool:
    """Return whether a human-review record satisfies the requested audit contract.

    Release reviews require two independent reviewers.  If their verdicts differ,
    an explicit third-party adjudication is mandatory.  The legacy single-review
    shape remains accepted outside release profiles.
    """
    if not isinstance(review, dict):
        return False
    reviews = review.get("reviews")
    if not isinstance(reviews, list):
        return bool(
            not require_dual
            and review.get("reviewer")
            and review.get("verdict") is not None
        )
    completed = [
        item for item in reviews
        if isinstance(item, dict) and item.get("reviewer") and item.get("verdict") is not None
    ]
    unique_reviewers = {str(item["reviewer"]).strip() for item in completed}
    minimum = 2 if require_dual else 1
    if len(completed) < minimum or len(unique_reviewers) < minimum:
        return False
    verdicts = {bool(item["verdict"]) for item in completed[:2]}
    if len(verdicts) > 1:
        adjudication = review.get("adjudication") or {}
        return bool(
            isinstance(adjudication, dict)
            and adjudication.get("reviewer")
            and adjudication.get("verdict") is not None
            and str(adjudication.get("reviewer")).strip() not in unique_reviewers
        )
    return True
