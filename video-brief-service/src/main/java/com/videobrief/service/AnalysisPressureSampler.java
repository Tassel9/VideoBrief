package com.videobrief.service;

import com.videobrief.model.entity.MessageOutbox;
import com.videobrief.service.mapper.MessageOutboxMapper;
import com.videobrief.service.config.AdmissionProperties;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.time.Duration;
import java.time.LocalDateTime;

@Component
@Slf4j
@RequiredArgsConstructor
@ConditionalOnProperty(prefix = "videobrief.admission", name = "sampler-enabled", havingValue = "true")
public class AnalysisPressureSampler {
    private final MessageOutboxMapper outboxMapper;
    private final QueuePressureProbe queuePressureProbe;
    private final AnalysisPressureState pressureState;
    private final AdmissionProperties properties;

    @Scheduled(fixedDelayString = "${videobrief.admission.snapshot-interval-ms:2000}")
    public void sample() {
        try {
            int pending = outboxMapper.countUnpublishedCapped(properties.getMaxPendingOutbox() + 1);
            MessageOutbox oldest = outboxMapper.selectOldestUnpublished();
            long oldestSeconds = oldest == null || oldest.getGmtCreate() == null ? 0
                    : Math.max(0, Duration.between(oldest.getGmtCreate(), LocalDateTime.now()).toSeconds());
            QueuePressureProbe.QueueDepth queueDepth = queuePressureProbe.probe();
            pressureState.update(AnalysisPressureState.Snapshot.now(pending, oldestSeconds,
                    queueDepth.parseReadyAndUnacked(), queueDepth.agentReadyAndUnacked(),
                    queueDepth.available()));
            pressureState.updateQueueMetrics(queueDepth);
        } catch (Exception e) {
            log.error("Analysis pressure snapshot failed", e);
        }
    }
}
