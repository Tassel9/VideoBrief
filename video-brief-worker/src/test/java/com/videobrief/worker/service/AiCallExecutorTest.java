package com.videobrief.worker.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.ModelInvocation;
import com.videobrief.service.config.AiRateLimitProperties;
import com.videobrief.service.config.RedisTokenBucket;
import com.videobrief.service.mapper.ModelInvocationMapper;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.web.client.HttpClientErrorException;

import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class AiCallExecutorTest {
    @Test
    void retriesTransientFailureAndAuditsLogicalCall() {
        RedisTokenBucket bucket = mock(RedisTokenBucket.class);
        when(bucket.tryAcquire(anyString(), anyInt(), anyDouble()))
                .thenReturn(new RedisTokenBucket.TokenDecision(true, 1, 0, null));
        ModelInvocationMapper mapper = mock(ModelInvocationMapper.class);
        AiRateLimitProperties properties = properties();
        AiCallExecutor executor = new AiCallExecutor(bucket, properties,
                new FullJitterBackoff(properties), mapper, new ObjectMapper());
        AtomicInteger calls = new AtomicInteger();

        AiCallExecutor.CallResult<String> result = executor.execute(request(), String.class, () -> {
            if (calls.incrementAndGet() < 3) throw new ResourceAccessException("timeout");
            return "ok";
        });

        assertEquals("ok", result.value());
        assertEquals(3, result.attempts());
        ArgumentCaptor<ModelInvocation> audit = ArgumentCaptor.forClass(ModelInvocation.class);
        verify(mapper).insert(audit.capture());
        assertEquals("SUCCESS", audit.getValue().getStatus());
        assertEquals(2, audit.getValue().getRetryCount());
        assertEquals("planner-test-v1", audit.getValue().getPromptVersion());
    }

    @Test
    void failsClosedWhenRedisIsUnavailable() {
        RedisTokenBucket bucket = mock(RedisTokenBucket.class);
        when(bucket.tryAcquire(anyString(), anyInt(), anyDouble()))
                .thenReturn(new RedisTokenBucket.TokenDecision(false, 0, 1_000, "REDIS_UNAVAILABLE"));
        ModelInvocationMapper mapper = mock(ModelInvocationMapper.class);
        AiRateLimitProperties properties = properties();
        AiCallExecutor executor = new AiCallExecutor(bucket, properties,
                new FullJitterBackoff(properties), mapper, new ObjectMapper());

        AiCallExecutor.AiCallException error = assertThrows(AiCallExecutor.AiCallException.class,
                () -> executor.execute(request(), String.class, () -> "must-not-run"));
        assertEquals("REDIS_UNAVAILABLE", error.getCode());
        verify(mapper).insert(any(ModelInvocation.class));
    }

    @Test
    void reusesSuccessfulInvocationWithoutCallingProvider() throws Exception {
        RedisTokenBucket bucket = mock(RedisTokenBucket.class);
        ModelInvocationMapper mapper = mock(ModelInvocationMapper.class);
        ModelInvocation prior = new ModelInvocation();
        prior.setResponseJson("\"cached\"");
        when(mapper.selectSuccessful("idem")).thenReturn(prior);
        AiRateLimitProperties properties = properties();
        AiCallExecutor executor = new AiCallExecutor(bucket, properties,
                new FullJitterBackoff(properties), mapper, new ObjectMapper());
        @SuppressWarnings("unchecked") AiCallExecutor.CheckedSupplier<String> supplier =
                mock(AiCallExecutor.CheckedSupplier.class);

        AiCallExecutor.CallResult<String> result = executor.execute(request(), String.class, supplier);
        assertEquals("cached", result.value());
        assertTrue(result.reused());
        verifyNoInteractions(bucket);
        verify(supplier, never()).get();
    }

    @Test
    void honorsRetryable429WithRetryAfterHeader() {
        RedisTokenBucket bucket = mock(RedisTokenBucket.class);
        when(bucket.tryAcquire(anyString(), anyInt(), anyDouble()))
                .thenReturn(new RedisTokenBucket.TokenDecision(true, 1, 0, null));
        ModelInvocationMapper mapper = mock(ModelInvocationMapper.class);
        AiRateLimitProperties properties = properties();
        AiCallExecutor executor = new AiCallExecutor(bucket, properties,
                new FullJitterBackoff(properties), mapper, new ObjectMapper());
        AtomicInteger calls = new AtomicInteger();
        HttpHeaders headers = new HttpHeaders();
        headers.set(HttpHeaders.RETRY_AFTER, "1");

        AiCallExecutor.CallResult<String> result = executor.execute(request(), String.class, () -> {
            if (calls.getAndIncrement() == 0) {
                throw HttpClientErrorException.create(HttpStatus.TOO_MANY_REQUESTS,
                        "limited", headers, new byte[0], null);
            }
            return "recovered";
        });

        assertEquals("recovered", result.value());
        assertEquals(2, result.attempts());
    }

    private AiRateLimitProperties properties() {
        AiRateLimitProperties value = new AiRateLimitProperties();
        value.setBaseDelayMs(0);
        value.setMaxDelayMs(1);
        value.setMaxAttempts(4);
        return value;
    }

    private AiCallExecutor.CallRequest request() {
        return new AiCallExecutor.CallRequest(1L, null, "PLAN", "idem", "mock", "model",
                "planner-test-v1",
                AiCallExecutor.Modality.CHAT);
    }
}
