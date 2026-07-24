package com.videobrief.service;

import com.videobrief.common.exception.AdmissionException;
import com.videobrief.service.config.AdmissionProperties;
import com.videobrief.service.config.RedisTokenBucket;
import com.videobrief.service.mapper.AgentRunMapper;
import io.micrometer.core.instrument.MeterRegistry;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory;
import org.springframework.data.redis.connection.lettuce.LettuceClientConfiguration;
import org.springframework.data.redis.connection.RedisStandaloneConfiguration;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.utility.DockerImageName;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.mock;

class RedisFailureAdmissionIntegrationTest {
    @Test
    @SuppressWarnings("unchecked")
    void failsClosedAfterRealRedisContainerStops() {
        GenericContainer<?> redis = new GenericContainer<>(DockerImageName.parse("redis:7.4.7-alpine"))
                .withExposedPorts(6379);
        redis.start();
        RedisStandaloneConfiguration standalone = new RedisStandaloneConfiguration(
                redis.getHost(), redis.getMappedPort(6379));
        LettuceClientConfiguration client = LettuceClientConfiguration.builder()
                .commandTimeout(java.time.Duration.ofSeconds(1)).build();
        LettuceConnectionFactory connectionFactory = new LettuceConnectionFactory(standalone, client);
        connectionFactory.afterPropertiesSet();
        connectionFactory.start();
        try {
            RedisTokenBucket bucket = new RedisTokenBucket(new StringRedisTemplate(connectionFactory));
            assertTrue(bucket.tryAcquire("test", "healthy", 2, 1).allowed());
            redis.stop();
            AdmissionProperties properties = new AdmissionProperties();
            properties.setMode("enforced");
            properties.setSamplerEnabled(false);
            ObjectProvider<MeterRegistry> provider = mock(ObjectProvider.class);
            AnalysisPressureState state = new AnalysisPressureState(provider);
            AnalysisAdmissionService service = new AnalysisAdmissionService(properties, bucket,
                    mock(AgentRunMapper.class), state, provider);

            AdmissionException error = assertThrows(AdmissionException.class, () -> service.check(7L));
            assertEquals(503, error.getHttpStatus());
            assertEquals("ADMISSION_UNAVAILABLE", error.getReason());
        } finally {
            connectionFactory.destroy();
            if (redis.isRunning()) redis.stop();
        }
    }
}
