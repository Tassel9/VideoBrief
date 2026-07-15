package com.videobrief.worker.agent;

import com.videobrief.model.vo.VideoBriefArtifactV1;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;

class ArtifactAssemblerTest {
    @Test
    void mapsStepOutputsToVersionedArtifact() {
        AgentModels.ArtifactItem item = new AgentModels.ArtifactItem(
                "Chapter 1", "Grounded text", 0L, 30_000L, List.of("asr:1:0"));
        VideoBriefArtifactV1 artifact = new ArtifactAssembler().assemble(3L, 1L, List.of(
                new AgentModels.StepOutput("summary", "SUMMARY", "Overview", List.of(item), List.of("asr:1:0")),
                new AgentModels.StepOutput("chapters", "CHAPTERS", "", List.of(item), List.of("asr:1:0")),
                new AgentModels.StepOutput("timeline", "TIMELINE", "", List.of(item), List.of("asr:1:0"))),
                "PASS", 1, List.of());

        assertEquals("VideoBriefArtifactV1", artifact.getSchemaVersion());
        assertEquals("Overview", artifact.getOverview());
        assertEquals(1, artifact.getChapters().size());
        assertEquals(1, artifact.getTimeline().size());
        assertEquals("PASS", artifact.getQuality().getStatus());
    }
}
