package com.videobrief.worker.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.AnalysisCheckpoint;
import com.videobrief.service.mapper.AnalysisCheckpointMapper;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;

import java.util.Optional;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class CheckpointServiceTest {

    @Test
    void onlyReusesCheckpointForExactInputHash() {
        AnalysisCheckpointMapper mapper = mock(AnalysisCheckpointMapper.class);
        AnalysisCheckpoint saved = new AnalysisCheckpoint();
        saved.setOutputJson("{\"value\":\"cached\"}");
        when(mapper.selectSuccessful("PARSE", 9L, "CONTEXT_FUSE", "", "hash-a"))
                .thenReturn(saved);
        CheckpointService service = new CheckpointService(mapper, new ObjectMapper());

        assertEquals("cached", service.load("PARSE", 9L, "CONTEXT_FUSE", "", "hash-a", Value.class)
                .orElseThrow().value());
        assertEquals(Optional.empty(), service.load(
                "PARSE", 9L, "CONTEXT_FUSE", "", "hash-b", Value.class));
    }

    @Test
    void persistsOutputHashAndNormalizesNullItemKey() {
        AnalysisCheckpointMapper mapper = mock(AnalysisCheckpointMapper.class);
        CheckpointService service = new CheckpointService(mapper, new ObjectMapper());

        service.save("AGENT", 3L, "PLAN", null, "input-hash", new Value("planned"));

        ArgumentCaptor<AnalysisCheckpoint> captor = ArgumentCaptor.forClass(AnalysisCheckpoint.class);
        verify(mapper).insert(captor.capture());
        AnalysisCheckpoint value = captor.getValue();
        assertEquals("", value.getItemKey());
        assertEquals("SUCCESS", value.getStatus());
        assertTrue(value.getOutputHash().matches("[a-f0-9]{64}"));
    }

    record Value(String value) {}
}
