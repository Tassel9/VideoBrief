package com.videobrief.worker.config;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.service.config.AiProviderProperties;
import com.videobrief.worker.provider.AgentModelProvider;
import com.videobrief.worker.provider.MockTranscriptionProvider;
import com.videobrief.worker.provider.MockVisionOcrProvider;
import com.videobrief.worker.provider.SpringAiAgentModelProvider;
import com.videobrief.worker.provider.TranscriptionProvider;
import com.videobrief.worker.provider.VisionOcrProvider;
import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;

import static org.assertj.core.api.Assertions.assertThat;

class ProviderModeIsolationTest {

    private final ApplicationContextRunner contextRunner = new ApplicationContextRunner()
            .withUserConfiguration(OpenAiCompatibleConfig.class,
                    SpringAiAgentModelProvider.class,
                    MockVisionOcrProvider.class,
                    MockTranscriptionProvider.class)
            .withBean(ObjectMapper.class, ObjectMapper::new)
            .withBean(AiProviderProperties.class, this::properties)
            .withPropertyValues(
                    "videobrief.analysis.provider=mock",
                    "videobrief.analysis.chat-provider=openai-compatible",
                    "videobrief.analysis.vision-provider=mock",
                    "videobrief.analysis.transcription-provider=mock");

    @Test
    void enablesRealChatWhileKeepingVisionAndTranscriptionMocked() {
        contextRunner.run(context -> {
            assertThat(context).hasSingleBean(AgentModelProvider.class);
            assertThat(context.getBean(AgentModelProvider.class))
                    .isInstanceOf(SpringAiAgentModelProvider.class);
            assertThat(context).hasSingleBean(VisionOcrProvider.class);
            assertThat(context.getBean(VisionOcrProvider.class))
                    .isInstanceOf(MockVisionOcrProvider.class);
            assertThat(context).hasSingleBean(TranscriptionProvider.class);
            assertThat(context.getBean(TranscriptionProvider.class))
                    .isInstanceOf(MockTranscriptionProvider.class);
        });
    }

    private AiProviderProperties properties() {
        AiProviderProperties properties = new AiProviderProperties();
        properties.setChat(new AiProviderProperties.Endpoint(
                "https://api.deepseek.com", "test-key", "deepseek-v4-flash"));
        return properties;
    }
}
