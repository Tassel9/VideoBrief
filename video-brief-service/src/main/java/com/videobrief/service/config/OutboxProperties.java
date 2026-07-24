package com.videobrief.service.config;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

@Data
@Component
@ConfigurationProperties(prefix = "videobrief.outbox")
public class OutboxProperties {
    private int batchSize = 20;
    private int expiredPerBatch = 5;
    private int publisherThreads = 4;
    private int publisherQueueCapacity = 16;
    private long pollIntervalMs = 250;
    private int leaseSeconds = 90;
    private int confirmTimeoutSeconds = 10;
    private int retryBaseSeconds = 1;
    private int retryMaxSeconds = 600;
    private int alertAttempts = 10;
    private int publishedRetentionDays = 7;
    private int compensationStaleSeconds = 60;
    private int compensationIntervalSeconds = 30;
}
