package com.videobrief.service;

import com.videobrief.model.entity.MessageOutbox;
import com.videobrief.service.config.AdmissionProperties;
import com.videobrief.service.mapper.MessageOutboxMapper;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.ObjectProvider;

import java.time.LocalDateTime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class AnalysisPressureSamplerTest {
    @Test
    @SuppressWarnings("unchecked")
    void samplesOutboxAndRabbitPressureIntoSharedSnapshot() {
        MessageOutboxMapper mapper = mock(MessageOutboxMapper.class);
        MessageOutbox oldest = new MessageOutbox();
        oldest.setGmtCreate(LocalDateTime.now().minusSeconds(9));
        when(mapper.countUnpublishedCapped(201)).thenReturn(17);
        when(mapper.selectOldestUnpublished()).thenReturn(oldest);
        QueuePressureProbe probe = () -> new QueuePressureProbe.QueueDepth(2, 1, 3, 1, true);
        ObjectProvider<MeterRegistry> provider = mock(ObjectProvider.class);
        SimpleMeterRegistry registry = new SimpleMeterRegistry();
        when(provider.getIfAvailable()).thenReturn(registry);
        AnalysisPressureState state = new AnalysisPressureState(provider);
        AdmissionProperties properties = new AdmissionProperties();

        new AnalysisPressureSampler(mapper, probe, state, properties).sample();

        assertEquals(17, state.current().pendingOutbox());
        assertEquals(3, state.current().parseQueueDepth());
        assertEquals(4, state.current().agentQueueDepth());
        assertEquals(2, registry.get("videobrief.admission.queue.parse.ready").gauge().value());
        assertEquals(1, registry.get("videobrief.admission.queue.parse.unacked").gauge().value());
        assertEquals(3, registry.get("videobrief.admission.queue.agent.ready").gauge().value());
        assertEquals(1, registry.get("videobrief.admission.queue.agent.unacked").gauge().value());
        assertTrue(state.current().oldestOutboxSeconds() >= 8);
    }
}
