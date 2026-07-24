package com.videobrief.worker.outbox;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.MessageOutbox;
import com.videobrief.model.message.AgentRunMessage;
import com.videobrief.model.message.VideoParseRequestedV2;
import com.videobrief.service.config.OutboxProperties;
import com.videobrief.service.mapper.MessageOutboxMapper;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import lombok.extern.slf4j.Slf4j;
import org.springframework.amqp.rabbit.connection.CorrelationData;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Profile;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.transaction.TransactionDefinition;

import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.LongAdder;

@Slf4j
@Component
@Profile("!maintenance")
@ConditionalOnProperty(prefix = "videobrief.outbox", name = "enabled", havingValue = "true", matchIfMissing = true)
public class OutboxPublisher {
    private final MessageOutboxMapper mapper;
    private final RabbitTemplate rabbitTemplate;
    private final ObjectMapper objectMapper;
    private final OutboxProperties properties;
    private final TransactionTemplate transactionTemplate;
    private final String owner = "outbox-" + UUID.randomUUID();
    private final ThreadPoolExecutor publisherExecutor;
    private final LongAdder published = new LongAdder();
    private final LongAdder failed = new LongAdder();
    private final LongAdder confirmNanos = new LongAdder();

    @Autowired
    public OutboxPublisher(MessageOutboxMapper mapper, RabbitTemplate rabbitTemplate,
                           ObjectMapper objectMapper, OutboxProperties properties,
                           TransactionTemplate transactionTemplate) {
        this(mapper, rabbitTemplate, objectMapper, properties, transactionTemplate, true);
    }

    // Retained for focused publisher tests that exercise the legacy single-row seam.
    public OutboxPublisher(MessageOutboxMapper mapper, RabbitTemplate rabbitTemplate,
                           ObjectMapper objectMapper, OutboxProperties properties) {
        this(mapper, rabbitTemplate, objectMapper, properties, null, false);
    }

    private OutboxPublisher(MessageOutboxMapper mapper, RabbitTemplate rabbitTemplate,
                            ObjectMapper objectMapper, OutboxProperties properties,
                            TransactionTemplate transactionTemplate, boolean createExecutor) {
        this.mapper = mapper;
        this.rabbitTemplate = rabbitTemplate;
        this.objectMapper = objectMapper;
        this.properties = properties;
        if (transactionTemplate != null) {
            TransactionTemplate claimTransaction = new TransactionTemplate(transactionTemplate.getTransactionManager());
            claimTransaction.setIsolationLevel(TransactionDefinition.ISOLATION_READ_COMMITTED);
            this.transactionTemplate = claimTransaction;
        } else {
            this.transactionTemplate = null;
        }
        this.publisherExecutor = createExecutor ? new ThreadPoolExecutor(
                properties.getPublisherThreads(), properties.getPublisherThreads(),
                0L, TimeUnit.MILLISECONDS,
                new ArrayBlockingQueue<>(properties.getPublisherQueueCapacity()), runnable -> {
                    Thread thread = new Thread(runnable, "outbox-publisher");
                    thread.setDaemon(true);
                    return thread;
                }, new ThreadPoolExecutor.AbortPolicy()) : null;
    }

    @PostConstruct
    void validateLease() {
        int maxInFlight = properties.getPublisherThreads() + properties.getPublisherQueueCapacity();
        if (maxInFlight > properties.getBatchSize()) {
            throw new IllegalStateException("Outbox publisher in-flight capacity must not exceed batch size");
        }
        int worstCaseSeconds = (int) Math.ceil((double) maxInFlight
                / properties.getPublisherThreads()) * properties.getConfirmTimeoutSeconds();
        if (properties.getLeaseSeconds() <= worstCaseSeconds) {
            throw new IllegalStateException("Outbox lease must exceed worst-case batch confirm time: "
                    + worstCaseSeconds + "s");
        }
    }

    @Scheduled(fixedDelayString = "${videobrief.outbox.poll-interval-ms:250}")
    public synchronized void publishBatch() {
        if (transactionTemplate == null) {
            for (MessageOutbox candidate : mapper.selectPublishable(properties.getBatchSize())) {
                publishOne(candidate);
            }
            return;
        }
        int availableSlots = availablePublisherSlots();
        if (availableSlots == 0) return;
        int claimLimit = Math.min(properties.getBatchSize(), availableSlots);
        List<MessageOutbox> claimed = transactionTemplate.execute(status -> claimBatch(claimLimit));
        if (claimed == null || claimed.isEmpty()) return;
        for (MessageOutbox row : claimed) {
            try {
                publisherExecutor.execute(() -> publishClaimed(row));
            } catch (RuntimeException rejected) {
                markBatchFailed(row, rejected);
            }
        }
        long total = published.sum() + failed.sum();
        long averageConfirmMs = total == 0 ? 0 : TimeUnit.NANOSECONDS.toMillis(confirmNanos.sum() / total);
        log.info("outbox_cycle claimed={} published_total={} failed_total={} confirm_avg_ms={} active={} queued={}",
                claimed.size(), published.sum(), failed.sum(), averageConfirmMs,
                publisherExecutor.getActiveCount(), publisherExecutor.getQueue().size());
    }

