package com.videobrief.service.config;

import com.videobrief.model.entity.UploadSession;
import com.videobrief.service.mapper.UploadSessionMapper;
import jakarta.annotation.PreDestroy;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Comparator;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;
import java.util.stream.Stream;

@Component
@ConditionalOnProperty(prefix = "videobrief.upload", name = "cleanup-enabled", havingValue = "true")
@Slf4j
@RequiredArgsConstructor
public class UploadCleanupJob {
    private final UploadSessionMapper sessionMapper;
    private final StringRedisTemplate redisTemplate;
    private final UploadStorageProperties properties;
    private final ScheduledExecutorService heartbeat = Executors.newSingleThreadScheduledExecutor(runnable -> {
        Thread thread = new Thread(runnable, "upload-cleanup-heartbeat");
        thread.setDaemon(true);
        return thread;
    });

    @Scheduled(fixedDelayString = "#{${videobrief.upload.cleanup-scan-interval-seconds:60} * 1000}")
    public void cleanupExpiredSessions() {
        int batch = Math.min(100, Math.max(1, properties.getCleanupBatchSize()));
        while (true) {
            List<UploadSession> candidates = sessionMapper.selectCleanupCandidates(
                    properties.getCleanupHours(), batch);
            if (candidates.isEmpty()) return;
            int claimed = 0;
            for (UploadSession candidate : candidates) {
                if (sessionMapper.claimCleanup(candidate.getId(), candidate.getVersion(),
                        properties.getCleanupHours(), properties.getCleanupLeaseSeconds()) != 1) continue;
                claimed++;
                cleanup(candidate, candidate.getVersion() + 1);
            }
            if (claimed == 0 || candidates.size() < batch) return;
        }
    }

    private void cleanup(UploadSession session, int claimedVersion) {
        long interval = Math.max(1, properties.getCleanupLeaseSeconds() / 3);
        ScheduledFuture<?> renewal = heartbeat.scheduleWithFixedDelay(() ->
                        sessionMapper.renewCleanup(session.getId(), claimedVersion,
                                properties.getCleanupLeaseSeconds()),
                interval, interval, TimeUnit.SECONDS);
        try {
            redisTemplate.delete("upload:chunk:" + session.getUploadId());
            redisTemplate.delete("upload:info:" + session.getUploadId());
            Path root = Path.of(properties.getTempDir()).toAbsolutePath().normalize();
            deleteInside(root, root.resolve(session.getUploadId()));
            deleteInside(root, root.resolve("merge").resolve(session.getUploadId() + ".mp4"));
            if (sessionMapper.finishCleanup(session.getId(), claimedVersion) != 1) {
                log.warn("Upload cleanup completion lost lease: uploadId={}", session.getUploadId());
            }
        } catch (Exception e) {
            int attempts = session.getCleanupAttemptCount() == null ? 0 : session.getCleanupAttemptCount();
            long ceiling = Math.min(properties.getCleanupRetryMaxSeconds(),
                    (long) properties.getCleanupRetryBaseSeconds() << Math.min(20, attempts));
            int delay = (int) ThreadLocalRandom.current().nextLong(Math.max(1, ceiling) + 1);
            String error = e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
            error = error.substring(0, Math.min(1000, error.length()));
            sessionMapper.failCleanup(session.getId(), claimedVersion, delay, error);
            log.warn("Upload cleanup failed: uploadId={}", session.getUploadId(), e);
        } finally {
            renewal.cancel(true);
        }
    }

    private void deleteInside(Path root, Path candidate) throws Exception {
        Path normalized = candidate.toAbsolutePath().normalize();
        if (!normalized.startsWith(root) || Files.isSymbolicLink(normalized)) {
            throw new IllegalArgumentException("Refusing unsafe upload cleanup path");
        }
        if (!Files.exists(normalized)) return;
        if (Files.isDirectory(normalized)) {
            try (Stream<Path> paths = Files.walk(normalized)) {
                for (Path path : paths.sorted(Comparator.reverseOrder()).toList()) {
                    if (Files.isSymbolicLink(path)) throw new IllegalArgumentException("Refusing symbolic link cleanup");
                    Files.deleteIfExists(path);
                }
            }
        } else {
            Files.deleteIfExists(normalized);
        }
    }

    @PreDestroy
    void shutdown() {
        heartbeat.shutdownNow();
    }
}
