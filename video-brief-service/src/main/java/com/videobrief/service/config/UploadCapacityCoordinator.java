package com.videobrief.service.config;

import jakarta.annotation.PreDestroy;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

@Component
public class UploadCapacityCoordinator {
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
    private final ScheduledExecutorService scheduler = Executors.newScheduledThreadPool(1, runnable -> {
        Thread thread = new Thread(runnable, "upload-capacity-heartbeat");
        thread.setDaemon(true);
        return thread;
    });

    public UploadCapacityCoordinator(StringRedisTemplate redisTemplate, UploadStorageProperties properties) {
        this.redisTemplate = redisTemplate;
        this.properties = properties;
    }

    public Reservation acquire(long reservationBytes, long requiredDiskBytes) {
        if (reservationBytes < 0 || requiredDiskBytes < 0) {
            return rejected(Outcome.INSUFFICIENT_CAPACITY);
        }
        try {
            Path root = Path.of(properties.getTempDir()).toAbsolutePath().normalize();
            Files.createDirectories(root);
            long required = Math.addExact(requiredDiskBytes, properties.getTempReserve());
            if (Files.getFileStore(root).getUsableSpace() < required) {
                return rejected(Outcome.INSUFFICIENT_DISK);
            }
        } catch (ArithmeticException e) {
            return rejected(Outcome.INSUFFICIENT_DISK);
        } catch (Exception e) {
            return rejected(Outcome.UNAVAILABLE);
        }

        String reservationId = UUID.randomUUID().toString();
        long leaseMs = properties.getReservationLeaseSeconds() * 1000L;
        Long acquired;
        try {
            acquired = redisTemplate.execute(ACQUIRE, List.of(LEASES, BYTES), reservationId,
                    Long.toString(reservationBytes), Integer.toString(properties.getMaxConcurrent()),
                    Long.toString(properties.getTempCapacity()), Long.toString(leaseMs));
        } catch (Exception e) {
            return rejected(Outcome.UNAVAILABLE);
        }
        if (acquired == null || acquired == 0) {
            return rejected(Outcome.TOO_MANY);
        }
        if (acquired < 0) {
            return rejected(Outcome.INSUFFICIENT_CAPACITY);
        }

        long interval = Math.max(1, properties.getReservationLeaseSeconds() / 3);
        ScheduledFuture<?> heartbeat = scheduler.scheduleWithFixedDelay(() -> {
            try {
                redisTemplate.execute(RENEW, List.of(LEASES), reservationId, Long.toString(leaseMs));
            } catch (Exception ignored) {
                // Expiry provides the final safety net if Redis is unavailable during release.
            }
        }, interval, interval, TimeUnit.SECONDS);
        return new Reservation(Outcome.ACQUIRED, reservationId, heartbeat);
    }

    @PreDestroy
    public void shutdown() {
        scheduler.shutdownNow();
    }

    public enum Outcome {
        ACQUIRED, TOO_MANY, INSUFFICIENT_CAPACITY, INSUFFICIENT_DISK, UNAVAILABLE
    }

    public final class Reservation implements AutoCloseable {
        private final Outcome outcome;
        private final String reservationId;
        private final ScheduledFuture<?> heartbeat;
        private final AtomicBoolean closed = new AtomicBoolean();

        private Reservation(Outcome outcome, String reservationId, ScheduledFuture<?> heartbeat) {
            this.outcome = outcome;
            this.reservationId = reservationId;
            this.heartbeat = heartbeat;
        }

        public Outcome outcome() {
            return outcome;
        }

        public boolean acquired() {
            return outcome == Outcome.ACQUIRED;
        }

        @Override
        public void close() {
            if (!acquired() || !closed.compareAndSet(false, true)) return;
            heartbeat.cancel(true);
            try {
                redisTemplate.execute(RELEASE, List.of(LEASES, BYTES), reservationId);
            } catch (Exception ignored) {
                // The lease expires automatically.
            }
        }
    }

    private Reservation rejected(Outcome outcome) {
        return new Reservation(outcome, null, null);
    }
}
