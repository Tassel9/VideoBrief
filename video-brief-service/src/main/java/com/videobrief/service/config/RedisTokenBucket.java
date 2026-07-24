package com.videobrief.service.config;

import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;

import java.util.List;

@Component
@Slf4j
@RequiredArgsConstructor
public class RedisTokenBucket {
    private final StringRedisTemplate redisTemplate;

    private static final DefaultRedisScript<List> SCRIPT = new DefaultRedisScript<>("""
            local capacity = tonumber(ARGV[1])
            local refill = tonumber(ARGV[2])
            local now = tonumber(ARGV[3])
            local requested = tonumber(ARGV[4])
            local values = redis.call('HMGET', KEYS[1], 'tokens', 'lastRefillMs')
            local tokens = tonumber(values[1])
            local last = tonumber(values[2])
            if tokens == nil then tokens = capacity end
            if last == nil then last = now end
            if now > last then
              tokens = math.min(capacity, tokens + ((now - last) / 1000.0) * refill)
            end
            local allowed = 0
            local retryAfterMs = 0
            if tokens >= requested then
              tokens = tokens - requested
              allowed = 1
            else
              retryAfterMs = math.ceil(((requested - tokens) / refill) * 1000)
            end
            redis.call('HSET', KEYS[1], 'tokens', tokens, 'lastRefillMs', now)
            local ttl = math.ceil((capacity / refill) * 2000)
            redis.call('PEXPIRE', KEYS[1], ttl)
            return {allowed, math.floor(tokens * 1000), retryAfterMs}
            """, List.class);

    public TokenDecision tryAcquire(String bucketKey, int capacity, double refillPerSecond) {
        return tryAcquire("ai:rate", bucketKey, capacity, refillPerSecond);
    }

    public TokenDecision tryAcquire(String namespace, String bucketKey,
                                    int capacity, double refillPerSecond) {
        if (capacity <= 0 || refillPerSecond <= 0) {
            throw new IllegalArgumentException("Token bucket capacity and refill rate must be positive");
        }
        try {
            List<?> result = redisTemplate.execute(SCRIPT, List.of(namespace + ":" + bucketKey),
                    String.valueOf(capacity), String.valueOf(refillPerSecond),
                    String.valueOf(System.currentTimeMillis()), "1");
            if (result == null || result.size() < 3) return TokenDecision.redisUnavailable();
            boolean allowed = toLong(result.get(0)) == 1;
            double remaining = toLong(result.get(1)) / 1000.0;
            long retryAfterMs = toLong(result.get(2));
            return new TokenDecision(allowed, remaining, retryAfterMs, null);
        } catch (Exception e) {
            log.error("Redis token bucket unavailable: namespace={}, key={}", namespace, bucketKey, e);
            return TokenDecision.redisUnavailable();
        }
    }

    private long toLong(Object value) {
        return value instanceof Number n ? n.longValue() : Long.parseLong(String.valueOf(value));
    }

    public record TokenDecision(boolean allowed, double remaining, long retryAfterMs, String errorCode) {
        static TokenDecision redisUnavailable() {
            return new TokenDecision(false, 0, 1_000, "REDIS_UNAVAILABLE");
        }
    }
}
