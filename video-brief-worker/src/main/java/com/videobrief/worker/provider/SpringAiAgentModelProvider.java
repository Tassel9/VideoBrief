package com.videobrief.worker.provider;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.service.config.AiProviderProperties;
import com.videobrief.worker.agent.AgentModels;
import com.videobrief.worker.agent.AgentPromptCatalog;
import org.springframework.ai.chat.client.ChatClient;
import org.springframework.ai.openai.OpenAiChatOptions;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

import java.util.List;

@Component
@ConditionalOnProperty(name = "videobrief.analysis.chat-provider", havingValue = "openai-compatible")
public class SpringAiAgentModelProvider implements AgentModelProvider {
    private final ChatClient chatClient;
    private final ObjectMapper objectMapper;
    private final AiProviderProperties properties;

    public SpringAiAgentModelProvider(@Qualifier("agentChatClient") ChatClient chatClient,
                                      ObjectMapper objectMapper, AiProviderProperties properties) {
        this.chatClient = chatClient;
        this.objectMapper = objectMapper;
        this.properties = properties;
    }

    @Override
    public AgentModels.AnalysisPlan plan(String goal, List<String> artifactTypes,
                                         List<VideoContextSegment> context) {
        return chatClient.prompt().options(options(0.0))
                .system(AgentPromptCatalog.get(AgentPromptCatalog.Role.PLANNER).systemPrompt())
                .user("Goal: " + goal + "\nRequested: " + artifactTypes + "\nContext index: " + compactContext(context))
                .call().entity(AgentModels.AnalysisPlan.class);
    }

    @Override
    public AgentModels.StepOutput execute(AgentModels.PlannedStep step, String goal,
                                          List<VideoContextSegment> context,
                                          List<AgentModels.StepOutput> dependencyOutputs) {
        return chatClient.prompt().options(options(0.1))
                .system(AgentPromptCatalog.get(AgentPromptCatalog.Role.EXECUTOR).systemPrompt())
                .user("Goal: " + goal + "\nStep: " + json(step) + "\nDependencies: "
                        + json(dependencyOutputs) + "\nContext: " + compactContext(context))
                .call().entity(AgentModels.StepOutput.class);
    }

    @Override
    public AgentModels.Critique critique(String goal, List<AgentModels.StepOutput> outputs,
                                         List<VideoContextSegment> context) {
        return chatClient.prompt().options(options(0.0))
                .system(AgentPromptCatalog.get(AgentPromptCatalog.Role.CRITIC).systemPrompt())
                .user("Goal: " + goal + "\nOutputs: " + json(outputs) + "\nContext: " + compactContext(context))
                .call().entity(AgentModels.Critique.class);
    }

    @Override
    public AgentModels.AnalysisPlan replan(String goal, AgentModels.AnalysisPlan current,
                                           AgentModels.Critique critique,
                                           List<AgentModels.StepOutput> acceptedOutputs) {
        return chatClient.prompt().options(options(0.0))
                .system(AgentPromptCatalog.get(AgentPromptCatalog.Role.REPLANNER).systemPrompt())
                .user("Goal: " + goal + "\nCurrent plan: " + json(current) + "\nCritique: "
                        + json(critique) + "\nAccepted outputs: " + json(acceptedOutputs))
                .call().entity(AgentModels.AnalysisPlan.class);
    }

    @Override public String providerName() { return "openai-compatible"; }
    @Override public String modelName() { return properties.getChat().getModel(); }

    private OpenAiChatOptions options(double temperature) {
        return OpenAiChatOptions.builder().temperature(temperature).build();
    }

    private String compactContext(List<VideoContextSegment> context) {
        String value = json(context);
        return value.length() <= 120_000 ? value : value.substring(0, 120_000);
    }

    private String json(Object value) {
        try { return objectMapper.writeValueAsString(value); }
        catch (Exception e) { throw new IllegalStateException("Cannot serialize agent input", e); }
    }
}
