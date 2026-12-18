package com.example.server.dto;

import java.util.List;

/**
 * 受控 AgentLoop 的显式状态：目标、计划、当前产物、Critic 反馈和轮次。
 */
public record AgentState(
        String goal,
        AgentPlan plan,
        AnalysisResult result,
        CriticResult critique,
        int round,
        List<String> warnings
) {
    public AgentState(String goal, AgentPlan plan, AnalysisResult result, CriticResult critique, int round) {
        this(goal, plan, result, critique, round, List.of());
    }

    public AgentState {
        if (goal == null || goal.isBlank()) throw new IllegalArgumentException("agent goal is required");
        if (round < 0) throw new IllegalArgumentException("agent round cannot be negative");
        goal = goal.trim();
        warnings = warnings == null ? List.of() : warnings.stream().distinct().limit(20).toList();
    }

    public AgentState withWarnings(List<String> additionalWarnings) {
        List<String> combined = new java.util.ArrayList<>(warnings);
        if (additionalWarnings != null) combined.addAll(additionalWarnings);
        return new AgentState(goal, plan, result, critique, round, combined);
    }

    public record AgentPlan(
            String understoodGoal,
            List<String> tasks
    ) {
        public AgentPlan {
            understoodGoal = understoodGoal == null ? "" : understoodGoal.trim();
            tasks = tasks == null ? List.of() : List.copyOf(tasks);
        }
    }

    public record CriticResult(
            boolean passed,
            List<String> feedback,
            List<String> missingRequirements,
            List<String> unsupportedClaims,
            List<Long> requiredTimestamps
    ) {
        public CriticResult {
            feedback = feedback == null ? List.of() : List.copyOf(feedback);
            missingRequirements = missingRequirements == null ? List.of() : List.copyOf(missingRequirements);
            unsupportedClaims = unsupportedClaims == null ? List.of() : List.copyOf(unsupportedClaims);
            requiredTimestamps = requiredTimestamps == null ? List.of() : List.copyOf(requiredTimestamps);
        }
    }
}
