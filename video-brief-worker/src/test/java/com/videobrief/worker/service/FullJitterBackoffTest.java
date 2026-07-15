package com.videobrief.worker.service;

import com.videobrief.service.config.AiRateLimitProperties;
import org.junit.jupiter.api.Test;

import java.util.Random;

import static org.junit.jupiter.api.Assertions.*;

class FullJitterBackoffTest {
    @Test
    void usesRetryAfterAndCapsExponentialDelay() {
        AiRateLimitProperties properties = new AiRateLimitProperties();
        properties.setBaseDelayMs(1_000);
        properties.setMaxDelayMs(30_000);
        FullJitterBackoff policy = new FullJitterBackoff(properties);

        assertEquals(7_000, policy.delayMs(3, 7_000L, new Random(1)));
        assertEquals(30_000, policy.delayMs(3, 60_000L, new Random(1)));
        long delay = policy.delayMs(4, null, new Random(7));
        assertTrue(delay >= 0 && delay <= 16_000);
    }
}
