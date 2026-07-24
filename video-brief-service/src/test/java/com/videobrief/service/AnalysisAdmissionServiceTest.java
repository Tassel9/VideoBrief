package com.videobrief.service;

import com.videobrief.common.exception.AdmissionException;
import com.videobrief.service.config.AdmissionProperties;
import com.videobrief.service.config.RedisTokenBucket;
import com.videobrief.service.mapper.AgentRunMapper;
import io.micrometer.core.instrument.MeterRegistry;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.ObjectProvider;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.anyDouble;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class AnalysisAdmissionServiceTest {
    private final AdmissionProperties properties = new AdmissionProperties();
    private final RedisTokenBucket tokenBucket = mock(RedisTokenBucket.class);
    private final AgentRunMapper runMapper = mock(AgentRunMapper.class);
    private AnalysisPressureState pressureState;
    private AnalysisAdmissionService service;

    @BeforeEach
    @SuppressWarnings("unchecked")
    void setUp() {
        ObjectProvider<MeterRegistry> provider = mock(ObjectProvider.class);
        pressureState = new AnalysisPressureState(provider);
        properties.setMode("enforced");
        properties.setSamplerEnabled(true);
        pressureState.update(AnalysisPressureState.Snapshot.now(0, 0, 0, 0, true));
        service = new AnalysisAdmissionService(properties, tokenBucket, runMapper, pressureState, provider);
        when(tokenBucket.tryAcquire(anyString(), anyString(), anyInt(), anyDouble()))
                .thenReturn(new RedisTokenBucket.TokenDecision(true, 1, 0, null));
    }

    @Test
    void allowsHealthyRequest() {
        assertDoesNotThrow(() -> service.check(7L));
    }

    @Test
    void rejectsUserRateLimitWith429() {
        when(tokenBucket.tryAcquire(anyString(), anyString(), anyInt(), anyDouble()))
                .thenReturn(new RedisTokenBucket.TokenDecision(true, 1, 0, null),
                        new RedisTokenBucket.TokenDecision(false, 0, 1_250, null));

        AdmissionException error = assertThrows(AdmissionException.class, () -> service.check(7L));

        assertEquals(429, error.getHttpStatus());
        assertEquals("USER_RATE_LIMIT", error.getReason());
        assertEquals(2, error.getRetryAfterSeconds());
    }

    @Test
    void rejectsNonTerminalLimitWith429() {
        when(runMapper.countNonTerminalByUserId(7L)).thenReturn(3);
        AdmissionException error = assertThrows(AdmissionException.class, () -> service.check(7L));
        assertEquals(429, error.getHttpStatus());
        assertEquals("USER_ACTIVE_LIMIT", error.getReason());
    }

    @Test
    void failsClosedWhenRedisUnavailable() {
        when(tokenBucket.tryAcquire(anyString(), anyString(), anyInt(), anyDouble()))
                .thenReturn(new RedisTokenBucket.TokenDecision(false, 0, 1000, "REDIS_UNAVAILABLE"));
        AdmissionException error = assertThrows(AdmissionException.class, () -> service.check(7L));
        assertEquals(503, error.getHttpStatus());
        assertEquals("ADMISSION_UNAVAILABLE", error.getReason());
    }

    @Test
    void rejectsStalePressureSnapshot() {
        properties.setSnapshotMaxAgeMs(1);
        pressureState.update(new AnalysisPressureState.Snapshot(
                System.currentTimeMillis() - 100, 0, 0, 0, 0, true));
        AdmissionException error = assertThrows(AdmissionException.class, () -> service.check(7L));
        assertEquals(503, error.getHttpStatus());
        assertEquals("ADMISSION_UNAVAILABLE", error.getReason());
    }

    @Test
    void shadowModeRecordsButDoesNotReject() {
        properties.setMode("shadow");
        pressureState.update(AnalysisPressureState.Snapshot.now(200, 0, 0, 0, true));
        assertDoesNotThrow(() -> service.check(7L));
    }

    @Test
    void shadowModeStillFailsClosedWhenRedisIsUnavailable() {
        properties.setMode("shadow");
        when(tokenBucket.tryAcquire(anyString(), anyString(), anyInt(), anyDouble()))
                .thenReturn(new RedisTokenBucket.TokenDecision(false, 0, 1000, "REDIS_UNAVAILABLE"));

        AdmissionException error = assertThrows(AdmissionException.class, () -> service.check(7L));

        assertEquals(503, error.getHttpStatus());
        assertEquals("ADMISSION_UNAVAILABLE", error.getReason());
    }
}
