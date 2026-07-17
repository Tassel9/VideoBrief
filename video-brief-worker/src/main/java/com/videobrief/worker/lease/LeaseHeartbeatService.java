package com.videobrief.worker.lease;

import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.mapper.AgentRunMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import jakarta.annotation.PreDestroy;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;

import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

@Slf4j
@Component
@RequiredArgsConstructor
public class LeaseHeartbeatService {
    private final VideoAnalysisTaskMapper taskMapper;
    private final AgentRunMapper runMapper;
    private final AnalysisProperties properties;
    private final ScheduledExecutorService scheduler = Executors.newScheduledThreadPool(2, runnable -> {
        Thread thread = new Thread(runnable, "lease-heartbeat");
        thread.setDaemon(true);
        return thread;
    });

    public LeaseHandle start(LeaseToken token) {
        long interval = Math.max(1, properties.getLeaseSeconds() / 3);
        ScheduledFuture<?> future = scheduler.scheduleWithFixedDelay(
                () -> renew(token), interval, interval, TimeUnit.SECONDS);
        return new LeaseHandle(future);
    }

    private void renew(LeaseToken token) {
        if (token.isLost()) return;
        try {
            int updated = token.scope() == LeaseToken.Scope.PARSE
                    ? taskMapper.renewLease(token.id(), token.owner(), token.version(), properties.getLeaseSeconds())
                    : runMapper.renewLease(token.id(), token.owner(), token.version(), properties.getLeaseSeconds());
            if (updated != 1) {
                token.markLost();
                log.warn("Lease heartbeat lost ownership: scope={}, id={}, owner={}, version={}",
                        token.scope(), token.id(), token.owner(), token.version());
            }
        } catch (Exception e) {
            token.markLost();
            log.warn("Lease heartbeat failed: scope={}, id={}, owner={}, version={}",
                    token.scope(), token.id(), token.owner(), token.version(), e);
        }
    }

    @PreDestroy
    void shutdown() {
        scheduler.shutdownNow();
    }

    public static final class LeaseHandle implements AutoCloseable {
        private final ScheduledFuture<?> future;

        private LeaseHandle(ScheduledFuture<?> future) {
            this.future = future;
        }

        @Override
        public void close() {
            future.cancel(true);
        }
    }
}
