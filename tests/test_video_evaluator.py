import pytest

from evaluation.video_evaluator import (
    VideoEvaluationCase,
    VideoEvaluator,
    VideoJudgeScores,
)


class Judge:
    async def judge(self, case, answer):
        return VideoJudgeScores(0.9, 0.95, 0.8, 0.85, "ok")


@pytest.mark.asyncio
async def test_video_evaluator_combines_judge_with_deterministic_evidence_gate():
    evaluator = VideoEvaluator(Judge(), pass_threshold=0.75)
    case = VideoEvaluationCase(
        case_id="budget",
        question="预算何时确认？",
        video_context="[01:00-02:00] 预算确认",
        evidence_items=({"modality": "video", "start_ms": 60000, "end_ms": 120000},),
        expected_points=("预算确认",),
    )
    report = await evaluator.run(
        [case],
        lambda _: "预算在 [01:05-01:20] 确认。",
        version="video-v1",
        trace={"model": "test"},
    )
    assert report.pass_rate == 1.0
    assert report.averages["grounding"] == 0.95
    assert report.averages["timestamp_validity"] == 1.0
    assert report.averages["evidence_coverage"] == 1.0
    assert report.averages["evidence_faithfulness"] == 0.95
    assert report.results[0].trace["model"] == "test"


@pytest.mark.asyncio
async def test_video_evaluator_caps_grounding_when_timestamp_is_missing():
    evaluator = VideoEvaluator(Judge())
    case = VideoEvaluationCase(
        case_id="missing-citation",
        question="结论？",
        video_context="[00:00-01:00] 结论",
        evidence_items=({"modality": "video", "start_ms": 0, "end_ms": 60000},),
    )
    report = await evaluator.run([case], lambda _: "结论成立。", version="video-v2")
    assert report.pass_rate == 0.0
    assert report.averages["grounding"] == 0.0
