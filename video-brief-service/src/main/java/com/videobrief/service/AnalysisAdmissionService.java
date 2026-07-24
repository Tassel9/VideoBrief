package com.videobrief.service;

import com.videobrief.common.exception.AdmissionException;
import com.videobrief.service.config.AdmissionProperties;
import com.videobrief.service.config.RedisTokenBucket;
import com.videobrief.service.mapper.AgentRunMapper;
import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.stereotype.Service;

@Service
@Slf4j
public class AnalysisAdmissionService {
    private final AdmissionProperties properties;
    private final RedisTokenBucket tokenBucket;
    private final AgentRunMapper runMapper;
    private final AnalysisPressureState pressureState;
    private final MeterRegistry meterRegistry;

    public AnalysisAdmissionService(AdmissionProperties properties, RedisTokenBucket tokenBucket,
                                    AgentRunMapper runMapper, AnalysisPressureState pressureState,
                                    ObjectProvider<MeterRegistry> registryProvider) {
        this.properties = properties;
        this.tokenBucket = tokenBucket;
        this.runMapper = runMapper;
        this.pressureState = pressureState;
        this.meterRegistry = registryProvider.getIfAvailable();
    }

    public void check(Long userId) {
        if (properties.disabled()) return;
        AnalysisPressureState.Snapshot snapshot = pressureState.current();
        long age = System.currentTimeMillis() - snapshot.sampledAtEpochMs();
        if (properties.isSamplerEnabled() && (snapshot.sampledAtEpochMs() == 0
                || age > properties.getSnapshotMaxAgeMs())) {
            unavailable("分析准入状态暂不可用");
            return;
        }
        if (properties.isSamplerEnabled() && !snapshot.rabbitAvailable()) {
            unavailable("RabbitMQ 压力状态暂不可用");
            return;
        }
        if (snapshot.pendingOutbox() >= properties.getMaxPendingOutbox()
                || snapshot.oldestOutboxSeconds() >= properties.getMaxOldestOutboxSeconds()
                || snapshot.parseQueueDepth() >= properties.getMaxParseQueueDepth()
                || snapshot.agentQueueDepth() >= properties.getMaxAgentQueueDepth()) {
            reject(503, "SYSTEM_BACKLOG", "分析任务积压，请稍后重试", 30);
            return;
        }
        String namespace = properties.shadow() ? "analysis:shadow" : "analysis";
        RedisTokenBucket.TokenDecision global = tokenBucket.tryAcquire(namespace, "global",
                properties.getGlobalCapacity(), properties.getGlobalRefillPerSecond());
        if (global.errorCode() != null) {
            unavailable("分析准入服务暂不可用");
            return;
        }
        if (!global.allowed()) {
            reject(503, "SYSTEM_BACKLOG", "分析任务提交过快，请稍后重试", seconds(global.retryAfterMs()));
            return;
        }
        RedisTokenBucket.TokenDecision user = tokenBucket.tryAcquire(namespace, "user:" + userId,
                properties.getUserCapacity(), properties.getUserRefillPerMinute() / 60.0);
        if (user.errorCode() != null) {
            unavailable("分析准入服务暂不可用");
            return;
        }
        if (!user.allowed()) {
            reject(429, "USER_RATE_LIMIT", "分析任务提交过快，请稍后重试", seconds(user.retryAfterMs()));
            return;
        }
        if (runMapper.countNonTerminalByUserId(userId) >= properties.getMaxNonTerminalPerUser()) {
            reject(429, "USER_ACTIVE_LIMIT", "当前进行中的分析任务过多", 60);
            return;
        }
        count("allowed");
    }

    private void unavailable(String message) {
        count("ADMISSION_UNAVAILABLE");
        if (properties.isFailClosed()) {
            throw new AdmissionException(503, "ADMISSION_UNAVAILABLE", message, 5);
        }
        log.warn("Analysis admission dependency unavailable; fail-closed is disabled");
    }

    private void reject(int status, String reason, String message, long retryAfterSeconds) {
        count(properties.shadow() ? "shadow_" + reason : reason);
        if (properties.shadow()) {
            log.info("Analysis admission shadow rejection: reason={}", reason);
            return;
        }
        throw new AdmissionException(status, reason, message, retryAfterSeconds);
    }

    private long seconds(long millis) {
        return Math.max(1, (millis + 999) / 1000);
    }

    private void count(String outcome) {
        if (meterRegistry != null) {
            Counter.builder("videobrief.analysis.admission")
                    .tag("outcome", outcome).register(meterRegistry).increment();
        }
    }
}
