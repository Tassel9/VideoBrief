from __future__ import annotations

import asyncio
import inspect
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol, Sequence

from core.video_context import (
    FrameEvidence,
    TranscriptSpan,
    VideoContext,
    merge_timeline,
)


class VideoProcessingError(RuntimeError):
    pass


class VideoDependencyUnavailable(VideoProcessingError):
    pass


class VideoBranchError(VideoProcessingError):
    pass


@dataclass(frozen=True)
class AudioArtifact:
    path: Path
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class FrameArtifact:
    path: Path
    timestamp_ms: int


class VideoCommandRunner(Protocol):
    async def probe_duration_ms(self, video_path: Path) -> int:
        ...

    async def extract_audio_segments(
        self,
        video_path: Path,
        output_dir: Path,
        *,
        duration_ms: int,
        segment_ms: int,
    ) -> Sequence[AudioArtifact]:
        ...

    async def extract_keyframes(
        self,
        video_path: Path,
        output_dir: Path,
        *,
        duration_ms: int,
        scene_threshold: float,
        max_interval_seconds: float,
    ) -> Sequence[FrameArtifact]:
        ...


class FFmpegVideoCommandRunner:
    PTS_TIME = re.compile(r"pts_time:([0-9.]+)")

    def __init__(
        self,
        *,
        ffmpeg_path: Optional[str] = None,
        ffprobe_path: Optional[str] = None,
        command_timeout_seconds: Optional[float] = None,
    ) -> None:
        self.ffmpeg_path = ffmpeg_path or os.getenv("FFMPEG_PATH", "ffmpeg")
        self.ffprobe_path = ffprobe_path or os.getenv("FFPROBE_PATH", "ffprobe")
        self.command_timeout_seconds = float(
            command_timeout_seconds
            if command_timeout_seconds is not None
            else os.getenv("VIDEO_FFMPEG_TIMEOUT_SECONDS", "900")
        )
        if self.command_timeout_seconds <= 0:
            raise ValueError("VIDEO_FFMPEG_TIMEOUT_SECONDS must be positive")

    async def probe_duration_ms(self, video_path: Path) -> int:
        result = await self._run(
            [
                self.ffprobe_path,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ]
        )
        try:
            duration_ms = int(float(result.stdout.strip()) * 1000)
        except (TypeError, ValueError) as ex:
            raise VideoProcessingError("ffprobe returned an invalid duration") from ex
        if duration_ms <= 0:
            raise VideoProcessingError("video duration is zero")
        return duration_ms

    async def extract_audio_segments(
        self,
        video_path: Path,
        output_dir: Path,
        *,
        duration_ms: int,
        segment_ms: int,
    ) -> Sequence[AudioArtifact]:
        output_dir.mkdir(parents=True, exist_ok=True)
        output_pattern = output_dir / "audio_%05d.wav"
        await self._run(
            [
                self.ffmpeg_path,
                "-y",
                "-i",
                str(video_path),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                "-f",
                "segment",
                "-segment_time",
                f"{segment_ms / 1000:g}",
                "-reset_timestamps",
                "1",
                str(output_pattern),
            ]
        )
        files = sorted(output_dir.glob("audio_*.wav"))
        return tuple(
            AudioArtifact(
                path=path,
                start_ms=index * segment_ms,
                end_ms=min((index + 1) * segment_ms, duration_ms),
            )
            for index, path in enumerate(files)
            if index * segment_ms < duration_ms
        )

    async def extract_keyframes(
        self,
        video_path: Path,
        output_dir: Path,
        *,
        duration_ms: int,
        scene_threshold: float,
        max_interval_seconds: float,
    ) -> Sequence[FrameArtifact]:
        output_dir.mkdir(parents=True, exist_ok=True)
        output_pattern = output_dir / "frame_%06d.jpg"
        select = (
            f"select=eq(n\\,0)+gt(scene\\,{scene_threshold:g})+"
            f"gte(t-prev_selected_t\\,{max_interval_seconds:g}),showinfo"
        )
        result = await self._run(
            [
                self.ffmpeg_path,
                "-y",
                "-i",
                str(video_path),
                "-vf",
                select,
                "-fps_mode",
                "vfr",
                str(output_pattern),
            ]
        )
        timestamps = [
            int(float(match.group(1)) * 1000)
            for line in result.stderr.splitlines()
            if "showinfo" in line
            for match in [self.PTS_TIME.search(line)]
            if match is not None
        ]
        files = sorted(output_dir.glob("frame_*.jpg"))
        artifacts = []
        fallback_interval_ms = max(int(max_interval_seconds * 1000), 1)
        for index, path in enumerate(files):
            timestamp_ms = timestamps[index] if index < len(timestamps) else index * fallback_interval_ms
            artifacts.append(FrameArtifact(path=path, timestamp_ms=min(timestamp_ms, max(duration_ms - 1, 0))))
        return tuple(artifacts)

    async def _run(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        def execute() -> subprocess.CompletedProcess[str]:
            try:
                return subprocess.run(
                    list(args),
                    check=True,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.command_timeout_seconds,
                    shell=False,
                )
            except FileNotFoundError as ex:
                raise VideoDependencyUnavailable(f"video dependency is unavailable: {args[0]}") from ex
            except subprocess.TimeoutExpired as ex:
                raise VideoProcessingError(f"video command timed out after {self.command_timeout_seconds:g}s") from ex
            except subprocess.CalledProcessError as ex:
                detail = (ex.stderr or ex.stdout or "").strip()[-1000:]
                raise VideoProcessingError(f"video command failed: {detail or ex.returncode}") from ex

        return await asyncio.to_thread(execute)


FramePublisher = Callable[[str, Path, int], str | Awaitable[str]]
SummaryBuilder = Callable[[VideoContext], str | Awaitable[str]]


@dataclass(frozen=True)
class VideoProcessingResult:
    context: VideoContext
    warnings: tuple[str, ...] = ()
    telemetry: Dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.context.to_index_text()

    def to_extraction_result(self):
        from core.multimodal_extraction import ExtractionResult, ExtractionStatus
        from core.multimodal_input import InputModality

        return ExtractionResult(
            modality=InputModality.VIDEO,
            pipeline="audio_asr_frame_ocr_caption",
            provider="composite_video",
            status=ExtractionStatus.SUCCESS,
            text=self.text,
            metadata={
                "video_context": self.context.to_dict(),
                "warnings": list(self.warnings),
                "telemetry": dict(self.telemetry),
            },
        )


class VideoContextProcessor:
    def __init__(
        self,
        *,
        runner: VideoCommandRunner,
        asr_adapter: Any,
        ocr_adapter: Any,
        caption_adapter: Any,
        frame_publisher: Optional[FramePublisher] = None,
        summary_builder: Optional[SummaryBuilder] = None,
        work_root: Optional[Path] = None,
        segment_ms: int = 60_000,
        scene_threshold: float = 0.35,
        max_frame_interval_seconds: float = 30.0,
        asr_concurrency: int = 2,
        frame_concurrency: int = 3,
    ) -> None:
        if segment_ms <= 0 or asr_concurrency <= 0 or frame_concurrency <= 0:
            raise ValueError("video processor concurrency and segment duration must be positive")
        self.runner = runner
        self.asr_adapter = asr_adapter
        self.ocr_adapter = ocr_adapter
        self.caption_adapter = caption_adapter
        self.frame_publisher = frame_publisher
        self.summary_builder = summary_builder
        self.work_root = Path(work_root) if work_root else None
        self.segment_ms = segment_ms
        self.scene_threshold = scene_threshold
        self.max_frame_interval_seconds = max_frame_interval_seconds
        self.asr_concurrency = asr_concurrency
        self.frame_concurrency = frame_concurrency

    @classmethod
    def from_extraction_service(cls, service: Any) -> "VideoContextProcessor":
        return cls(
            runner=FFmpegVideoCommandRunner(),
            asr_adapter=service.asr_adapter,
            ocr_adapter=service.ocr_adapter,
            caption_adapter=service.caption_adapter,
            segment_ms=int(os.getenv("VIDEO_SEGMENT_SECONDS", "60")) * 1000,
            scene_threshold=float(os.getenv("VIDEO_SCENE_THRESHOLD", "0.35")),
            max_frame_interval_seconds=float(os.getenv("VIDEO_MAX_FRAME_INTERVAL_SECONDS", "30")),
            asr_concurrency=int(os.getenv("VIDEO_ASR_CONCURRENCY", "2")),
            frame_concurrency=int(os.getenv("VIDEO_FRAME_CONCURRENCY", "3")),
        )

    async def process_bytes(
        self,
        *,
        media_id: str,
        filename: str,
        content: bytes,
        user_goal: str = "",
    ) -> VideoProcessingResult:
        suffix = Path(filename or "video.mp4").suffix or ".mp4"
        root = self._make_work_dir("video-upload-")
        try:
            source = root / f"original{suffix}"
            await asyncio.to_thread(source.write_bytes, content)
            return await self.process_file(
                media_id=media_id,
                video_path=source,
                source_name=filename or source.name,
                user_goal=user_goal,
            )
        finally:
            await asyncio.to_thread(shutil.rmtree, root, True)

    async def process_file(
        self,
        *,
        media_id: str,
        video_path: Path,
        source_name: Optional[str] = None,
        user_goal: str = "",
    ) -> VideoProcessingResult:
        duration_ms = await self.runner.probe_duration_ms(video_path)
        work_dir = self._make_work_dir("video-context-")
        warnings: List[str] = []
        try:
            transcript_result, frame_result = await asyncio.gather(
                self._transcribe_branch(video_path, work_dir / "audio", duration_ms),
                self._frame_branch(media_id, video_path, work_dir / "frames", duration_ms),
                return_exceptions=True,
            )
            transcripts: Sequence[TranscriptSpan] = ()
            frames: Sequence[FrameEvidence] = ()
            if isinstance(transcript_result, BaseException):
                warnings.append(f"asr_branch_failed: {transcript_result}")
            else:
                transcripts = transcript_result
            if isinstance(frame_result, BaseException):
                warnings.append(f"frame_branch_failed: {frame_result}")
            else:
                frames = frame_result
            if isinstance(transcript_result, BaseException) and isinstance(frame_result, BaseException):
                raise VideoProcessingError("ASR and frame branches both failed: " + "; ".join(warnings))

            segments = merge_timeline(
                transcripts,
                frames,
                duration_ms=duration_ms,
                segment_ms=self.segment_ms,
            )
            if not segments:
                raise VideoProcessingError("video produced no usable speech or visual text")
            context = VideoContext(
                media_id=media_id,
                source=source_name or str(video_path),
                duration_ms=duration_ms,
                segments=segments,
                user_goal=user_goal,
                warnings=tuple(warnings),
            )
            if self.summary_builder is not None:
                summary = await _maybe_await(self.summary_builder(context))
                if str(summary or "").strip():
                    context = VideoContext(
                        **{**context.to_dict(), "segments": context.segments, "summary": str(summary)}
                    )
            return VideoProcessingResult(
                context=context,
                warnings=tuple(warnings),
                telemetry={
                    "duration_ms": duration_ms,
                    "transcript_segments": len(transcripts),
                    "evidence_frames": len(frames),
                    "timeline_segments": len(segments),
                    "partial_success": bool(warnings),
                },
            )
        finally:
            await asyncio.to_thread(shutil.rmtree, work_dir, True)

    async def _transcribe_branch(
        self,
        video_path: Path,
        audio_dir: Path,
        duration_ms: int,
    ) -> Sequence[TranscriptSpan]:
        artifacts = await self.runner.extract_audio_segments(
            video_path,
            audio_dir,
            duration_ms=duration_ms,
            segment_ms=self.segment_ms,
        )
        if not artifacts:
            raise VideoBranchError("video contains no extractable audio stream")
        semaphore = asyncio.Semaphore(self.asr_concurrency)

        async def transcribe(item: AudioArtifact) -> Optional[TranscriptSpan]:
            async with semaphore:
                content = await asyncio.to_thread(item.path.read_bytes)
                result = await self.asr_adapter.transcribe(
                    content,
                    filename=item.path.name,
                    content_type="audio/wav",
                )
                if not getattr(result, "ok", False):
                    return None
                return TranscriptSpan(
                    start_ms=item.start_ms,
                    end_ms=item.end_ms,
                    text=str(getattr(result, "text", "")),
                    provider=str(getattr(result, "provider", "")),
                    model=str(getattr(result, "model", "")),
                    confidence=getattr(result, "confidence", None),
                )

        spans = [item for item in await asyncio.gather(*(transcribe(item) for item in artifacts)) if item]
        if not spans:
            raise VideoBranchError("all ASR segments failed or returned empty text")
        return tuple(spans)

    async def _frame_branch(
        self,
        media_id: str,
        video_path: Path,
        frame_dir: Path,
        duration_ms: int,
    ) -> Sequence[FrameEvidence]:
        artifacts = await self.runner.extract_keyframes(
            video_path,
            frame_dir,
            duration_ms=duration_ms,
            scene_threshold=self.scene_threshold,
            max_interval_seconds=self.max_frame_interval_seconds,
        )
        if not artifacts:
            raise VideoBranchError("video contains no extractable keyframes")
        unique = await asyncio.to_thread(_deduplicate_frames, artifacts)
        semaphore = asyncio.Semaphore(self.frame_concurrency)

        async def extract(item: FrameArtifact) -> FrameEvidence:
            async with semaphore:
                content = await asyncio.to_thread(item.path.read_bytes)
                ocr_result, caption_result = await asyncio.gather(
                    self.ocr_adapter.extract_text(
                        content,
                        filename=item.path.name,
                        content_type="image/jpeg",
                    ),
                    self.caption_adapter.caption(
                        content,
                        filename=item.path.name,
                        content_type="image/jpeg",
                    ),
                )
                ocr_text = str(getattr(ocr_result, "text", "")) if getattr(ocr_result, "ok", False) else ""
                caption = (
                    str(getattr(caption_result, "text", ""))
                    if getattr(caption_result, "ok", False)
                    else ""
                )
                frame_ref = await self._publish_frame(media_id, item.path, item.timestamp_ms)
                return FrameEvidence(
                    timestamp_ms=item.timestamp_ms,
                    frame_ref=frame_ref,
                    ocr_text=ocr_text,
                    caption=caption,
                    perceptual_hash=_difference_hash(item.path),
                    provider="/".join(
                        value
                        for value in (
                            str(getattr(ocr_result, "provider", "")),
                            str(getattr(caption_result, "provider", "")),
                        )
                        if value
                    ),
                    model="/".join(
                        value
                        for value in (
                            str(getattr(ocr_result, "model", "")),
                            str(getattr(caption_result, "model", "")),
                        )
                        if value
                    ),
                )

        frames = tuple(await asyncio.gather(*(extract(item) for item in unique)))
        if not any(item.text for item in frames):
            raise VideoBranchError("all keyframe OCR/caption calls failed or returned empty text")
        return frames

    async def _publish_frame(self, media_id: str, path: Path, timestamp_ms: int) -> str:
        if self.frame_publisher is None:
            return f"media://{media_id}/frame?timestamp_ms={timestamp_ms}"
        value = self.frame_publisher(media_id, path, timestamp_ms)
        return str(await _maybe_await(value))

    def _make_work_dir(self, prefix: str) -> Path:
        if self.work_root:
            self.work_root.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=prefix, dir=str(self.work_root) if self.work_root else None))


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _deduplicate_frames(
    artifacts: Sequence[FrameArtifact],
    *,
    hamming_threshold: int = 5,
) -> tuple[FrameArtifact, ...]:
    result: List[FrameArtifact] = []
    previous_hash: Optional[int] = None
    for item in sorted(artifacts, key=lambda value: (value.timestamp_ms, str(value.path))):
        current_hash = int(_difference_hash(item.path), 16)
        if previous_hash is not None and (previous_hash ^ current_hash).bit_count() <= hamming_threshold:
            continue
        previous_hash = current_hash
        result.append(item)
    return tuple(result)


def _difference_hash(path: Path) -> str:
    try:
        from PIL import Image

        with Image.open(path) as source:
            gray = source.convert("L").resize((9, 8))
            pixels = list(gray.getdata())
        value = 0
        for row in range(8):
            offset = row * 9
            for column in range(8):
                value = (value << 1) | int(pixels[offset + column] > pixels[offset + column + 1])
        return f"{value:016x}"
    except Exception:
        # A stable fallback keeps fake/test runners and unsupported image
        # formats usable without weakening the primary visual dHash path.
        import hashlib

        return hashlib.blake2b(path.read_bytes(), digest_size=8).hexdigest()
