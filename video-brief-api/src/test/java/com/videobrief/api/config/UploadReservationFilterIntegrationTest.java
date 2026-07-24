package com.videobrief.api.config;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.service.config.UploadStorageProperties;
import com.videobrief.service.config.UploadCapacityCoordinator;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.utility.DockerImageName;

import java.nio.file.Path;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.*;

@Testcontainers
class UploadReservationFilterIntegrationTest {
    @Container
    static final GenericContainer<?> REDIS = new GenericContainer<>(
            DockerImageName.parse("redis:7.4.7-alpine")).withExposedPorts(6379);

    @TempDir
    Path tempRoot;
    private LettuceConnectionFactory connectionFactory;
    private StringRedisTemplate redis;
    private UploadReservationFilter filter;
    private UploadCapacityCoordinator coordinator;
    private UploadStorageProperties properties;

    @BeforeEach
    void setUp() {
        connectionFactory = new LettuceConnectionFactory(REDIS.getHost(), REDIS.getMappedPort(6379));
        connectionFactory.afterPropertiesSet();
        connectionFactory.start();
        redis = new StringRedisTemplate(connectionFactory);
        try (var connection = connectionFactory.getConnection()) {
            connection.serverCommands().flushDb();
        }
        properties = new UploadStorageProperties();
        properties.setTempDir(tempRoot.toString());
        properties.setMaxConcurrent(1);
        properties.setTempCapacity(1024 * 1024);
        properties.setTempReserve(0);
        properties.setReservationLeaseSeconds(1);
        coordinator = new UploadCapacityCoordinator(redis, properties);
        filter = new UploadReservationFilter(properties, new ObjectMapper(), coordinator);
    }

    @AfterEach
    void tearDown() {
        if (coordinator != null) coordinator.shutdown();
        if (connectionFactory != null) connectionFactory.destroy();
    }

    @Test
    void reservationIsAtomicHeartbeatedReleasedAndExpiredCrashIsReclaimed() throws Exception {
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        AtomicReference<Throwable> firstFailure = new AtomicReference<>();
        Thread first = new Thread(() -> {
            try {
                filter.doFilter(request(), new MockHttpServletResponse(), (request, response) -> {
                    entered.countDown();
                    try {
                        release.await(5, TimeUnit.SECONDS);
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                    }
                });
            } catch (Throwable error) {
                firstFailure.set(error);
            }
        });
        first.start();
        assertTrue(entered.await(5, TimeUnit.SECONDS));

        MockHttpServletResponse concurrent = new MockHttpServletResponse();
        filter.doFilter(request(), concurrent, (request, response) -> fail("concurrent request entered chain"));
        assertEquals(429, concurrent.getStatus());

        Thread.sleep(1_250);
        MockHttpServletResponse heartbeatProtected = new MockHttpServletResponse();
        filter.doFilter(request(), heartbeatProtected,
                (request, response) -> fail("heartbeated reservation expired"));
        assertEquals(429, heartbeatProtected.getStatus());

        release.countDown();
        first.join(5_000);
        assertNull(firstFailure.get());

        AtomicBoolean passed = new AtomicBoolean();
        filter.doFilter(request(), new MockHttpServletResponse(),
                (request, response) -> passed.set(true));
        assertTrue(passed.get());

        redis.opsForZSet().add("videobrief:upload:reservations", "crashed",
                System.currentTimeMillis() - 1_000);
        redis.opsForHash().put("videobrief:upload:reservation-bytes", "crashed", "128");
        AtomicBoolean reclaimed = new AtomicBoolean();
        filter.doFilter(request(), new MockHttpServletResponse(),
                (request, response) -> reclaimed.set(true));
        assertTrue(reclaimed.get());
        assertFalse(Boolean.TRUE.equals(redis.opsForHash().hasKey(
                "videobrief:upload:reservation-bytes", "crashed")));
    }

    @Test
    void rejectsInsufficientOrOverflowingTemporarySpaceBeforeRedisReservation() throws Exception {
        properties.setTempReserve(Long.MAX_VALUE);
        MockHttpServletResponse response = new MockHttpServletResponse();

        filter.doFilter(request(), response, (request, downstream) ->
                fail("request with impossible temporary-space requirement entered chain"));

        assertEquals(507, response.getStatus());
        assertEquals(0, redis.opsForZSet().size("videobrief:upload:reservations"));
    }

    private MockHttpServletRequest request() {
        MockHttpServletRequest request = new MockHttpServletRequest("POST", "/api/videos/upload");
        request.setContent(new byte[128]);
        request.setContentType("multipart/form-data; boundary=test");
        return request;
    }
}
