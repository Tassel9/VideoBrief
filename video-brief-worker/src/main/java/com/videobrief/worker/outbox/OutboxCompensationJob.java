package com.videobrief.worker.outbox;

import com.videobrief.model.entity.AgentRun;
import com.videobrief.model.entity.MessageOutbox;
import com.videobrief.model.entity.VideoAnalysisTask;
import com.videobrief.service.OutboxService;
import com.videobrief.service.config.OutboxProperties;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.AgentRunMapper;
import com.videobrief.service.mapper.MessageOutboxMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import lombok.RequiredArgsConstructor;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Profile;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionTemplate;

@Component
@Profile("!maintenance")
@RequiredArgsConstructor
@ConditionalOnProperty(prefix = "videobrief.outbox", name = "enabled", havingValue = "true", matchIfMissing = true)
public class OutboxCompensationJob {
    private final VideoAnalysisTaskMapper taskMapper;
    private final AgentRunMapper runMapper;
    private final MessageOutboxMapper outboxMapper;
    private final OutboxService outboxService;
    private final OutboxProperties properties;
    private final TransactionTemplate transactionTemplate;

    @Scheduled(fixedDelayString = "#{${videobrief.outbox.compensation-interval-seconds:30} * 1000}")
    public void compensate() {
        for (VideoAnalysisTask task : taskMapper.selectDispatchCandidates(
                properties.getCompensationStaleSeconds(), properties.getBatchSize())) {
            recoverParse(task);
        }
        for (AgentRun run : runMapper.selectDispatchCandidates(
                properties.getCompensationStaleSeconds(), properties.getBatchSize())) {
            recoverAgent(run);
        }
        for (AgentRun run : runMapper.selectContextReadyCandidates(properties.getBatchSize())) {
            transactionTemplate.executeWithoutResult(status -> {
                if (runMapper.markContextReady(run.getId(), run.getVersion()) == 1) {
                    outboxService.enqueueAgent(run.getId(), run.getVersion() + 1,
                            "AGENT_CONTEXT_READY", "CONTEXT_READY",
                            VideoAnalysisQueueConfig.AGENT_ROUTING_KEY);
                }
            });
        }
    }

    @Scheduled(cron = "0 15 3 * * *")
    public void retainPublished() {
        for (int batch = 0; batch < 50; batch++) {
            if (outboxMapper.deletePublishedTerminal(properties.getPublishedRetentionDays(), 1000) < 1000) {
                return;
            }
        }
    }

    private void recoverParse(VideoAnalysisTask task) {
        String eventType = "PARSE_COMPENSATION";
        String key = outboxService.eventKey(OutboxService.PARSE_AGGREGATE, task.getId(),
                eventType, task.getVersion());
        MessageOutbox existing = outboxMapper.selectByEventKey(key);
        if (existing == null) {
            outboxService.enqueueParse(task.getId(), task.getFileId(), task.getVersion(),
                    eventType, "COMPENSATION", VideoAnalysisQueueConfig.ROUTING_KEY);
        } else if ("PUBLISHED".equals(existing.getStatus())) {
            outboxMapper.resetForReplay(key);
        }
    }

    private void recoverAgent(AgentRun run) {
        String eventType = "AGENT_COMPENSATION";
        String key = outboxService.eventKey(OutboxService.AGENT_AGGREGATE, run.getId(),
                eventType, run.getVersion());
        MessageOutbox existing = outboxMapper.selectByEventKey(key);
        if (existing == null) {
            outboxService.enqueueAgent(run.getId(), run.getVersion(), eventType,
                    "COMPENSATION", VideoAnalysisQueueConfig.AGENT_ROUTING_KEY);
        } else if ("PUBLISHED".equals(existing.getStatus())) {
            outboxMapper.resetForReplay(key);
        }
    }
}
