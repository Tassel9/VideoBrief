import asyncio
from pathlib import Path

import pytest
from PIL import Image

from core.multimodal_extraction import ExtractionResult, ExtractionStatus
from core.multimodal_input import InputModality
from core.video_processing import (
    AudioArtifact,
    FrameArtifact,
    VideoContextProcessor,
    VideoProcessingError,
)


def _result(modality, text, *, provider, model="model", status=ExtractionStatus.SUCCESS):
    return ExtractionResult(
        modality=modality,
        pipeline="test",
        provider=provider,
        model=model,
        status=status,
        text=text,
        error="" if status == ExtractionStatus.SUCCESS else "failed",
    )


class FakeASR:
    async def transcribe(self, content, **kwargs):
        return _result(InputModality.AUDIO, content.decode(), provider="fake-asr")


class FailingASR:
    async def transcribe(self, content, **kwargs):
        return _result(
            InputModality.AUDIO,
            "",
            provider="fake-asr",
            status=ExtractionStatus.FAILED,
        )


class FakeOCR:
    async def extract_text(self, content, **kwargs):
        return _result(InputModality.IMAGE, "画面文字", provider="fake-ocr")


class FakeCaption:
    async def caption(self, content, **kwargs):
        return _result(InputModality.IMAGE, "老师正在讲课", provider="fake-caption")


class FailingVisual:
    async def extract_text(self, content, **kwargs):
        return _result(InputModality.IMAGE, "", provider="fake", status=ExtractionStatus.FAILED)

    async def caption(self, content, **kwargs):
        return _result(InputModality.IMAGE, "", provider="fake", status=ExtractionStatus.FAILED)


class FakeRunner:
    def __init__(self, *, audio_error=None, frame_error=None):
        self.audio_error = audio_error
        self.frame_error = frame_error
        self.audio_started = asyncio.Event()
        self.frame_started = asyncio.Event()

    async def probe_duration_ms(self, video_path):
        return 120_000

    async def extract_audio_segments(self, video_path, output_dir, **kwargs):
        self.audio_started.set()
        await asyncio.wait_for(self.frame_started.wait(), timeout=1)
        if self.audio_error:
            raise self.audio_error
        output_dir.mkdir(parents=True, exist_ok=True)
        first = output_dir / "audio_00000.wav"
        second = output_dir / "audio_00001.wav"
        first.write_text("第一分钟", encoding="utf-8")
        second.write_text("第二分钟", encoding="utf-8")
        return (
            AudioArtifact(first, 0, 60_000),
            AudioArtifact(second, 60_000, 120_000),
        )

    async def extract_keyframes(self, video_path, output_dir, **kwargs):
        self.frame_started.set()
        await asyncio.wait_for(self.audio_started.wait(), timeout=1)
        if self.frame_error:
            raise self.frame_error
        output_dir.mkdir(parents=True, exist_ok=True)
        first = output_dir / "frame_000001.jpg"
        second = output_dir / "frame_000002.jpg"
        Image.new("RGB", (16, 16), "white").save(first)
        image = Image.new("RGB", (16, 16), "black")
        for x in range(8):
            for y in range(16):
                image.putpixel((x, y), (255, 255, 255))
        image.save(second)
        return (FrameArtifact(first, 1_000), FrameArtifact(second, 65_000))


def _processor(tmp_path, runner, *, asr=None, ocr=None, caption=None):
    return VideoContextProcessor(
        runner=runner,
        asr_adapter=asr or FakeASR(),
        ocr_adapter=ocr or FakeOCR(),
        caption_adapter=caption or FakeCaption(),
        work_root=tmp_path / "work",
    )


@pytest.mark.asyncio
async def test_video_processor_runs_asr_and_frames_in_parallel_and_merges_timeline(tmp_path):
    runner = FakeRunner()
    processor = _processor(tmp_path, runner)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")

    result = await processor.process_file(
        media_id="media-1",
        video_path=source,
        source_name="course.mp4",
        user_goal="生成学习笔记",
    )

    assert len(result.context.segments) == 2
    assert result.context.segments[0].transcript == "第一分钟"
    assert result.context.segments[0].ocr_texts == ("画面文字",)
    assert result.context.segments[1].captions == ("老师正在讲课",)
    assert result.context.user_goal == "生成学习笔记"
    assert result.telemetry["partial_success"] is False
    assert not list((tmp_path / "work").iterdir())


@pytest.mark.asyncio
async def test_video_processor_degrades_when_asr_branch_fails(tmp_path):
    runner = FakeRunner(audio_error=RuntimeError("asr command failed"))
    processor = _processor(tmp_path, runner)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")

    result = await processor.process_file(media_id="media-2", video_path=source)

    assert result.context.segments
    assert not result.context.transcript_text
    assert result.telemetry["partial_success"] is True
    assert result.warnings[0].startswith("asr_branch_failed:")


@pytest.mark.asyncio
async def test_video_processor_degrades_when_frame_branch_fails(tmp_path):
    runner = FakeRunner(frame_error=RuntimeError("ffmpeg frames failed"))
    processor = _processor(tmp_path, runner)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")

    result = await processor.process_file(media_id="media-3", video_path=source)

    assert result.context.transcript_text == "第一分钟\n第二分钟"
    assert result.telemetry["partial_success"] is True
    assert any(item.startswith("frame_branch_failed:") for item in result.warnings)


@pytest.mark.asyncio
async def test_video_processor_fails_when_both_branches_fail_and_cleans_workdir(tmp_path):
    runner = FakeRunner(audio_error=RuntimeError("asr failed"), frame_error=RuntimeError("frames failed"))
    processor = _processor(tmp_path, runner)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")

    with pytest.raises(VideoProcessingError, match="both failed"):
        await processor.process_file(media_id="media-4", video_path=source)

    assert not list((tmp_path / "work").iterdir())


@pytest.mark.asyncio
async def test_video_processor_fails_when_adapters_return_no_content(tmp_path):
    runner = FakeRunner()
    visual = FailingVisual()
    processor = _processor(
        tmp_path,
        runner,
        asr=FailingASR(),
        ocr=visual,
        caption=visual,
    )
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")

    with pytest.raises(VideoProcessingError, match="both failed"):
        await processor.process_file(media_id="media-5", video_path=source)


@pytest.mark.asyncio
async def test_video_processing_result_converts_to_existing_extraction_contract(tmp_path):
    processor = _processor(tmp_path, FakeRunner())
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    processed = await processor.process_file(media_id="media-6", video_path=source)

    extraction = processed.to_extraction_result()

    assert extraction.status == ExtractionStatus.SUCCESS
    assert extraction.modality == InputModality.VIDEO
    assert extraction.pipeline == "audio_asr_frame_ocr_caption"
    assert extraction.metadata["video_context"]["media_id"] == "media-6"
    assert "[00:00-01:00]" in extraction.text
