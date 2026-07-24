package com.videobrief.worker.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.common.utils.HashUtils;
import com.videobrief.model.entity.FileObject;
import com.videobrief.model.entity.OcrSegment;
import com.videobrief.model.entity.TranscriptSegment;
import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.config.MinioService;
import com.videobrief.service.mapper.OcrSegmentMapper;
import com.videobrief.service.mapper.TranscriptSegmentMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import com.videobrief.service.mapper.VideoContextSegmentMapper;
import com.videobrief.worker.domain.MediaModels;
import com.videobrief.worker.lease.FencedWriteExecutor;
import com.videobrief.worker.lease.LeaseToken;
import com.videobrief.worker.provider.TranscriptionProvider;
import com.videobrief.worker.provider.VisionOcrProvider;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.core.task.AsyncTaskExecutor;
import org.springframework.stereotype.Service;

import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.*;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Semaphore;
import java.util.stream.Stream;

@Service
@Slf4j
@RequiredArgsConstructor
public class VideoContextPipelineService {
    private final FfmpegService ffmpegService;
    private final TranscriptionProvider transcriptionProvider;
    private final VisionOcrProvider visionOcrProvider;
    private final MinioService minioService;
    private final TranscriptSegmentMapper transcriptMapper;
    private final OcrSegmentMapper ocrMapper;
    private final VideoContextSegmentMapper contextMapper;
    private final VideoAnalysisTaskMapper taskMapper;
    private final CheckpointService checkpointService;
    private final AiCallExecutor aiCallExecutor;
    private final VideoContextAssembler contextAssembler;
    private final AnalysisProperties properties;
    private final ObjectMapper objectMapper;
    private final FencedWriteExecutor fencedWriteExecutor;
    @Qualifier("aiExecutor")
    private final AsyncTaskExecutor aiExecutor;

    public MediaModels.VideoContextResult build(LeaseToken token, FileObject fileObject) {
        Long taskId = token.id();
        Path workDir = Path.of(properties.getWorkDir(), "task-" + taskId + "-" + UUID.randomUUID());
        try {
            Files.createDirectories(workDir);
            Path videoPath = workDir.resolve("source-video");
            try (InputStream input = minioService.download(fileObject.getObjectKey())) {
                Files.copy(input, videoPath);
            }

            String mediaHash = hash(fileObject.getFileMd5(), properties.getPipelineVersion(),
                    properties.getFfprobePath());
            MediaModels.MediaMetadata metadata = checkpointService
                    .load("PARSE", taskId, "MEDIA_PROBE", "", mediaHash,
                            MediaModels.MediaMetadata.class)
                    .orElseGet(() -> {
                        MediaModels.MediaMetadata value = ffmpegService.probe(videoPath);
                        checkpointService.save(token, "PARSE", taskId, "MEDIA_PROBE", "", mediaHash, value);
                        return value;
                    });

            List<MediaModels.AudioSlice> slices = ffmpegService.extractAudioSlices(
                    videoPath, workDir.resolve("audio"), metadata);
            List<MediaModels.KeyFrame> frames = ffmpegService.extractKeyFrames(
                    videoPath, workDir.resolve("frames"), metadata);

            CompletableFuture<BranchResult<MediaModels.TranscriptEvidence>> asr =
                    CompletableFuture.supplyAsync(() -> transcribe(token, fileObject, slices), aiExecutor);
            CompletableFuture<BranchResult<MediaModels.OcrEvidence>> ocr =
                    CompletableFuture.supplyAsync(() -> recognize(token, fileObject, frames), aiExecutor);

            BranchResult<MediaModels.TranscriptEvidence> asrResult = asr.join();
            BranchResult<MediaModels.OcrEvidence> ocrResult = ocr.join();
            List<String> issues = new ArrayList<>();
            issues.addAll(asrResult.issues());
            issues.addAll(ocrResult.issues());
            String quality = issues.isEmpty() ? "FULL" : "DEGRADED";

            persistEvidence(token, fileObject.getId(), asrResult.values(), ocrResult.values());
            String fuseHash = hash(fileObject.getFileMd5(), properties.getPipelineVersion(),
                    String.valueOf(properties.getContextWindowSeconds()), String.valueOf(metadata.durationMs()),
                    write(asrResult.values()), write(ocrResult.values()));
            List<VideoContextSegment> context = checkpointService.load("PARSE", taskId,
                    "CONTEXT_FUSE", "", fuseHash, new TypeReference<List<VideoContextSegment>>() {})
                    .orElseGet(() -> {
                        List<VideoContextSegment> value = contextAssembler.assemble(fileObject.getId(),
                                metadata.durationMs(), asrResult.values(), ocrResult.values());
                        checkpointService.save(token, "PARSE", taskId, "CONTEXT_FUSE", "", fuseHash, value);
                        return value;
                    });
            String contextVersion = contextVersion(context);
            persistContext(token, fileObject.getId(), context, contextVersion);
            return new MediaModels.VideoContextResult(asrResult.values(), ocrResult.values(),
                    quality, issues, contextVersion);
        } catch (Exception e) {
            throw e instanceof RuntimeException runtime ? runtime
                    : new IllegalStateException("VideoContext build failed", e);
        } finally {
            deleteTree(workDir);
        }
    }

