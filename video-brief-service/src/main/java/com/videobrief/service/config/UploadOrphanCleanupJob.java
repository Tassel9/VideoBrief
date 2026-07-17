package com.videobrief.service.config;

import com.videobrief.service.mapper.FileObjectMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.redisson.api.RLock;
import org.redisson.api.RedissonClient;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;

@Component
@ConditionalOnProperty(prefix = "videobrief.upload", name = "cleanup-enabled", havingValue = "true")
@RequiredArgsConstructor
@Slf4j
public class UploadOrphanCleanupJob {
    private static final Pattern LOCAL_TEMP = Pattern.compile("^upload-[A-Za-z0-9_-]+\\.part$");
    private static final Pattern FINAL_OBJECT = Pattern.compile(
            "^videos/([0-9a-f]{2})/([0-9a-f]{32})(?:\\.[A-Za-z0-9]+)?$");
    private static final String STAGING_PREFIX = "staging/uploads/";
    private static final String FINAL_PREFIX = "videos/";

    private final MinioService minioService;
    private final FileObjectMapper fileObjectMapper;
    private final RedissonClient redissonClient;
    private final UploadStorageProperties properties;

    @Scheduled(fixedDelayString = "#{${videobrief.upload.orphan-scan-interval-minutes:60} * 60000}")
    public void cleanupOrphans() {
        Instant cutoff = Instant.now().minus(properties.getOrphanMinAgeHours(), ChronoUnit.HOURS);
        cleanupLocal(cutoff);
        cleanupStaging(cutoff);
        cleanupFinal(cutoff);
    }

    private void cleanupLocal(Instant cutoff) {
        Path root = Path.of(properties.getTempDir()).toAbsolutePath().normalize();
        try {
            Files.createDirectories(root);
            try (Stream<Path> entries = Files.list(root)) {
                entries.filter(path -> path.getParent().equals(root))
                        .filter(path -> !Files.isSymbolicLink(path))
                        .filter(path -> Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS))
                        .filter(path -> LOCAL_TEMP.matcher(path.getFileName().toString()).matches())
                        .filter(path -> olderThan(path, cutoff))
                        .forEach(this::deleteLocal);
            }
        } catch (Exception e) {
            log.warn("Local upload orphan scan failed", e);
        }
    }

    private void cleanupStaging(Instant cutoff) {
        try {
            for (MinioService.StoredObject object : minioService.list(
                    STAGING_PREFIX, properties.getCleanupBatchSize())) {
                if (object.lastModified().isBefore(cutoff)) {
                    try {
                        minioService.deleteStrict(object.objectKey());
                    } catch (Exception e) {
                        log.warn("MinIO staging orphan cleanup failed: object={}", object.objectKey(), e);
                    }
                }
            }
        } catch (Exception e) {
            log.warn("MinIO staging orphan scan failed", e);
        }
    }

    private void cleanupFinal(Instant cutoff) {
        try {
            for (MinioService.StoredObject object : minioService.list(
                    FINAL_PREFIX, properties.getCleanupBatchSize())) {
                if (!object.lastModified().isBefore(cutoff)) continue;
                Matcher match = FINAL_OBJECT.matcher(object.objectKey());
                if (!match.matches()) continue;
                String md5 = match.group(2);
                if (!md5.startsWith(match.group(1))) continue;
                cleanupFinalObject(object.objectKey(), md5);
            }
        } catch (Exception e) {
            log.warn("MinIO final orphan scan failed", e);
        }
    }

    private void cleanupFinalObject(String objectKey, String md5) {
        RLock lock = redissonClient.getLock("video:lock:" + md5);
        boolean acquired = false;
        try {
            acquired = lock.tryLock(0, TimeUnit.SECONDS);
            if (!acquired) return;
            if (fileObjectMapper.selectByMd5(md5) == null) {
                minioService.deleteStrict(objectKey);
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } catch (Exception e) {
            log.warn("MinIO final orphan cleanup failed: object={}", objectKey, e);
        } finally {
            if (acquired && lock.isHeldByCurrentThread()) lock.unlock();
        }
    }

    private boolean olderThan(Path path, Instant cutoff) {
        try {
            return Files.getLastModifiedTime(path, LinkOption.NOFOLLOW_LINKS).toInstant().isBefore(cutoff);
        } catch (Exception e) {
            return false;
        }
    }

    private void deleteLocal(Path path) {
        try {
            Files.deleteIfExists(path);
        } catch (Exception e) {
            log.warn("Local upload orphan cleanup failed: file={}", path.getFileName(), e);
        }
    }
}
