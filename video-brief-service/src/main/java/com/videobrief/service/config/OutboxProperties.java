package com.videobrief.service.config;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

@Data
@Component
@ConfigurationProperties(prefix = "videobrief.outbox")
public class OutboxProperties {
    private int batchSize = 50;
    private long pollIntervalMs = 1000;
    private int leaseSeconds = 60;
    private int confirmTimeoutSeconds = 10;
    private int retryBaseSeconds = 1;
    private int retryMaxSeconds = 600;
    private int alertAttempts = 10;
    private int publishedRetentionDays = 7;
    private int compensationStaleSeconds = 60;
    private int compensationIntervalSeconds = 30;
}