    private BranchResult<MediaModels.TranscriptEvidence> transcribe(LeaseToken token, FileObject file,
                                                                     List<MediaModels.AudioSlice> slices) {
        Long taskId = token.id();
        if (slices.isEmpty()) return new BranchResult<>(List.of(), List.of());
        Semaphore limit = new Semaphore(2);
        List<String> issues = Collections.synchronizedList(new ArrayList<>());
        List<CompletableFuture<List<MediaModels.TranscriptEvidence>>> futures = slices.stream()
                .map(slice -> CompletableFuture.supplyAsync(() -> {
                    String inputHash = hash(file.getFileMd5(), "ASR", String.valueOf(slice.index()),
                            transcriptionProvider.providerName(), transcriptionProvider.modelName(),
                            properties.getPipelineVersion(), properties.getPromptVersion(),
                            String.valueOf(properties.getAudioSegmentSeconds()), properties.getFfmpegPath());
                    Optional<List<MediaModels.TranscriptEvidence>> cached = checkpointService.load(
                            "PARSE", taskId, "ASR_SEGMENT", String.valueOf(slice.index()), inputHash,
                            new TypeReference<>() {});
                    if (cached.isPresent()) return cached.get();
                    boolean acquired = false;
                    try {
                        limit.acquire();
                        acquired = true;
                        AiCallExecutor.CallRequest request = new AiCallExecutor.CallRequest(null, taskId,
                                "ASR_SEGMENT:" + slice.index(), inputHash,
                                transcriptionProvider.providerName(), transcriptionProvider.modelName(),
                                properties.getPromptVersion(),
                                AiCallExecutor.Modality.TRANSCRIPTION);
                        List<MediaModels.TranscriptEvidence> values = aiCallExecutor.execute(token, request,
                                new TypeReference<List<MediaModels.TranscriptEvidence>>() {},
                                () -> transcriptionProvider.transcribe(slice)).value();
                        checkpointService.save(token, "PARSE", taskId, "ASR_SEGMENT",
                                String.valueOf(slice.index()), inputHash, values);
                        return values;
                    } catch (Exception e) {
                        issues.add("ASR_SEGMENT:" + slice.index() + ":" + rootMessage(e));
                        return List.<MediaModels.TranscriptEvidence>of();
                    } finally {
                        if (acquired) limit.release();
                    }
                }, aiExecutor)).toList();
        List<MediaModels.TranscriptEvidence> values = futures.stream().flatMap(f -> f.join().stream())
                .sorted(Comparator.comparingLong(MediaModels.TranscriptEvidence::startMs)).toList();
        return new BranchResult<>(values, List.copyOf(issues));
    }

