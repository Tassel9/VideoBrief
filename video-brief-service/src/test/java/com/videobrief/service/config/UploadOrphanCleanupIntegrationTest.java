package com.videobrief.service.config;

import com.videobrief.model.entity.FileObject;
import com.videobrief.service.mapper.FileObjectMapper;
import io.minio.MinioClient;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.redisson.Redisson;
import org.redisson.api.RedissonClient;
import org.redisson.config.Config;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.utility.DockerImageName;
import org.testcontainers.containers.wait.strategy.Wait;

import java.io.ByteArrayInputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

@Testcontainers
class UploadOrphanCleanupIntegrationTest {
    private static final String ACCESS_KEY = "videobrief_test";
    private static final String SECRET_KEY = "videobrief-test-secret";

    @Container
    static final GenericContainer<?> MINIO = new GenericContainer<>(
            DockerImageName.parse("minio/minio:RELEASE.2025-04-22T22-12-26Z"))
            .withEnv("MINIO_ROOT_USER", ACCESS_KEY)
            .withEnv("MINIO_ROOT_PASSWORD", SECRET_KEY)
            .withCommand("server", "/data")
            .withExposedPorts(9000)
            .waitingFor(Wait.forHttp("/minio/health/ready").forPort(9000));

    @Container
    static final GenericContainer<?> REDIS = new GenericContainer<>(
            DockerImageName.parse("redis:7.4.7-alpine")).withExposedPorts(6379);

    @TempDir
    Path tempRoot;

    @Test
    void removesOnlyOldTrustedLocalAndUnreferencedMinioObjects() throws Exception {
        MinioProperties minioProperties = new MinioProperties();
        minioProperties.setEndpoint("http://" + MINIO.getHost() + ":" + MINIO.getMappedPort(9000));
        minioProperties.setAccessKey(ACCESS_KEY);
        minioProperties.setSecretKey(SECRET_KEY);
        minioProperties.setBucket("videobrief-test");
        MinioClient client = MinioClient.builder().endpoint(minioProperties.getEndpoint())
                .credentials(ACCESS_KEY, SECRET_KEY).build();
        MinioService minio = new MinioService(minioProperties, client);
        minio.init();

        String orphanMd5 = "aa" + "1".repeat(30);
        String referencedMd5 = "bb" + "2".repeat(30);
        String orphanFinal = "videos/aa/" + orphanMd5 + ".mp4";
        String referencedFinal = "videos/bb/" + referencedMd5 + ".mp4";
        upload(minio, "staging/uploads/old-staging");
        List<String> pagedStaging = new ArrayList<>();
        for (int index = 0; index < 101; index++) {
            String key = "staging/uploads/paged-" + index;
            pagedStaging.add(key);
            upload(minio, key);
        }
        upload(minio, orphanFinal);
        upload(minio, referencedFinal);
        upload(minio, "videos/not-a-trusted-final-key");

        Path trusted = Files.writeString(tempRoot.resolve("upload-123.part"), "orphan");
        Path untrusted = Files.writeString(tempRoot.resolve("keep-me.tmp"), "keep");
        Path nested = Files.createDirectories(tempRoot.resolve("session-active")).resolve("0.chunk");
        Files.writeString(nested, "chunk");

        FileObjectMapper files = mock(FileObjectMapper.class);
        FileObject referenced = new FileObject();
        referenced.setFileMd5(referencedMd5);
        when(files.selectByMd5(referencedMd5)).thenReturn(referenced);
        when(files.selectByMd5(orphanMd5)).thenReturn(null);

        Config redisConfig = new Config();
        redisConfig.useSingleServer().setAddress(
                "redis://" + REDIS.getHost() + ":" + REDIS.getMappedPort(6379));
        RedissonClient redisson = Redisson.create(redisConfig);
        try {
            UploadStorageProperties properties = new UploadStorageProperties();
            properties.setTempDir(tempRoot.toString());
            properties.setOrphanMinAgeHours(0);
            properties.setCleanupBatchSize(100);
            new UploadOrphanCleanupJob(minio, files, redisson, properties).cleanupOrphans();
        } finally {
            redisson.shutdown();
        }

        assertFalse(Files.exists(trusted));
        assertTrue(Files.exists(untrusted));
        assertTrue(Files.exists(nested));
        assertFalse(minio.exists("staging/uploads/old-staging"));
        assertTrue(pagedStaging.stream().noneMatch(minio::exists));
        assertFalse(minio.exists(orphanFinal));
        assertTrue(minio.exists(referencedFinal));
        assertTrue(minio.exists("videos/not-a-trusted-final-key"));
    }

    @Test
    void sameMd5RedisLockSerializesConcurrentCommitSections() throws Exception {
        Config redisConfig = new Config();
        redisConfig.useSingleServer().setAddress(
                "redis://" + REDIS.getHost() + ":" + REDIS.getMappedPort(6379));
        RedissonClient redisson = Redisson.create(redisConfig);
        var executor = Executors.newFixedThreadPool(2);
        CyclicBarrier start = new CyclicBarrier(2);
        AtomicInteger active = new AtomicInteger();
        AtomicInteger maximum = new AtomicInteger();
        try {
            var work = (java.util.concurrent.Callable<Void>) () -> {
                start.await(5, TimeUnit.SECONDS);
                var lock = redisson.getLock("video:lock:" + "cc" + "3".repeat(30));
                assertTrue(lock.tryLock(5, TimeUnit.SECONDS));
                try {
                    maximum.accumulateAndGet(active.incrementAndGet(), Math::max);
                    Thread.sleep(200);
                } finally {
                    active.decrementAndGet();
                    lock.unlock();
                }
                return null;
            };
            var first = executor.submit(work);
            var second = executor.submit(work);
            first.get(10, TimeUnit.SECONDS);
            second.get(10, TimeUnit.SECONDS);
        } finally {
            executor.shutdownNow();
            redisson.shutdown();
        }

        assertEquals(1, maximum.get());
    }

    private void upload(MinioService minio, String key) {
        byte[] body = "object".getBytes();
        minio.upload(key, new ByteArrayInputStream(body), body.length, "application/octet-stream");
    }
}
