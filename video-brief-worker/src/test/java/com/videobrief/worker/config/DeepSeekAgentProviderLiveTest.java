package com.videobrief.worker.config;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.service.config.AiProviderProperties;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.worker.agent.AgentModels;
import com.videobrief.worker.agent.AgentWorkflowValidator;
import com.videobrief.worker.provider.SpringAiAgentModelProvider;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

import java.util.List;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

@EnabledIfEnvironmentVariable(named = "VIDEO_BRIEF_RUN_LIVE_AI_TESTS", matches = "true")
class DeepSeekAgentProviderLiveTest {

    @Test
    void satisfiesAllFourRoleContractsAgainstConfiguredDeepSeekModel() {
        String baseUrl = required("VIDEO_BRIEF_AI_CHAT_BASE_URL");
        String apiKey = required("VIDEO_BRIEF_AI_CHAT_API_KEY");
        String model = required("VIDEO_BRIEF_AI_CHAT_MODEL");
        AiProviderProperties properties = new AiProviderProperties();
        properties.setChat(new AiProviderProperties.Endpoint(baseUrl, apiKey, model));
        ObjectMapper objectMapper = new ObjectMapper();
        OpenAiCompatibleConfig config = new OpenAiCompatibleConfig();
        SpringAiAgentModelProvider provider = new SpringAiAgentModelProvider(
                config.agentChatClient(properties), objectMapper, properties);
        AgentWorkflowValidator validator = new AgentWorkflowValidator(
                new AnalysisProperties(), objectMapper);
        List<VideoContextSegment> context = List.of(context());

        AgentModels.AnalysisPlan generatedPlan = provider.plan(
                "Create a concise evidence-grounded brief", List.of("SUMMARY", "KEY_POINTS"), context);
        validator.validatePlan(generatedPlan, Set.of("SUMMARY", "KEY_POINTS"));

        AgentModels.PlannedStep pointStep = new AgentModels.PlannedStep(
                "points", "KEY_POINTS", List.of(), "Extract the stated launch date as one key point");
        AgentModels.AnalysisPlan pointPlan = new AgentModels.AnalysisPlan(List.of(pointStep));
        AgentModels.StepOutput output = provider.execute(pointStep,
                "Create a concise evidence-grounded brief", context, List.of());
        AgentModels.Critique deterministic = validator.deterministicCritique(
                List.of(output), context, Set.of("KEY_POINTS"), pointPlan);
        assertTrue(Set.of("PASS", "REVISE").contains(deterministic.verdict()),
                () -> "Executor contract failed: " + deterministic.issues());

        AgentModels.Critique modelCritique = provider.critique(
                "Create a concise evidence-grounded brief", List.of(output), context);
        assertTrue(Set.of("PASS", "REVISE", "FAIL").contains(modelCritique.verdict()));

        AgentModels.AnalysisPlan current = new AgentModels.AnalysisPlan(List.of(
                new AgentModels.PlannedStep("summary", "SUMMARY", List.of(), "Summarize"),
                pointStep));
        AgentModels.StepOutput acceptedSummary = new AgentModels.StepOutput(
                "summary", "SUMMARY", "The launch is scheduled for 2026-08-01.",
                List.of(), List.of("asr:live:0"));
        AgentModels.Critique revise = new AgentModels.Critique(
                "REVISE", List.of("Make the key point more concise"), List.of("points"));
        AgentModels.AnalysisPlan replacement = provider.replan(
                "Create a concise evidence-grounded brief", current, revise, List.of(acceptedSummary));
        validator.validateReplacementPlan(replacement, Set.of("SUMMARY", "KEY_POINTS"),
                current, Set.of("points"), Set.of("summary"));
        assertNotNull(replacement.steps().get(0).instruction());
    }

    private VideoContextSegment context() {
        VideoContextSegment segment = new VideoContextSegment();
        segment.setFileId(99L);
        segment.setSegmentIndex(0);
        segment.setStartMs(0L);
        segment.setEndMs(30_000L);
        segment.setTranscript("The product launch is scheduled for 2026-08-01.");
        segment.setOcrText("Launch date: 2026-08-01");
        segment.setEvidenceIds("[\"asr:live:0\",\"ocr:live:0\"]");
        segment.setContextHash("live-context");
        return segment;
    }

    private String required(String name) {
        String value = System.getenv(name);
        if (value == null || value.isBlank()) {
            throw new IllegalStateException(name + " is required for the live AI test");
        }
        return value;
    }
}
