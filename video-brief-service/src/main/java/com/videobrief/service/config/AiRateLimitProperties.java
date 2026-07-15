package com.videobrief.service.config;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

@Data
@Component
@ConfigurationProperties(prefix = "videobrief.ai-rate-limit")
public class AiRateLimitProperties {
    private int chatCapacity = 20;
    private double chatRefillPerSecond = 2.0;
    private int visionCapacity = 10;
    private double visionRefillPerSecond = 1.0;
    private int transcriptionCapacity = 5;
    private double transcriptionRefillPerSecond = 0.5;
    private int maxAttempts = 4;
    private long baseDelayMs = 1_000;
    private long maxDelayMs = 30_000;
}
