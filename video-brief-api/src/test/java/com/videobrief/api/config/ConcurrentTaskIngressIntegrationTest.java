package com.videobrief.api.config;

import com.videobrief.api.VideoBriefApiApplication;
import com.videobrief.model.dto.AnalysisCreateDTO;
import com.videobrief.model.vo.AnalysisCreateVO;
import com.videobrief.service.AgentAnalysisService;
import com.videobrief.service.AnalysisPressureState;
import com.videobrief.service.config.AdmissionProperties;
import com.videobrief.common.exception.AdmissionException;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.data.redis.connection.RedisConnectionFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.MySQLContainer;
import org.testcontainers.utility.DockerImageName;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.net.Socket;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assertions.assertThrows;

@SpringBootTest(classes = VideoBriefApiApplication.class, properties = {
        "videobrief.admission.mode=enforced",
        "videobrief.admission.sampler-enabled=false",
        "videobrief.admission.global-capacity=1000",
        "videobrief.admission.global-refill-per-second=1000",
        "videobrief.admission.user-capacity=1000",
        "videobrief.admission.user-refill-per-minute=1000",
        "videobrief.admission.max-non-terminal-per-user=1000",
        "videobrief.upload.cleanup-enabled=false",
        "management.endpoints.enabled-by-default=false"
})
class ConcurrentTaskIngressIntegrationTest {
    static final MySQLContainer<?> MYSQL = new MySQLContainer<>("mysql:8.0.43")
            .withDatabaseName("videobrief").withUsername("test").withPassword("test");
    static final GenericContainer<?> REDIS = new GenericContainer<>(
            DockerImageName.parse("redis:7.4.7-alpine"))
            .withCommand("redis-server", "--requirepass", "test-redis-password")
            .withExposedPorts(6379);

    static {
        MYSQL.start();
        REDIS.start();
        awaitRedisPort();
    }

    @DynamicPropertySource
    static void properties(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", MYSQL::getJdbcUrl);
        registry.add("spring.datasource.username", MYSQL::getUsername);
        registry.add("spring.datasource.password", MYSQL::getPassword);
        registry.add("spring.data.redis.host", REDIS::getHost);
        registry.add("spring.data.redis.port", () -> REDIS.getMappedPort(6379));
        registry.add("spring.data.redis.password", () -> "test-redis-password");
    }

    private static void awaitRedisPort() {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
        while (System.nanoTime() < deadline) {
            try (Socket ignored = new Socket(REDIS.getHost(), REDIS.getMappedPort(6379))) {
                return;
            } catch (Exception ignored) {
                try {
                    Thread.sleep(100);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    throw new IllegalStateException(e);
                }
            }
        }
        throw new IllegalStateException("Redis test container port did not become reachable");
    }

    @Autowired AgentAnalysisService service;
    @Autowired JdbcTemplate jdbc;
    @Autowired RedisConnectionFactory redisConnectionFactory;
    @Autowired AnalysisPressureState pressureState;
    @Autowired AdmissionProperties admissionProperties;

    @BeforeEach
    void seed() {
        jdbc.update("DELETE FROM message_outbox");
        jdbc.update("DELETE FROM agent_run");
        jdbc.update("DELETE FROM video_analysis_task");
        jdbc.update("DELETE FROM user_video");
        jdbc.update("DELETE FROM file_object");
        jdbc.update("DELETE FROM tb_user");
        jdbc.update("INSERT INTO tb_user(id,phone,password) VALUES (1,'13800000001','x'),(2,'13800000002','x')");
        jdbc.update("""
                INSERT INTO file_object(id,file_md5,file_name,file_size,content_type,object_key,bucket)
                VALUES (10,?, 'concurrent.mp4',1024,'video/mp4','videos/concurrent.mp4','videobrief')
                """, "a".repeat(32));
        jdbc.update("INSERT INTO user_video(id,user_id,file_id,video_title) VALUES (20,1,10,'one'),(21,2,10,'two')");
        jdbc.update("""
                INSERT INTO video_analysis_task(id,file_id,user_video_id,status,current_step,progress,retry_count,
                    pipeline_version,quality_status,context_version,version)
                VALUES (30,10,20,'SUCCESS','DONE',100,0,'v2','PASS','ctx-v1',0)
                """);
        try (var connection = redisConnectionFactory.getConnection()) {
            connection.serverCommands().flushDb();
        }
        pressureState.update(AnalysisPressureState.Snapshot.now(0, 0, 0, 0, true));
        admissionProperties.setUserCapacity(1000);
        admissionProperties.setUserRefillPerMinute(1000);
        admissionProperties.setMaxNonTerminalPerUser(1000);
    }

