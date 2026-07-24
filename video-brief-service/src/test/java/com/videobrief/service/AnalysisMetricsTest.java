package com.videobrief.service;

import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.ObjectProvider;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class AnalysisMetricsTest {
    @Test
    @SuppressWarnings("unchecked")
    void recordsOnlyBoundedOutcomeAndLatencyMetrics() {
        SimpleMeterRegistry registry = new SimpleMeterRegistry();
        ObjectProvider<MeterRegistry> provider = mock(ObjectProvider.class);
        when(provider.getIfAvailable()).thenReturn(registry);
        AnalysisMetrics metrics = new AnalysisMetrics(provider);

        metrics.recordCreate("created");
        metrics.recordStatusLatency(1_000_000);

        assertEquals(1.0, registry.get("videobrief.analysis.create")
                .tag("outcome", "created").counter().count());
        assertNotNull(registry.get("videobrief.analysis.status.latency").timer());
    }
}
