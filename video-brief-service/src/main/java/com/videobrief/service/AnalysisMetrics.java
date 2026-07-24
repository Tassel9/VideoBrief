package com.videobrief.service;

import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Timer;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.stereotype.Component;

import java.time.Duration;

@Component
public class AnalysisMetrics {
    private final MeterRegistry registry;

    public AnalysisMetrics(ObjectProvider<MeterRegistry> registryProvider) {
        this.registry = registryProvider.getIfAvailable();
    }

    public void recordCreate(String outcome) {
        if (registry == null) return;
        Counter.builder("videobrief.analysis.create")
                .tag("outcome", outcome).register(registry).increment();
    }

    public void recordStatusLatency(long nanos) {
        if (registry == null) return;
        Timer.builder("videobrief.analysis.status.latency")
                .publishPercentileHistogram().register(registry).record(Duration.ofNanos(nanos));
    }
}