    @Test
    void twoHundredConcurrentIdenticalRequestsCreateOneRunAndOneEvent() throws Exception {
        List<AnalysisCreateVO> results = concurrent(200, index ->
                service.createAnalysis(1L, 20L, new AnalysisCreateDTO(), null));

        assertEquals(1, results.stream().map(AnalysisCreateVO::getRunId).collect(java.util.stream.Collectors.toSet()).size());
        assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM agent_run", Integer.class));
        assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM message_outbox", Integer.class));
        assertTrue(results.stream().filter(result -> !Boolean.TRUE.equals(result.getReused())).count() <= 1);
    }

    @Test
    void twoUsersConcurrentlyReuseOneGlobalDefaultRun() throws Exception {
        List<AnalysisCreateVO> results = concurrent(2, index -> index == 0
                ? service.createAnalysis(1L, 20L, new AnalysisCreateDTO(), null)
                : service.createAnalysis(2L, 21L, new AnalysisCreateDTO(), null));

        assertEquals(1, new HashSet<>(results.stream().map(AnalysisCreateVO::getRunId).toList()).size());
        assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM agent_run", Integer.class));
    }

    @Test
    void forceIdempotencyKeyReusesSameKeyAndSeparatesDifferentKeys() {
        AnalysisCreateDTO force = new AnalysisCreateDTO();
        force.setForce(true);
        AnalysisCreateVO first = service.createAnalysis(1L, 20L, force, "force-key-0001");
        AnalysisCreateVO reused = service.createAnalysis(1L, 20L, force, "force-key-0001");
        AnalysisCreateVO isolated = service.createAnalysis(1L, 20L, force, "force-key-0002");

        assertEquals(first.getRunId(), reused.getRunId());
        assertTrue(Boolean.TRUE.equals(reused.getReused()));
        assertTrue(!first.getRunId().equals(isolated.getRunId()));
        assertEquals(2, jdbc.queryForObject("SELECT COUNT(*) FROM agent_run", Integer.class));
    }

    @Test
    void backpressure503CreatesNeitherRunNorOutbox() {
        pressureState.update(AnalysisPressureState.Snapshot.now(200, 0, 0, 0, true));

        AdmissionException error = assertThrows(AdmissionException.class,
                () -> service.createAnalysis(1L, 20L, new AnalysisCreateDTO(), null));

        assertEquals(503, error.getHttpStatus());
        assertEquals("SYSTEM_BACKLOG", error.getReason());
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM agent_run", Integer.class));
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM message_outbox", Integer.class));
    }

    @Test
    void activeRunLimit429CreatesNeitherRunNorOutbox() {
        admissionProperties.setMaxNonTerminalPerUser(0);

        AdmissionException error = assertThrows(AdmissionException.class,
                () -> service.createAnalysis(1L, 20L, new AnalysisCreateDTO(), null));

        assertEquals(429, error.getHttpStatus());
        assertEquals("USER_ACTIVE_LIMIT", error.getReason());
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM agent_run", Integer.class));
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM message_outbox", Integer.class));
    }

    private <T> List<T> concurrent(int count, ThrowingFunction<Integer, T> action) throws Exception {
        var executor = Executors.newFixedThreadPool(Math.min(count, 64));
        CountDownLatch start = new CountDownLatch(1);
        try {
            var futures = new ArrayList<java.util.concurrent.Future<T>>();
            for (int i = 0; i < count; i++) {
                int index = i;
                futures.add(executor.submit(() -> {
                    start.await(5, TimeUnit.SECONDS);
                    return action.apply(index);
                }));
            }
            start.countDown();
            List<T> results = new ArrayList<>();
            for (var future : futures) results.add(future.get(20, TimeUnit.SECONDS));
            return results;
        } finally {
            executor.shutdownNow();
        }
    }

    @FunctionalInterface
    private interface ThrowingFunction<T, R> {
        R apply(T value) throws Exception;
    }
}
