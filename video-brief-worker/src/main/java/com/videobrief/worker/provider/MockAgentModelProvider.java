package com.videobrief.worker.provider;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.worker.agent.AgentModels;
import lombok.RequiredArgsConstructor;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

import java.util.*;

@Component
@RequiredArgsConstructor
@ConditionalOnProperty(name = "videobrief.analysis.chat-provider", havingValue = "mock", matchIfMissing = true)
public class MockAgentModelProvider implements AgentModelProvider {
    private final ObjectMapper objectMapper;

    @Override
    public AgentModels.AnalysisPlan plan(String goal, List<String> artifactTypes,
                                         List<VideoContextSegment> context) {
        List<AgentModels.PlannedStep> steps = artifactTypes.stream()
                .map(type -> new AgentModels.PlannedStep(type.toLowerCase(Locale.ROOT), type,
                        List.of(), "Generate " + type + " with evidence"))
                .toList();
        return new AgentModels.AnalysisPlan(steps);
    }

    @Override
    public AgentModels.StepOutput execute(AgentModels.PlannedStep step, String goal,
                                          List<VideoContextSegment> context,
                                          List<AgentModels.StepOutput> dependencyOutputs) {
        List<AgentModels.ArtifactItem> items = context.stream().limit(8).map(segment ->
                new AgentModels.ArtifactItem(
                        "Segment " + segment.getSegmentIndex(),
                        textFor(segment), segment.getStartMs(), segment.getEndMs(), evidence(segment)))
                .toList();
        List<String> evidence = items.stream().flatMap(item -> item.evidenceIds().stream()).distinct().toList();
        String narrative = context.isEmpty() ? "No context available"
                : context.stream().limit(4).map(this::textFor).filter(s -> !s.isBlank())
                .reduce((a, b) -> a + " " + b).orElse("No textual evidence");
        return new AgentModels.StepOutput(step.stepKey(), step.stepType(), narrative, items, evidence);
    }

    @Override
    public AgentModels.Critique critique(String goal, List<AgentModels.StepOutput> outputs,
                                         List<VideoContextSegment> context) {
        List<String> failed = outputs.stream().filter(o -> o.evidenceIds().isEmpty())
                .map(AgentModels.StepOutput::stepKey).toList();
        return failed.isEmpty()
                ? new AgentModels.Critique("PASS", List.of(), List.of())
                : new AgentModels.Critique("REVISE", List.of("Missing evidence"), failed);
    }

    @Override
    public AgentModels.AnalysisPlan replan(String goal, AgentModels.AnalysisPlan current,
                                           AgentModels.Critique critique,
                                           List<AgentModels.StepOutput> acceptedOutputs) {
        Set<String> redo = new HashSet<>(critique.redoStepKeys());
        return new AgentModels.AnalysisPlan(current.steps().stream().filter(s -> redo.contains(s.stepKey())).toList());
    }

    @Override public String providerName() { return "mock"; }
    @Override public String modelName() { return "mock-agent-v2"; }

    private String textFor(VideoContextSegment segment) {
        return String.join(" ", Optional.ofNullable(segment.getTranscript()).orElse(""),
                Optional.ofNullable(segment.getOcrText()).orElse("")).trim();
    }

    private List<String> evidence(VideoContextSegment segment) {
        try { return objectMapper.readValue(segment.getEvidenceIds(), new TypeReference<>() {}); }
        catch (Exception e) { return List.of(); }
    }
}