    int availablePublisherSlots() {
        int directSlots = Math.max(0, publisherExecutor.getCorePoolSize() - publisherExecutor.getPoolSize());
        return directSlots + publisherExecutor.getQueue().remainingCapacity();
    }

    private List<MessageOutbox> claimBatch(int claimLimit) {
        int expiredLimit = Math.min(properties.getExpiredPerBatch(), claimLimit);
        List<MessageOutbox> selected = new ArrayList<>(mapper.lockExpiredForBatch(expiredLimit));
        int remaining = claimLimit - selected.size();
        if (remaining > 0) {
            selected.addAll(mapper.lockPendingForBatch(remaining));
        }
        if (selected.isEmpty()) return List.of();
        String batchToken = UUID.randomUUID().toString();
        List<Long> ids = selected.stream().map(MessageOutbox::getId).toList();
        if (mapper.claimBatch(ids, owner, batchToken, properties.getLeaseSeconds()) != ids.size()) {
            throw new IllegalStateException("Outbox batch claim count mismatch");
        }
        return mapper.selectClaimedBatch(owner, batchToken);
    }

    private void publishClaimed(MessageOutbox claimed) {
        long started = System.nanoTime();
        try {
            sendAndConfirm(claimed);
            if (mapper.markBatchPublished(claimed.getId(), owner, claimed.getBatchToken(),
                    claimed.getVersion()) != 1) {
                log.warn("Outbox publish ACK could not be fenced: eventKey={}", claimed.getEventKey());
            } else {
                published.increment();
            }
        } catch (Exception e) {
            markBatchFailed(claimed, e);
        } finally {
            confirmNanos.add(System.nanoTime() - started);
        }
    }

    private void markBatchFailed(MessageOutbox claimed, Throwable error) {
        int attempts = claimed.getAttemptCount() == null ? 0 : claimed.getAttemptCount();
        int delay = fullJitterSeconds(attempts);
        String sanitized = sanitize(error);
        mapper.markBatchFailed(claimed.getId(), owner, claimed.getBatchToken(), claimed.getVersion(),
                delay, sanitized);
        failed.increment();
        log.warn("Outbox publish failed: eventKey={}, nextDelaySeconds={}, error={}",
                claimed.getEventKey(), delay, sanitized);
    }

    void publishOne(MessageOutbox candidate) {
        String singleOwner = "outbox-" + UUID.randomUUID();
        if (mapper.claim(candidate.getId(), candidate.getVersion(), singleOwner,
                properties.getLeaseSeconds()) != 1) return;
        MessageOutbox claimed = mapper.selectClaimedById(candidate.getId());
        if (claimed == null || !singleOwner.equals(claimed.getLeaseOwner())) return;
        try {
            sendAndConfirm(claimed);
            if (mapper.markPublished(claimed.getId(), singleOwner, claimed.getVersion()) != 1) {
                log.warn("Outbox publish ACK could not be fenced: eventKey={}", claimed.getEventKey());
            }
        } catch (Exception e) {
            int attempts = claimed.getAttemptCount() == null ? 0 : claimed.getAttemptCount();
            int delay = fullJitterSeconds(attempts);
            String error = sanitize(e);
            mapper.markFailed(claimed.getId(), singleOwner, claimed.getVersion(), delay, error);
            if (attempts + 1 >= properties.getAlertAttempts()) {
                log.error("Outbox event repeatedly failed: eventKey={}, attempts={}, error={}",
                        claimed.getEventKey(), attempts + 1, error);
            } else {
                log.warn("Outbox publish failed: eventKey={}, nextDelaySeconds={}, error={}",
                        claimed.getEventKey(), delay, error);
            }
        }
    }

    private void sendAndConfirm(MessageOutbox row) throws Exception {
        Object payload = payload(row);
        CorrelationData correlation = new CorrelationData(row.getEventKey());
        rabbitTemplate.convertAndSend(row.getExchangeName(), row.getRoutingKey(), payload, correlation);
        CorrelationData.Confirm confirm = correlation.getFuture()
                .get(properties.getConfirmTimeoutSeconds(), TimeUnit.SECONDS);
        if (!confirm.isAck()) throw new IllegalStateException("broker nack: " + confirm.getReason());
        if (correlation.getReturned() != null) {
            throw new IllegalStateException("message returned: "
                    + correlation.getReturned().getReplyCode() + " "
                    + correlation.getReturned().getReplyText());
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

    @PreDestroy
    void shutdown() {
        if (publisherExecutor != null) publisherExecutor.shutdownNow();
    }
}
