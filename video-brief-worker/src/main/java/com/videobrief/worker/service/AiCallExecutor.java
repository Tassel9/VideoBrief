package com.videobrief.worker.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JavaType;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.ModelInvocation;
import com.videobrief.service.config.AiRateLimitProperties;
import com.videobrief.service.config.RedisTokenBucket;
import com.videobrief.service.mapper.ModelInvocationMapper;
import com.videobrief.worker.lease.FencedWriteExecutor;
import com.videobrief.worker.lease.LeaseToken;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.web.client.HttpStatusCodeException;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.reactive.function.client.WebClientResponseException;

import java.io.IOException;
import java.net.ConnectException;
import java.net.SocketTimeoutException;
import java.time.*;
import java.time.format.DateTimeFormatter;
import java.util.Locale;
import java.util.concurrent.ThreadLocalRandom;

@Service
@RequiredArgsConstructor
public class AiCallExecutor {
    private final RedisTokenBucket tokenBucket;
    private final AiRateLimitProperties properties;
    private final FullJitterBackoff backoff;
    private final ModelInvocationMapper invocationMapper;
    private final ObjectMapper objectMapper;
    @Autowired(required = false)
    private FencedWriteExecutor fencedWriteExecutor;

    void setFencedWriteExecutorForTests(FencedWriteExecutor value) {
        this.fencedWriteExecutor = value;
    }

    public <T> CallResult<T> execute(CallRequest request, Class<T> type,
                                     CheckedSupplier<T> supplier) {
        return execute(request, objectMapper.constructType(type), supplier);
    }

    public <T> CallResult<T> execute(CallRequest request, TypeReference<T> type,
                                     CheckedSupplier<T> supplier) {
        return execute(request, objectMapper.getTypeFactory().constructType(type), supplier);
    }

    public <T> CallResult<T> execute(LeaseToken token, CallRequest request, Class<T> type,
                                     CheckedSupplier<T> supplier) {
        return execute(token, request, objectMapper.constructType(type), supplier);
    }

    public <T> CallResult<T> execute(LeaseToken token, CallRequest request, TypeReference<T> type,
                                     CheckedSupplier<T> supplier) {
        return execute(token, request, objectMapper.getTypeFactory().constructType(type), supplier);
    }

    private <T> CallResult<T> execute(CallRequest request, JavaType type,
                                      CheckedSupplier<T> supplier) {
        return execute(null, request, type, supplier);
    }

    private <T> CallResult<T> execute(LeaseToken token, CallRequest request, JavaType type,
                                      CheckedSupplier<T> supplier) {
        if (token != null) token.ensureOwned();
        ModelInvocation prior = invocationMapper.selectSuccessful(request.idempotencyKey());
        if (prior != null && prior.getResponseJson() != null) {
            try {
                T value = objectMapper.readValue(prior.getResponseJson(), type);
                audit(token, request, "SUCCESS", 0, 0, true, prior.getResponseJson(), null, null);
                return new CallResult<>(value, true, 0);
            } catch (Exception ignored) {
                // Corrupt audit payload must not block a recoverable call.
            }
        }

        long started = System.nanoTime();
        Throwable last = null;
        int attempts = 0;
        for (int attempt = 0; attempt < properties.getMaxAttempts(); attempt++) {
            attempts++;
            try {
                acquire(request.modality());
                if (token != null) token.ensureOwned();
                T value = supplier.get();
                if (token != null) token.ensureOwned();
                String json = objectMapper.writeValueAsString(value);
                audit(token, request, "SUCCESS", attempts - 1, elapsedMs(started), false, json, null, null);
                return new CallResult<>(value, false, attempts);
            } catch (Throwable e) {
                last = e;
                if (!retryable(e) || attempt + 1 >= properties.getMaxAttempts()) break;
                sleep(backoff.delayMs(attempt, retryAfterMs(e), ThreadLocalRandom.current()));
            }
        }
        String code = errorCode(last);
        String message = rootMessage(last);
        audit(token, request, "FAILED", Math.max(0, attempts - 1), elapsedMs(started), false,
                null, code, message);
        throw new AiCallException(code, message, last);
    }

    private void acquire(Modality modality) {
        RedisTokenBucket.TokenDecision decision = tokenBucket.tryAcquire(
                modality.name().toLowerCase(Locale.ROOT), capacity(modality), refill(modality));
        if (decision.errorCode() != null) {
            throw new AiCallException(decision.errorCode(), "Redis token bucket unavailable", null);
        }
        if (!decision.allowed()) {
            sleep(Math.min(properties.getMaxDelayMs(), Math.max(1, decision.retryAfterMs())));
            decision = tokenBucket.tryAcquire(modality.name().toLowerCase(Locale.ROOT),
                    capacity(modality), refill(modality));
            if (!decision.allowed()) throw new AiCallException("RATE_LIMITED", "AI token bucket denied call", null);
        }
    }

