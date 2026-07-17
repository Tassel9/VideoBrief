package com.videobrief.worker.outbox;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.MessageOutbox;
import com.videobrief.model.message.AgentRunMessage;
import com.videobrief.model.message.VideoParseRequestedV2;
import com.videobrief.service.config.OutboxProperties;
import com.videobrief.service.mapper.MessageOutboxMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.amqp.rabbit.connection.CorrelationData;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.context.annotation.Profile;

import java.util.UUID;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;

@Slf4j
@Component
@Profile("!maintenance")
@RequiredArgsConstructor
@ConditionalOnProperty(prefix = "videobrief.outbox", name = "enabled", havingValue = "true", matchIfMissing = true)
public class OutboxPublisher {
    private final MessageOutboxMapper mapper;
    private final RabbitTemplate rabbitTemplate;
    private final ObjectMapper objectMapper;
    private final OutboxProperties properties;

    @Scheduled(fixedDelayString = "${videobrief.outbox.poll-interval-ms:1000}")
    public void publishBatch() {
        for (MessageOutbox candidate : mapper.selectPublishable(properties.getBatchSize())) {
            publishOne(candidate);
        }
    }

    void publishOne(MessageOutbox candidate) {
        String owner = "outbox-" + UUID.randomUUID();
        if (mapper.claim(candidate.getId(), candidate.getVersion(), owner, properties.getLeaseSeconds()) != 1) {
            return;
        }
        MessageOutbox claimed = mapper.selectClaimedById(candidate.getId());
        if (claimed == null || !owner.equals(claimed.getLeaseOwner())) return;
        try {
            Object payload = payload(claimed);
            CorrelationData correlation = new CorrelationData(claimed.getEventKey());
            rabbitTemplate.convertAndSend(claimed.getExchangeName(), claimed.getRoutingKey(), payload, correlation);
            CorrelationData.Confirm confirm = correlation.getFuture()
                    .get(properties.getConfirmTimeoutSeconds(), TimeUnit.SECONDS);
            if (!confirm.isAck()) {
                throw new IllegalStateException("broker nack: " + confirm.getReason());
            }
            if (correlation.getReturned() != null) {
                throw new IllegalStateException("message returned: "
                        + correlation.getReturned().getReplyCode() + " "
                        + correlation.getReturned().getReplyText());
            }
            if (mapper.markPublished(claimed.getId(), owner, claimed.getVersion()) != 1) {
                log.warn("Outbox publish ACK could not be fenced: eventKey={}", claimed.getEventKey());
            }
        } catch (Exception e) {
            int attempts = claimed.getAttemptCount() == null ? 0 : claimed.getAttemptCount();
            int delay = fullJitterSeconds(attempts);
            String error = sanitize(e);
            mapper.markFailed(claimed.getId(), owner, claimed.getVersion(), delay, error);
            if (attempts + 1 >= properties.getAlertAttempts()) {
                log.error("Outbox event repeatedly failed: eventKey={}, attempts={}, error={}",
                        claimed.getEventKey(), attempts + 1, error);
            } else {
                log.warn("Outbox publish failed: eventKey={}, nextDelaySeconds={}, error={}",
                        claimed.getEventKey(), delay, error);
            }
        }
    }

    private Object payload(MessageOutbox row) throws Exception {
        Class<?> type = row.getAggregateType().equals("PARSE_TASK")
                ? VideoParseRequestedV2.class : AgentRunMessage.class;
        return objectMapper.readValue(row.getPayloadJson(), type);
    }

    private int fullJitterSeconds(int attempt) {
        long ceiling = Math.min(properties.getRetryMaxSeconds(),
                (long) properties.getRetryBaseSeconds() << Math.min(20, Math.max(0, attempt)));
        return (int) ThreadLocalRandom.current().nextLong(Math.max(1, ceiling) + 1);
    }

    private String sanitize(Throwable error) {
        Throwable root = error;
        while (root.getCause() != null) root = root.getCause();
        String value = root.getMessage() == null ? root.getClass().getSimpleName() : root.getMessage();
        value = value.replaceAll("(?i)(password|token|secret|api[_-]?key)=([^&\\s]+)", "$1=***");
        value = value.replaceAll("(?i)([a-z][a-z0-9+.-]*://)[^/@\\s]+@", "$1***@");
        return value.substring(0, Math.min(1000, value.length()));
    }
}
