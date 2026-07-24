package com.videobrief.service;

import io.micrometer.core.instrument.MeterRegistry;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.stereotype.Component;

import java.time.Instant;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;

@Component
public class AnalysisPressureState {
    private final AtomicReference<Snapshot> current = new AtomicReference<>(Snapshot.unavailable());
    private final AtomicLong pendingOutbox = new AtomicLong();
    private final AtomicLong oldestOutboxSeconds = new AtomicLong();
    private final AtomicLong parseQueueDepth = new AtomicLong();
    private final AtomicLong agentQueueDepth = new AtomicLong();
    private final AtomicLong parseQueueReady = new AtomicLong();
    private final AtomicLong parseQueueUnacked = new AtomicLong();
    private final AtomicLong agentQueueReady = new AtomicLong();
    private final AtomicLong agentQueueUnacked = new AtomicLong();

    public AnalysisPressureState(ObjectProvider<MeterRegistry> registryProvider) {
        MeterRegistry registry = registryProvider.getIfAvailable();
        if (registry != null) {
            registry.gauge("videobrief.admission.outbox.pending", pendingOutbox);
            registry.gauge("videobrief.admission.outbox.oldest.seconds", oldestOutboxSeconds);
            registry.gauge("videobrief.admission.queue.parse.depth", parseQueueDepth);
            registry.gauge("videobrief.admission.queue.agent.depth", agentQueueDepth);
            registry.gauge("videobrief.admission.queue.parse.ready", parseQueueReady);
            registry.gauge("videobrief.admission.queue.parse.unacked", parseQueueUnacked);
            registry.gauge("videobrief.admission.queue.agent.ready", agentQueueReady);
            registry.gauge("videobrief.admission.queue.agent.unacked", agentQueueUnacked);
        }
    }

    public Snapshot current() {
        return current.get();
    }

    public void update(Snapshot snapshot) {
        current.set(snapshot);
        pendingOutbox.set(snapshot.pendingOutbox());
        oldestOutboxSeconds.set(snapshot.oldestOutboxSeconds());
        parseQueueDepth.set(snapshot.parseQueueDepth());
        agentQueueDepth.set(snapshot.agentQueueDepth());
    }

    public void updateQueueMetrics(QueuePressureProbe.QueueDepth queueDepth) {
        parseQueueReady.set(queueDepth.parseReady());
        parseQueueUnacked.set(queueDepth.parseUnacked());
        agentQueueReady.set(queueDepth.agentReady());
        agentQueueUnacked.set(queueDepth.agentUnacked());
    }

    public record Snapshot(long sampledAtEpochMs, int pendingOutbox, long oldestOutboxSeconds,
                           long parseQueueDepth, long agentQueueDepth, boolean rabbitAvailable) {
        public static Snapshot unavailable() {
            return new Snapshot(0, 0, 0, 0, 0, false);
        }

        public static Snapshot now(int pendingOutbox, long oldestOutboxSeconds,
                                   long parseQueueDepth, long agentQueueDepth,
                                   boolean rabbitAvailable) {
            return new Snapshot(Instant.now().toEpochMilli(), pendingOutbox, oldestOutboxSeconds,
                    parseQueueDepth, agentQueueDepth, rabbitAvailable);
        }
    }
}
