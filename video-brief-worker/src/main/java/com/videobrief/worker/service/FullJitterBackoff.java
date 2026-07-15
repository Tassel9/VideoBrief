package com.videobrief.worker.service;

import com.videobrief.service.config.AiRateLimitProperties;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.util.random.RandomGenerator;

@Component
@RequiredArgsConstructor
public class FullJitterBackoff {
    private final AiRateLimitProperties properties;

    public long delayMs(int retryIndex, Long retryAfterMs, RandomGenerator random) {
        if (retryAfterMs != null && retryAfterMs >= 0) {
            return Math.min(properties.getMaxDelayMs(), retryAfterMs);
        }
        long exponential;
        try {
            exponential = Math.multiplyExact(properties.getBaseDelayMs(), 1L << Math.min(30, retryIndex));
        } catch (ArithmeticException e) {
            exponential = properties.getMaxDelayMs();
        }
        long cap = Math.max(1, Math.min(properties.getMaxDelayMs(), exponential));
        return random.nextLong(cap + 1);
    }
}
