package com.videobrief.service.config;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

@Data
@Component
@ConfigurationProperties(prefix = "videobrief.ai")
public class AiProviderProperties {
    private Endpoint chat = new Endpoint("https://api.openai.com", "disabled", "gpt-4o-mini");
    private Endpoint vision = new Endpoint("https://api.openai.com", "disabled", "gpt-4o-mini");
    private Endpoint transcription = new Endpoint("https://api.openai.com", "disabled", "whisper-1");

    @Data
    public static class Endpoint {
        private String baseUrl;
        private String apiKey;
        private String model;

        public Endpoint() {}

        public Endpoint(String baseUrl, String apiKey, String model) {
            this.baseUrl = baseUrl;
            this.apiKey = apiKey;
            this.model = model;
        }
    }
}
