package com.videobrief.service.config;

import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;

import java.util.List;

/**
 * Redis 固定窗口限流工具 — 使用 Lua 脚本保证原子性
 */
@Component
@Slf4j
@RequiredArgsConstructor
public class RedisRateLimiter {

    private final StringRedisTemplate stringRedisTemplate;

    private static final DefaultRedisScript<Long> LIMIT_SCRIPT;

    static {
        LIMIT_SCRIPT = new DefaultRedisScript<>();
        LIMIT_SCRIPT.setScriptText("""
                local key = KEYS[1]
                local limit = tonumber(ARGV[1])
                local window = tonumber(ARGV[2])
                local current = redis.call('INCR', key)
                if current == 1 then
                    redis.call('EXPIRE', key, window)
                end
                if current > limit then
                    return 0
                end
                return 1
                """);
        LIMIT_SCRIPT.setResultType(Long.class);
    }

    /**
     * 尝试获取许可
     *
     * @param key    限流 key
     * @param limit  窗口内最大请求数
     * @param window 窗口大小（秒）
     * @return true=通过，false=限流
     */
    public boolean tryAcquire(String key, int limit, int window) {
        try {
            Long result = stringRedisTemplate.execute(
                    LIMIT_SCRIPT, List.of(key), String.valueOf(limit), String.valueOf(window));
            return result != null && result == 1L;
        } catch (Exception e) {
            log.error("Rate limiter error: key={}", key, e);
            // Redis 不可用时保守拒绝高成本操作
            return false;
        }
    }
}
