import pytest

from core.video_context import (
    FrameEvidence,
    LongVideoContextSelector,
    TranscriptSpan,
    VideoContext,
    VideoSegment,
    format_timestamp,
    merge_timeline,
)


def test_merge_timeline_combines_asr_ocr_caption_and_frames():
    transcripts = [
        TranscriptSpan(0, 30_000, "介绍二叉树"),
        TranscriptSpan(62_000, 90_000, "讲解中序遍历"),
    ]
    frames = [
        FrameEvidence(2_000, "frames/first.jpg", ocr_text="根节点", caption="课程标题页"),
        FrameEvidence(75_000, "frames/second.jpg", ocr_text="左子树 根 右子树"),
    ]

    segments = merge_timeline(transcripts, frames, duration_ms=125_000)

    assert [(item.start_ms, item.end_ms) for item in segments] == [
        (0, 60_000),
        (60_000, 120_000),
    ]
    assert segments[0].transcript == "介绍二叉树"
    assert segments[0].ocr_texts == ("根节点",)
    assert segments[0].captions == ("课程标题页",)
    assert segments[1].frame_refs == ("frames/second.jpg",)
    assert "ASR: 讲解中序遍历" in segments[1].text


def test_merge_timeline_drops_empty_windows_and_clamps_last_window():
    segments = merge_timeline(
        [TranscriptSpan(120_000, 121_000, "结尾")],
        [],
        duration_ms=121_500,
    )
    assert len(segments) == 1
    assert segments[0].start_ms == 120_000
    assert segments[0].end_ms == 121_500


def test_video_context_round_trip_and_index_text():
    segment = VideoSegment(
        0,
        60_000,
        transcript="课程内容",
        ocr_texts=("标题",),
        frame_refs=("frame.jpg",),
        evidence=(FrameEvidence(1_000, "frame.jpg", ocr_text="标题"),),
    )
    context = VideoContext(
        media_id="media-1",
        source="media/media-1/original.mp4",
        duration_ms=60_000,
        segments=(segment,),
        summary="一节课程",
    )

    restored = VideoContext.from_dict(context.to_dict())

    assert restored == context
    assert "[视频摘要]" in restored.to_index_text()
    assert "[00:00-01:00]" in restored.to_index_text()


def test_long_video_selector_keeps_summary_recent_and_goal_recall():
    segments = tuple(
        VideoSegment(index * 60_000, (index + 1) * 60_000, transcript=text)
        for index, text in enumerate(
            [
                "课程开场与学习目标",
                "数组和链表的基本概念",
                "二叉树前序遍历算法",
                "二叉树中序遍历与代码",
                "复杂度分析",
                "课程总结",
            ]
        )
    )
    context = VideoContext(
        media_id="media-2",
        source="video.mp4",
        duration_ms=360_000,
        segments=segments,
        summary="数据结构课程",
    )
    selector = LongVideoContextSelector(
        recent_window_ms=120_000,
        recent_limit=2,
        recall_limit=2,
        total_limit=4,
    )

    selected = selector.select(context, "二叉树遍历")

    assert selected.summary == "数据结构课程"
    assert [item.start_ms for item in selected.recent_segments] == [240_000, 300_000]
    assert {item.start_ms for item in selected.recalled_segments} == {120_000, 180_000}
    assert len(selected.selected_segments) == 4
    assert selected.trace["strategy"] == "summary_recent_semantic"
    assert "[目标相关召回]" in selected.to_prompt_text()


def test_long_video_selector_uses_injected_semantic_scorer():
    segments = (
        VideoSegment(0, 60_000, transcript="第一段"),
        VideoSegment(60_000, 120_000, transcript="第二段"),
        VideoSegment(120_000, 180_000, transcript="最后一段"),
    )
    context = VideoContext("media-3", "video.mp4", 180_000, segments)
    selector = LongVideoContextSelector(
        recent_window_ms=60_000,
        recent_limit=1,
        recall_limit=1,
        semantic_scorer=lambda goal, item: 1.0 if item.start_ms == 60_000 else 0.0,
    )

    selected = selector.select(context, "任意目标")

    assert selected.recent_segments == (segments[2],)
    assert selected.recalled_segments == (segments[1],)


def test_video_context_rejects_out_of_range_evidence():
    with pytest.raises(ValueError, match="outside"):
        VideoSegment(
            0,
            60_000,
            transcript="内容",
            evidence=(FrameEvidence(60_000, "frame.jpg"),),
        )


@pytest.mark.parametrize(
    ("timestamp_ms", "expected"),
    [(0, "00:00"), (65_000, "01:05"), (3_665_000, "01:01:05")],
)
def test_format_timestamp(timestamp_ms, expected):
    assert format_timestamp(timestamp_ms) == expected
