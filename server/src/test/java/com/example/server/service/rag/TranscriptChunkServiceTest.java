package com.example.server.service.rag;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class TranscriptChunkServiceTest {

    private TranscriptChunkService service;

    @BeforeEach
    void setUp() {
        service = new TranscriptChunkService();
        ReflectionTestUtils.setField(service, "chunkSize", 120);
        ReflectionTestUtils.setField(service, "chunkOverlap", 20);
    }

    @Test
    void splitSkipsFailedTranscript() {
        List<TranscriptChunk> chunks = service.split("❌ ASR failed");

        assertTrue(chunks.isEmpty());
    }

    @Test
    void splitCreatesOrderedChunksForLongTranscript() {
        StringBuilder text = new StringBuilder();
        for (int i = 0; i < 40; i++) {
            text.append("Sentence ").append(i).append(" explains retrieval and context; ");
        }

        List<TranscriptChunk> chunks = service.split(text.toString());

        assertFalse(chunks.isEmpty());
        assertTrue(chunks.size() > 1);
        assertEquals(0, chunks.get(0).chunkIndex());
        assertEquals(1, chunks.get(1).chunkIndex());
        assertTrue(chunks.stream().allMatch(chunk -> chunk.content().length() >= 80));
    }
}
