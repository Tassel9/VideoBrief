from __future__ import annotations

import json
import statistics
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Protocol, Sequence

from core.video_evidence import VideoEvidenceValidator


@dataclass(frozen=True)
class VideoEvaluationCase:
    case_id: str
    question: str
    video_context: str
    evidence_items: tuple[Dict[str, Any], ...]
    expected_points: tuple[str, ...] = ()


@dataclass(frozen=True)
class VideoJudgeScores:
    relevance: float
    grounding: float
    completeness: float
    actionability: float
    rationale: str = ""

    @property
    def overall(self) -> float:
        return statistics.mean((self.relevance, self.grounding, self.completeness, self.actionability))


@dataclass(frozen=True)
class VideoCaseResult:
    case_id: str
    answer: str
    scores: VideoJudgeScores
    passed: bool
    evidence_validation: Dict[str, Any]
    trace: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class VideoEvaluationReport:
    version: str
    timestamp: str
    total: int
    passed: int
    pass_rate: float
    averages: Dict[str, float]
    regressions: tuple[str, ...]
    results: tuple[VideoCaseResult, ...]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class VideoJudge(Protocol):
    async def judge(self, case: VideoEvaluationCase, answer: str) -> VideoJudgeScores:
        ...


class VideoLLMJudge:
    PROMPT = """你是视频分析质量评审。根据 VideoContext 证据评估回答，只返回 JSON。
问题：{question}
预期要点：{expected_points}
VideoContext：{context}
回答：{answer}
评分字段均为 0.0-1.0：relevance（相关性）、grounding（时间戳证据一致性）、completeness（要点覆盖）、actionability（结构与可执行性），并返回 rationale。"""

    def __init__(self, client: Any, model: str) -> None:
        self.client = client
        self.model = model

    async def judge(self, case: VideoEvaluationCase, answer: str) -> VideoJudgeScores:
        response = await self.client.messages.create(
            model=self.model,
            max_tokens=400,
            temperature=0.0,
            messages=[{
                "role": "user",
                "content": self.PROMPT.format(
                    question=case.question,
                    expected_points="；".join(case.expected_points),
                    context=case.video_context,
                    answer=answer,
                ),
            }],
        )
        raw = str(response.content[0].text or "")
        payload = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])
        return VideoJudgeScores(
            relevance=_score(payload.get("relevance")),
            grounding=_score(payload.get("grounding")),
            completeness=_score(payload.get("completeness")),
            actionability=_score(payload.get("actionability")),
            rationale=str(payload.get("rationale") or ""),
        )


AnswerProvider = Callable[[VideoEvaluationCase], str | Awaitable[str]]


class VideoEvaluator:
    def __init__(self, judge: VideoJudge, *, pass_threshold: float = 0.75) -> None:
        self.judge = judge
        self.pass_threshold = float(pass_threshold)
        self.evidence_validator = VideoEvidenceValidator()

    async def run(
        self,
        cases: Sequence[VideoEvaluationCase],
        answer_provider: AnswerProvider,
        *,
        version: str,
        baseline: Optional[VideoEvaluationReport] = None,
        trace: Optional[Dict[str, Any]] = None,
    ) -> VideoEvaluationReport:
        results = []
        for case in cases:
            value = answer_provider(case)
            answer = await value if hasattr(value, "__await__") else str(value)
            judged = await self.judge.judge(case, answer)
            evidence = self.evidence_validator.validate(answer, case.evidence_items)
            scores = VideoJudgeScores(
                relevance=judged.relevance,
                grounding=min(judged.grounding, evidence.grounding_score),
                completeness=judged.completeness,
                actionability=judged.actionability,
                rationale=judged.rationale,
            )
            results.append(VideoCaseResult(
                case_id=case.case_id,
                answer=answer,
                scores=scores,
                passed=scores.overall >= self.pass_threshold and evidence.valid,
                evidence_validation=evidence.to_dict(),
                trace={"version": version, **(trace or {})},
            ))
        averages = {
            name: round(statistics.mean(getattr(result.scores, name) for result in results), 4)
            for name in ("relevance", "grounding", "completeness", "actionability")
        } if results else {}
        averages["timestamp_validity"] = round(
            statistics.mean(result.evidence_validation["grounding_score"] for result in results), 4
        ) if results else 0.0
        averages["evidence_coverage"] = round(
            statistics.mean(result.evidence_validation["coverage_score"] for result in results), 4
        ) if results else 0.0
        averages["evidence_faithfulness"] = round(
            statistics.mean(result.scores.grounding for result in results), 4
        ) if results else 0.0
        averages["overall"] = round(statistics.mean(result.scores.overall for result in results), 4) if results else 0.0
        regressions = _regressions(averages, baseline.averages if baseline else {})
        return VideoEvaluationReport(
            version=version,
            timestamp=datetime.now().isoformat(),
            total=len(results),
            passed=sum(1 for result in results if result.passed),
            pass_rate=round(sum(1 for result in results if result.passed) / len(results), 4) if results else 0.0,
            averages=averages,
            regressions=tuple(regressions),
            results=tuple(results),
        )

    @staticmethod
    def save(report: VideoEvaluationReport, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")


def _score(value: Any) -> float:
    try:
        return max(0.0, min(float(value), 1.0))
    except (TypeError, ValueError):
        return 0.0


def _regressions(current: Dict[str, float], baseline: Dict[str, float], threshold: float = 0.05) -> list[str]:
    regressions = []
    for name, value in current.items():
        previous = baseline.get(name)
        if previous is not None and previous - value > threshold:
            regressions.append(f"{name}: {previous:.3f} -> {value:.3f}")
    return regressions