    private BranchResult<MediaModels.OcrEvidence> recognize(LeaseToken token, FileObject file,
                                                             List<MediaModels.KeyFrame> frames) {
        Long taskId = token.id();
        if (frames.isEmpty()) return new BranchResult<>(List.of(), List.of());
        Semaphore limit = new Semaphore(2);
        List<String> issues = Collections.synchronizedList(new ArrayList<>());
        List<CompletableFuture<List<MediaModels.OcrEvidence>>> futures = frames.stream()
                .map(frame -> CompletableFuture.supplyAsync(() -> {
                    String inputHash = hash(file.getFileMd5(), "OCR", String.valueOf(frame.index()),
                            visionOcrProvider.providerName(), visionOcrProvider.modelName(),
                            properties.getPipelineVersion(), properties.getPromptVersion(),
                            String.valueOf(properties.getSceneThreshold()),
                            String.valueOf(properties.getMinimumFrameIntervalSeconds()),
                            String.valueOf(properties.getFallbackFrameIntervalSeconds()),
                            String.valueOf(properties.getMaxKeyframes()), properties.getFfmpegPath());
                    Optional<List<MediaModels.OcrEvidence>> cached = checkpointService.load(
                            "PARSE", taskId, "OCR_BATCH", String.valueOf(frame.index()), inputHash,
                            new TypeReference<>() {});
                    if (cached.isPresent()) return cached.get();
                    boolean acquired = false;
                    try {
                        limit.acquire();
                        acquired = true;
                        AiCallExecutor.CallRequest request = new AiCallExecutor.CallRequest(null, taskId,
                                "OCR_BATCH:" + frame.index(), inputHash,
                                visionOcrProvider.providerName(), visionOcrProvider.modelName(),
                                properties.getPromptVersion(),
                                AiCallExecutor.Modality.VISION);
                        List<MediaModels.OcrEvidence> values = aiCallExecutor.execute(token, request,
                                new TypeReference<List<MediaModels.OcrEvidence>>() {},
                                () -> visionOcrProvider.recognize(List.of(frame))).value();
                        checkpointService.save(token, "PARSE", taskId, "OCR_BATCH",
                                String.valueOf(frame.index()), inputHash, values);
                        return values;
                    } catch (Exception e) {
                        issues.add("OCR_BATCH:" + frame.index() + ":" + rootMessage(e));
                        return List.<MediaModels.OcrEvidence>of();
                    } finally {
                        if (acquired) limit.release();
                    }
                }, aiExecutor)).toList();
        List<MediaModels.OcrEvidence> values = futures.stream().flatMap(f -> f.join().stream())
                .sorted(Comparator.comparingLong(MediaModels.OcrEvidence::timestampMs)).toList();
        return new BranchResult<>(values, List.copyOf(issues));
    }

    private void persistEvidence(LeaseToken token, Long fileId,
                                 List<MediaModels.TranscriptEvidence> transcripts,
                                 List<MediaModels.OcrEvidence> ocr) {
        fencedWriteExecutor.write(token, () -> {
            transcriptMapper.deleteByFileId(fileId);
            ocrMapper.deleteByFileId(fileId);
            for (MediaModels.TranscriptEvidence value : transcripts) {
                TranscriptSegment entity = new TranscriptSegment();
                entity.setFileId(fileId);
                entity.setSegmentIndex(value.segmentIndex());
                entity.setStartTime(value.startMs() / 1000.0);
                entity.setEndTime(value.endMs() / 1000.0);
                entity.setContent(value.content());
                entity.setGmtCreate(LocalDateTime.now());
                transcriptMapper.insert(entity);
            }
            for (MediaModels.OcrEvidence value : ocr) {
                OcrSegment entity = new OcrSegment();
                entity.setFileId(fileId);
                entity.setFrameIndex(value.frameIndex());
                entity.setTimestampMs(value.timestampMs());
                entity.setFrameObjectKey(value.frameObjectKey());
                entity.setContent(value.content());
                entity.setConfidence(value.confidence());
                entity.setGmtCreate(LocalDateTime.now());
                ocrMapper.insert(entity);
            }
        });
    }

    private void persistContext(LeaseToken token, Long fileId, List<VideoContextSegment> values,
                                String contextVersion) {
        fencedWriteExecutor.write(token, () -> {
            contextMapper.deleteByFileId(fileId);
            values.forEach(contextMapper::insert);
            if (taskMapper.setContextVersionFenced(token.id(), token.owner(), token.version(),
                    contextVersion) != 1) {
                throw new IllegalStateException("Context version write rejected by lease fence");
            }
        });
    }

    private String contextVersion(List<VideoContextSegment> context) {
        return hash(properties.getPipelineVersion(), properties.getPromptVersion(), write(
                context.stream().map(VideoContextSegment::getContextHash).toList()));
    }

    private String hash(String... values) {
        return HashUtils.sha256(String.join("|", values));
    }

    private String write(Object value) {
        try {
            return objectMapper.writeValueAsString(value);
        } catch (Exception e) {
            throw new IllegalStateException("JSON serialization failed", e);
        }
    }

    private String rootMessage(Throwable value) {
        Throwable current = value;
        while (current.getCause() != null) current = current.getCause();
        return current.getMessage() == null ? current.getClass().getSimpleName() : current.getMessage();
    }

    private void deleteTree(Path root) {
        if (root == null || !Files.exists(root)) return;
        try (Stream<Path> paths = Files.walk(root)) {
            paths.sorted(Comparator.reverseOrder()).forEach(path -> {
                try { Files.deleteIfExists(path); }
                catch (Exception e) { log.warn("Cannot delete temporary path {}", path); }
            });
        } catch (Exception e) {
            log.warn("Cannot clean temporary task directory {}", root);
        }
    }

    private record BranchResult<T>(List<T> values, List<String> issues) {}
}
