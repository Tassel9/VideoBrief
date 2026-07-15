package com.videobrief.worker.domain;

import java.nio.file.Path;
import java.util.List;

public final class MediaModels {
    private MediaModels() {}

    public record MediaMetadata(long durationMs, boolean hasAudio, boolean hasVideo,
                                Integer width, Integer height) {}

    public record AudioSlice(int index, long startMs, long endMs, Path path) {}

    public record KeyFrame(int index, long timestampMs, Path path) {}

    public record TranscriptEvidence(int segmentIndex, long startMs, long endMs,
                                     String content, Double confidence) {
        public String evidenceId(long fileId) { return "asr:" + fileId + ":" + segmentIndex; }
    }

    public record OcrEvidence(int frameIndex, long timestampMs, String frameObjectKey,
                              String content, Double confidence) {
        public String evidenceId(long fileId) { return "ocr:" + fileId + ":" + frameIndex; }
    }

    public record VideoContextResult(List<TranscriptEvidence> transcripts,
                                     List<OcrEvidence> ocr,
                                     String qualityStatus,
                                     List<String> issues,
                                     String contextVersion) {}
}
