package com.videobrief.worker.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.worker.domain.MediaModels;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

class VideoContextAssemblerTest {

    @Test
    void alignsTranscriptAndOcrIntoThirtySecondWindows() {
        AnalysisProperties properties = new AnalysisProperties();
        properties.setContextWindowSeconds(30);
        VideoContextAssembler assembler = new VideoContextAssembler(properties, new ObjectMapper());

        List<VideoContextSegment> result = assembler.assemble(9L, 60_000,
                List.of(
                        new MediaModels.TranscriptEvidence(0, 0, 30_000, "first", 1.0),
                        new MediaModels.TranscriptEvidence(1, 30_000, 60_000, "second", 1.0)),
                List.of(
                        new MediaModels.OcrEvidence(0, 5_000, null, "slide-a", 1.0),
                        new MediaModels.OcrEvidence(1, 45_000, null, "slide-b", 1.0)));

        assertEquals(2, result.size());
        assertEquals("first", result.get(0).getTranscript());
        assertEquals("slide-a", result.get(0).getOcrText());
        assertEquals("[\"asr:9:0\",\"ocr:9:0\"]", result.get(0).getEvidenceIds());
        assertEquals("second", result.get(1).getTranscript());
        assertEquals("[\"asr:9:1\",\"ocr:9:1\"]", result.get(1).getEvidenceIds());
        assertEquals(64, result.get(0).getContextHash().length());
    }

    @Test
    void createsAnEmptyWindowForZeroDurationMedia() {
        VideoContextAssembler assembler = new VideoContextAssembler(new AnalysisProperties(), new ObjectMapper());
        List<VideoContextSegment> result = assembler.assemble(1L, 0, List.of(), List.of());
        assertEquals(1, result.size());
        assertTrue(result.get(0).getEvidenceIds().equals("[]"));
        assertEquals(30_000, result.get(0).getEndMs());
    }
}
