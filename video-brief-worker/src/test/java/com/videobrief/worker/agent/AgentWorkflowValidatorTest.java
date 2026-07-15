package com.videobrief.worker.agent;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.service.config.AnalysisProperties;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.*;

class AgentWorkflowValidatorTest {
    private final AgentWorkflowValidator validator =
            new AgentWorkflowValidator(new AnalysisProperties(), new ObjectMapper());

    @Test
    void validatesDagAndBuildsParallelWaves() {
        AgentModels.AnalysisPlan plan = new AgentModels.AnalysisPlan(List.of(
                new AgentModels.PlannedStep("summary", "SUMMARY", List.of(), "summary"),
                new AgentModels.PlannedStep("points", "KEY_POINTS", List.of(), "points"),
                new AgentModels.PlannedStep("timeline", "TIMELINE", List.of("summary", "points"), "timeline")));

        validator.validatePlan(plan, Set.of("SUMMARY", "KEY_POINTS", "TIMELINE"));
        List<List<AgentModels.PlannedStep>> waves = validator.executionWaves(plan, Set.of());
        assertEquals(2, waves.size());
        assertEquals(Set.of("summary", "points"), waves.get(0).stream()
                .map(AgentModels.PlannedStep::stepKey).collect(java.util.stream.Collectors.toSet()));
        assertEquals("timeline", waves.get(1).get(0).stepKey());
    }

    @Test
    void rejectsCyclesAndUnknownTypes() {
        AgentModels.AnalysisPlan cycle = new AgentModels.AnalysisPlan(List.of(
                new AgentModels.PlannedStep("a", "SUMMARY", List.of("b"), "a"),
                new AgentModels.PlannedStep("b", "KEY_POINTS", List.of("a"), "b")));
        assertThrows(AgentWorkflowValidator.ValidationException.class,
                () -> validator.validatePlan(cycle, Set.of("SUMMARY", "KEY_POINTS")));

        AgentModels.AnalysisPlan unknown = new AgentModels.AnalysisPlan(List.of(
                new AgentModels.PlannedStep("x", "FREE_FORM", List.of(), "x")));
        assertThrows(AgentWorkflowValidator.ValidationException.class,
                () -> validator.validatePlan(unknown, Set.of("FREE_FORM")));
    }

    @Test
    void deterministicCriticRejectsInventedEvidenceAndTimestamps() {
        VideoContextSegment context = new VideoContextSegment();
        context.setStartMs(0L);
        context.setEndMs(30_000L);
        context.setEvidenceIds("[\"asr:7:0\"]");
        AgentModels.StepOutput output = new AgentModels.StepOutput("summary", "SUMMARY", "text",
                List.of(new AgentModels.ArtifactItem("item", "text", 0L, 40_000L,
                        List.of("asr:7:99"))), List.of("asr:7:99"));

        AgentModels.Critique result = validator.deterministicCritique(
                List.of(output), List.of(context), Set.of("SUMMARY"));
        assertEquals("REVISE", result.verdict());
        assertEquals(List.of("summary"), result.redoStepKeys());
        assertTrue(result.issues().stream().anyMatch(issue -> issue.contains("unknown evidence")));
        assertTrue(result.issues().stream().anyMatch(issue -> issue.contains("out of range")));
    }
}