    private int capacity(Modality modality) {
        return switch (modality) {
            case CHAT -> properties.getChatCapacity();
            case VISION -> properties.getVisionCapacity();
            case TRANSCRIPTION -> properties.getTranscriptionCapacity();
        };
    }

    private double refill(Modality modality) {
        return switch (modality) {
            case CHAT -> properties.getChatRefillPerSecond();
            case VISION -> properties.getVisionRefillPerSecond();
            case TRANSCRIPTION -> properties.getTranscriptionRefillPerSecond();
        };
    }

    private boolean retryable(Throwable value) {
        for (Throwable current = value; current != null; current = current.getCause()) {
            if (current instanceof AiCallException ai) return "RATE_LIMITED".equals(ai.getCode());
            if (current instanceof HttpStatusCodeException http) {
                int status = http.getStatusCode().value();
                return status == 408 || status == 429 || status >= 500;
            }
            if (current instanceof WebClientResponseException http) {
                int status = http.getStatusCode().value();
                return status == 408 || status == 429 || status >= 500;
            }
            if (current instanceof ResourceAccessException || current instanceof SocketTimeoutException
                    || current instanceof ConnectException || current instanceof IOException) return true;
        }
        return false;
    }

    private Long retryAfterMs(Throwable value) {
        for (Throwable current = value; current != null; current = current.getCause()) {
            String header = null;
            if (current instanceof HttpStatusCodeException http) header = http.getResponseHeaders().getFirst("Retry-After");
            if (current instanceof WebClientResponseException http) header = http.getHeaders().getFirst("Retry-After");
            if (header != null) return parseRetryAfter(header);
        }
        return null;
    }

    private Long parseRetryAfter(String value) {
        try { return Math.max(0, Long.parseLong(value.trim()) * 1000); }
        catch (NumberFormatException ignored) {
            try {
                ZonedDateTime at = ZonedDateTime.parse(value, DateTimeFormatter.RFC_1123_DATE_TIME);
                return Math.max(0, Duration.between(Instant.now(), at.toInstant()).toMillis());
            } catch (Exception ignoredAgain) { return null; }
        }
    }

    private void audit(LeaseToken token, CallRequest request, String status, int retryCount, long latencyMs,
                       boolean reused, String responseJson, String errorCode, String errorMsg) {
        ModelInvocation value = new ModelInvocation();
        value.setRunId(request.runId());
        value.setParseTaskId(request.parseTaskId());
        value.setStageKey(request.stageKey());
        value.setIdempotencyKey(request.idempotencyKey());
        value.setProvider(request.provider());
        value.setModelName(request.model());
        value.setPromptVersion(request.promptVersion());
        value.setStatus(status);
        value.setRetryCount(retryCount);
        value.setLatencyMs(latencyMs);
        value.setCheckpointReused(reused);
        value.setResponseJson(responseJson);
        value.setErrorCode(errorCode);
        value.setErrorMsg(errorMsg);
        value.setGmtCreate(LocalDateTime.now());
        value.setGmtModified(LocalDateTime.now());
        if (token == null) {
            invocationMapper.insert(value);
        } else {
            if (fencedWriteExecutor == null) {
                throw new IllegalStateException("FencedWriteExecutor is required for leased invocation writes");
            }
            fencedWriteExecutor.write(token, () -> invocationMapper.insert(value));
        }
    }

    private long elapsedMs(long started) { return (System.nanoTime() - started) / 1_000_000; }
    private void sleep(long delayMs) {
        try { Thread.sleep(delayMs); }
        catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new AiCallException("INTERRUPTED", "AI retry interrupted", e);
        }
    }
    private String errorCode(Throwable value) {
        if (value instanceof AiCallException ai) return ai.getCode();
        for (Throwable current = value; current != null; current = current.getCause()) {
            if (current instanceof HttpStatusCodeException http) return "HTTP_" + http.getStatusCode().value();
            if (current instanceof WebClientResponseException http) return "HTTP_" + http.getStatusCode().value();
            if (current instanceof SocketTimeoutException) return "TIMEOUT";
            if (current instanceof ConnectException) return "CONNECTION";
        }
        return "AI_CALL_FAILED";
    }
    private String rootMessage(Throwable value) {
        if (value == null) return "Unknown AI call failure";
        Throwable current = value;
        while (current.getCause() != null) current = current.getCause();
        return current.getMessage() == null ? current.getClass().getSimpleName() : current.getMessage();
    }

    public enum Modality { CHAT, VISION, TRANSCRIPTION }
    public record CallRequest(Long runId, Long parseTaskId, String stageKey, String idempotencyKey,
                              String provider, String model, String promptVersion, Modality modality) {}
    public record CallResult<T>(T value, boolean reused, int attempts) {}
    @FunctionalInterface public interface CheckedSupplier<T> { T get() throws Exception; }

    public static class AiCallException extends RuntimeException {
        private final String code;
        public AiCallException(String code, String message, Throwable cause) {
            super(message, cause);
            this.code = code;
        }
        public String getCode() { return code; }
    }
}
