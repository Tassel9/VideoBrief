package com.videobrief.worker.agent;

import java.util.ArrayList;
import java.util.List;

public final class AgentModels {
    private AgentModels() {}

    public record AnalysisPlan(List<PlannedStep> steps) {
        public AnalysisPlan { steps = steps == null ? new ArrayList<>() : steps; }
    }

    public record PlannedStep(String stepKey, String stepType, List<String> dependencies,
                              String instruction) {
        public PlannedStep { dependencies = dependencies == null ? new ArrayList<>() : dependencies; }
    }

    public record ArtifactItem(String title, String text, Long startMs, Long endMs,
                               List<String> evidenceIds) {
        public ArtifactItem { evidenceIds = evidenceIds == null ? new ArrayList<>() : evidenceIds; }
    }

    public record StepOutput(String stepKey, String stepType, String narrative,
                             List<ArtifactItem> items, List<String> evidenceIds) {
        public StepOutput {
            items = items == null ? new ArrayList<>() : items;
            evidenceIds = evidenceIds == null ? new ArrayList<>() : evidenceIds;
        }
    }

    public record Critique(String verdict, List<String> issues, List<String> redoStepKeys) {
        public Critique {
            issues = issues == null ? new ArrayList<>() : issues;
            redoStepKeys = redoStepKeys == null ? new ArrayList<>() : redoStepKeys;
        }
    }
}
