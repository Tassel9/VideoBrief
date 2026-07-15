package com.videobrief.worker.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.common.utils.HashUtils;
import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.worker.domain.MediaModels;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;

@Component
@RequiredArgsConstructor
public class VideoContextAssembler {
    private final AnalysisProperties properties;
    private final ObjectMapper objectMapper;

    public List<VideoContextSegment> assemble(Long fileId, long durationMs,
                                              List<MediaModels.TranscriptEvidence> transcripts,
                                              List<MediaModels.OcrEvidence> ocr) {
        long window = properties.getContextWindowSeconds() * 1000L;
        long duration = Math.max(window, durationMs);
        List<VideoContextSegment> result = new ArrayList<>();
        int index = 0;
        for (long start = 0; start < duration; start += window) {
            long end = Math.min(duration, start + window);
            final long windowStart = start;
            final long windowEnd = end;
            List<MediaModels.TranscriptEvidence> speech = transcripts.stream()
                    .filter(value -> value.endMs() > windowStart && value.startMs() < windowEnd).toList();
            List<MediaModels.OcrEvidence> vision = ocr.stream()
                    .filter(value -> value.timestampMs() >= windowStart && value.timestampMs() < windowEnd).toList();
            List<String> evidence = new ArrayList<>();
            speech.forEach(value -> evidence.add(value.evidenceId(fileId)));
            vision.forEach(value -> evidence.add(value.evidenceId(fileId)));
            String transcript = speech.stream().map(MediaModels.TranscriptEvidence::content)
                    .filter(value -> value != null && !value.isBlank()).reduce((a, b) -> a + "\n" + b).orElse("");
            String ocrText = vision.stream().map(MediaModels.OcrEvidence::content)
                    .filter(value -> value != null && !value.isBlank()).distinct()
                    .reduce((a, b) -> a + "\n" + b).orElse("");
            VideoContextSegment segment = new VideoContextSegment();
            segment.setFileId(fileId);
            segment.setSegmentIndex(index++);
            segment.setStartMs(start);
            segment.setEndMs(end);
            segment.setTranscript(transcript);
            segment.setOcrText(ocrText);
            segment.setEvidenceIds(write(evidence));
            segment.setContextHash(HashUtils.sha256(String.join("|", String.valueOf(fileId),
                    String.valueOf(start), String.valueOf(end), transcript, ocrText, segment.getEvidenceIds())));
            segment.setGmtCreate(LocalDateTime.now());
            segment.setGmtModified(LocalDateTime.now());
            result.add(segment);
        }
        return result;
    }

    private String write(Object value) {
        try {
            return objectMapper.writeValueAsString(value);
        } catch (Exception e) {
            throw new IllegalStateException("VideoContext serialization failed", e);
        }
    }
}
