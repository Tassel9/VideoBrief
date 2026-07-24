package com.videobrief.service.config;

import org.junit.jupiter.api.Test;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.RedisScript;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class RedisTokenBucketTest {
    @Test
    @SuppressWarnings("unchecked")
    void usesSeparateNamespaceAndParsesLuaDecision() {
        StringRedisTemplate redis = mock(StringRedisTemplate.class);
        when(redis.execute(org.mockito.ArgumentMatchers.<RedisScript<List>>any(),
                eq(List.of("analysis:user:7")), any(), any(), any(), any()))
                .thenReturn(List.of(1L, 2500L, 0L));

        RedisTokenBucket.TokenDecision decision =
                new RedisTokenBucket(redis).tryAcquire("analysis", "user:7", 3, 1.0);

        assertTrue(decision.allowed());
        assertEquals(2.5, decision.remaining());
    }

    @Test
    void returnsUnavailableOnRedisFailure() {
        StringRedisTemplate redis = mock(StringRedisTemplate.class);
        when(redis.execute(org.mockito.ArgumentMatchers.<RedisScript<List>>any(),
                org.mockito.ArgumentMatchers.<String>anyList(), any(), any(), any(), any()))
                .thenThrow(new IllegalStateException("down"));
        assertEquals("REDIS_UNAVAILABLE",
                new RedisTokenBucket(redis).tryAcquire("analysis", "global", 3, 1.0).errorCode());
    }
}
