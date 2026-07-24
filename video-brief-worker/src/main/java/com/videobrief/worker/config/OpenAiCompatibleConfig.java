package com.videobrief.worker.config;

import com.videobrief.service.config.AiProviderProperties;
import org.springframework.ai.audio.transcription.TranscriptionModel;
import org.springframework.ai.chat.client.ChatClient;
import org.springframework.ai.openai.OpenAiAudioTranscriptionModel;
import org.springframework.ai.openai.OpenAiAudioTranscriptionOptions;
import org.springframework.ai.openai.OpenAiChatModel;
import org.springframework.ai.openai.OpenAiChatOptions;
import org.springframework.ai.openai.api.OpenAiApi;
import org.springframework.ai.openai.api.OpenAiAudioApi;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
public class OpenAiCompatibleConfig {

    @Bean("agentChatClient")
    @ConditionalOnProperty(name = "videobrief.analysis.chat-provider", havingValue = "openai-compatible")
    ChatClient agentChatClient(AiProviderProperties properties) {
        return chatClient(properties.getChat(), 0.1);
    }

    @Bean("visionChatClient")
    @ConditionalOnProperty(name = "videobrief.analysis.vision-provider", havingValue = "openai-compatible")
    ChatClient visionChatClient(AiProviderProperties properties) {
        return chatClient(properties.getVision(), 0.0);
    }

    @Bean("transcriptionModel")
    @ConditionalOnProperty(name = "videobrief.analysis.transcription-provider", havingValue = "openai-compatible")
    TranscriptionModel transcriptionModel(AiProviderProperties properties) {
        AiProviderProperties.Endpoint endpoint = properties.getTranscription();
        OpenAiAudioApi api = OpenAiAudioApi.builder()
                .baseUrl(endpoint.getBaseUrl()).apiKey(endpoint.getApiKey()).build();
        OpenAiAudioTranscriptionOptions options = OpenAiAudioTranscriptionOptions.builder()
                .model(endpoint.getModel())
                .responseFormat(OpenAiAudioApi.TranscriptResponseFormat.JSON)
                .build();
        return new OpenAiAudioTranscriptionModel(api, options);
    }

    private ChatClient chatClient(AiProviderProperties.Endpoint endpoint, double temperature) {
        OpenAiApi api = OpenAiApi.builder().baseUrl(endpoint.getBaseUrl())
                .apiKey(endpoint.getApiKey()).build();
        OpenAiChatOptions options = OpenAiChatOptions.builder().model(endpoint.getModel())
                .temperature(temperature).build();
        return ChatClient.create(OpenAiChatModel.builder().openAiApi(api).defaultOptions(options).build());
    }
}
