package com.videobrief.api.config;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.common.R;
import com.videobrief.service.config.UploadStorageProperties;
import jakarta.annotation.PreDestroy;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import lombok.RequiredArgsConstructor;
import org.springframework.data.redis.RedisConnectionFailureException;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

@Component
@RequiredArgsConstructor
public class UploadReservationFilter extends OncePerRequestFilter {
    private static final String LEASES = "videobrief:upload:reservations";
    private static final String BYTES = "videobrief:upload:reservation-bytes";
    private static final DefaultRedisScript<Long> ACQUIRE = new DefaultRedisScript<>("""
            local now = redis.call('TIME')
            local nowMs = now[1] * 1000 + math.floor(now[2] / 1000)
            local expired = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', nowMs)
            for _, id in ipairs(expired) do redis.call('HDEL', KEYS[2], id) end
            if #expired > 0 then redis.call('ZREM', KEYS[1], unpack(expired)) end
            if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then return 0 end
            local total = 0
            for _, value in ipairs(redis.call('HVALS', KEYS[2])) do total = total + tonumber(value) end
            if total + tonumber(ARGV[2]) > tonumber(ARGV[4]) then return -1 end
            redis.call('ZADD', KEYS[1], nowMs + tonumber(ARGV[5]), ARGV[1])
            redis.call('HSET', KEYS[2], ARGV[1], ARGV[2])
            return 1
            """, Long.class);
    private static final DefaultRedisScript<Long> RENEW = new DefaultRedisScript<>("""
            if redis.call('ZSCORE', KEYS[1], ARGV[1]) == false then return 0 end
            local now = redis.call('TIME')
            local nowMs = now[1] * 1000 + math.floor(now[2] / 1000)
            redis.call('ZADD', KEYS[1], nowMs + tonumber(ARGV[2]), ARGV[1])
            return 1
            """, Long.class);
    private static final DefaultRedisScript<Long> RELEASE = new DefaultRedisScript<>("""
            redis.call('ZREM', KEYS[1], ARGV[1])
            redis.call('HDEL', KEYS[2], ARGV[1])
            return 1
            """, Long.class);

    private final StringRedisTemplate redisTemplate;
    private final UploadStorageProperties properties;
    private final ObjectMapper objectMapper;
    private final ScheduledExecutorService scheduler = Executors.newScheduledThreadPool(1, runnable -> {
        Thread thread = new Thread(runnable, "upload-reservation-heartbeat");
        thread.setDaemon(true);
        return thread;
    });

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        return !"POST".equalsIgnoreCase(request.getMethod())
                || !"/api/videos/upload".equals(request.getRequestURI());
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                    FilterChain filterChain) throws ServletException, IOException {
        long length = request.getContentLengthLong();
        if (length < 0) {
            fail(response, 411, "上传请求必须提供 Content-Length");
            return;
        }
        long maximumRequest = properties.getMaxFileSize() + 2L * 1024 * 1024;
        if (length > maximumRequest) {
            fail(response, 400, "上传请求超过最大限制");
            return;
        }
        try {
            Path root = Path.of(properties.getTempDir()).toAbsolutePath().normalize();
            Files.createDirectories(root);
            long required = Math.addExact(Math.multiplyExact(length, 2L), properties.getTempReserve());
            if (Files.getFileStore(root).getUsableSpace() < required) {
                fail(response, 507, "上传临时空间不足");
                return;
            }
        } catch (ArithmeticException e) {
            fail(response, 507, "上传临时空间不足");
            return;
        }

        String requestId = UUID.randomUUID().toString();
        long leaseMs = properties.getReservationLeaseSeconds() * 1000L;
        Long acquired;
        try {
            acquired = redisTemplate.execute(ACQUIRE, List.of(LEASES, BYTES), requestId,
                    Long.toString(length), Integer.toString(properties.getMaxConcurrent()),
                    Long.toString(properties.getTempCapacity()), Long.toString(leaseMs));
        } catch (Exception e) {
            fail(response, 503, "上传容量协调服务不可用");
            return;
        }
        if (acquired == null || acquired == 0) {
            fail(response, 429, "当前上传任务过多，请稍后重试");
            return;
        }
        if (acquired < 0) {
            fail(response, 507, "上传临时空间配额不足");
            return;
        }

        long interval = Math.max(1, properties.getReservationLeaseSeconds() / 3);
        ScheduledFuture<?> heartbeat = scheduler.scheduleWithFixedDelay(() -> {
            try {
                redisTemplate.execute(RENEW, List.of(LEASES), requestId, Long.toString(leaseMs));
            } catch (Exception ignored) {
                // The request will fail naturally if downstream dependencies become unavailable.
            }
        }, interval, interval, TimeUnit.SECONDS);
        try {
            filterChain.doFilter(request, response);
        } finally {
            heartbeat.cancel(true);
            try { redisTemplate.execute(RELEASE, List.of(LEASES, BYTES), requestId); }
            catch (Exception ignored) { }
        }
    }

    private void fail(HttpServletResponse response, int status, String message) throws IOException {
        response.setStatus(status);
        response.setCharacterEncoding("UTF-8");
        response.setContentType(MediaType.APPLICATION_JSON_VALUE);
        objectMapper.writeValue(response.getWriter(), R.fail(status, message));
    }

    @PreDestroy
    void shutdown() {
        scheduler.shutdownNow();
    }
}
