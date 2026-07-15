package com.videobrief.worker.agent;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.service.config.AnalysisProperties;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.util.*;

@Component
@RequiredArgsConstructor
public class AgentWorkflowValidator {
    public static final Set<String> ALLOWED_TYPES = Set.of(
            "SUMMARY", "CHAPTERS", "KEY_POINTS", "TIMELINE", "ACTION_ITEMS");
    private final AnalysisProperties properties;
    private final ObjectMapper objectMapper;

    public void validatePlan(AgentModels.AnalysisPlan plan, Collection<String> requestedTypes) {
        validatePlan(plan, requestedTypes, Set.of());
    }

    public void validatePlan(AgentModels.AnalysisPlan plan, Collection<String> requestedTypes,
                             Set<String> externalDependencies) {
        if (plan == null || plan.steps() == null || plan.steps().isEmpty()) {
            throw new ValidationException("Planner returned no steps");
        }
        if (plan.steps().size() > properties.getMaxPlanSteps()) {
            throw new ValidationException("Planner exceeded maximum step count");
        }
        Map<String, AgentModels.PlannedStep> byKey = new LinkedHashMap<>();
        for (AgentModels.PlannedStep step : plan.steps()) {
            if (step == null || step.stepKey() == null || step.stepKey().isBlank()) {
                throw new ValidationException("Planner returned a blank stepKey");
            }
            String type = normalize(step.stepType());
            if (!ALLOWED_TYPES.contains(type) || !requestedTypes.contains(type)) {
                throw new ValidationException("Unsupported or unrequested step type: " + step.stepType());
            }
            if (byKey.putIfAbsent(step.stepKey(), step) != null) {
                throw new ValidationException("Duplicate stepKey: " + step.stepKey());
            }
        }
        for (AgentModels.PlannedStep step : plan.steps()) {
            for (String dependency : step.dependencies()) {
                if (!byKey.containsKey(dependency) && !externalDependencies.contains(dependency)) {
                    throw new ValidationException("Missing dependency: " + dependency);
                }
            }
        }
        detectCycles(byKey);
    }

    public AgentModels.Critique deterministicCritique(List<AgentModels.StepOutput> outputs,
                                                       List<VideoContextSegment> context,
                                                       Collection<String> requestedTypes) {
        Set<String> allowedEvidence = new HashSet<>();
        long maxEnd = 0;
        for (VideoContextSegment segment : context) {
            maxEnd = Math.max(maxEnd, segment.getEndMs() == null ? 0 : segment.getEndMs());
            allowedEvidence.addAll(evidence(segment));
        }
        List<String> issues = new ArrayList<>();
        Set<String> redo = new LinkedHashSet<>();
        Set<String> outputTypes = new HashSet<>();
        for (AgentModels.StepOutput output : outputs) {
            if (output == null || output.stepKey() == null) {
                issues.add("Executor returned an invalid output");
                continue;
            }
            outputTypes.add(normalize(output.stepType()));
            String outputType = normalize(output.stepType());
            if ("SUMMARY".equals(outputType) && (output.narrative() == null || output.narrative().isBlank())) {
                issues.add(output.stepKey() + " summary is empty");
                redo.add(output.stepKey());
            }
            if (!"SUMMARY".equals(outputType) && output.items().isEmpty()) {
                issues.add(output.stepKey() + " required items are empty");
                redo.add(output.stepKey());
            }
            if (output.evidenceIds().isEmpty() || !allowedEvidence.containsAll(output.evidenceIds())) {
                issues.add(output.stepKey() + " contains missing or unknown evidence");
                redo.add(output.stepKey());
            }
            for (AgentModels.ArtifactItem item : output.items()) {
                if (item.text() == null || item.text().isBlank()) {
                    issues.add(output.stepKey() + " item text is empty");
                    redo.add(output.stepKey());
                }
                if (!allowedEvidence.containsAll(item.evidenceIds())) {
                    issues.add(output.stepKey() + " item contains unknown evidence");
                    redo.add(output.stepKey());
                }
                if (item.startMs() != null && (item.startMs() < 0 || item.startMs() > maxEnd)) {
                    issues.add(output.stepKey() + " item startMs is out of range");
                    redo.add(output.stepKey());
                }
                if (item.endMs() != null && (item.endMs() < 0 || item.endMs() > maxEnd
                        || item.startMs() != null && item.endMs() < item.startMs())) {
                    issues.add(output.stepKey() + " item endMs is out of range");
                    redo.add(output.stepKey());
                }
            }
        }
        for (String requested : requestedTypes) {
            if (!outputTypes.contains(requested)) issues.add("Missing artifact type: " + requested);
        }
        return issues.isEmpty()
                ? new AgentModels.Critique("PASS", List.of(), List.of())
                : new AgentModels.Critique("REVISE", issues, List.copyOf(redo));
    }

    public List<List<AgentModels.PlannedStep>> executionWaves(AgentModels.AnalysisPlan plan,
                                                               Set<String> alreadyCompleted) {
        Map<String, AgentModels.PlannedStep> pending = new LinkedHashMap<>();
        plan.steps().forEach(step -> pending.put(step.stepKey(), step));
        Set<String> completed = new HashSet<>(alreadyCompleted);
        List<List<AgentModels.PlannedStep>> waves = new ArrayList<>();
        while (!pending.isEmpty()) {
            List<AgentModels.PlannedStep> wave = pending.values().stream()
                    .filter(step -> completed.containsAll(step.dependencies())).toList();
            if (wave.isEmpty()) throw new ValidationException("Plan cannot make progress");
            waves.add(wave);
            wave.forEach(step -> {
                pending.remove(step.stepKey());
                completed.add(step.stepKey());
            });
        }
        return waves;
    }

    private void detectCycles(Map<String, AgentModels.PlannedStep> steps) {
        Set<String> visiting = new HashSet<>();
        Set<String> visited = new HashSet<>();
        for (String key : steps.keySet()) visit(key, steps, visiting, visited);
    }

    private void visit(String key, Map<String, AgentModels.PlannedStep> steps,
                       Set<String> visiting, Set<String> visited) {
        if (!steps.containsKey(key)) return;
        if (visited.contains(key)) return;
        if (!visiting.add(key)) throw new ValidationException("Plan contains a dependency cycle");
        for (String dependency : steps.get(key).dependencies()) {
            visit(dependency, steps, visiting, visited);
        }
        visiting.remove(key);
        visited.add(key);
    }

    private List<String> evidence(VideoContextSegment segment) {
        try {
            return objectMapper.readValue(segment.getEvidenceIds(), new TypeReference<>() {});
        } catch (Exception e) {
            throw new ValidationException("Invalid VideoContext evidence JSON");
        }
    }

    private String normalize(String value) {
        return value == null ? "" : value.trim().toUpperCase(Locale.ROOT);
    }

    public static class ValidationException extends RuntimeException {
        public ValidationException(String message) { super(message); }
    }
}
