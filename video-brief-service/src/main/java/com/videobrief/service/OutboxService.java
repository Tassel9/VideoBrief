package com.videobrief.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.common.utils.HashUtils;
import com.videobrief.model.entity.MessageOutbox;
import com.videobrief.model.message.AgentRunMessage;
import com.videobrief.model.message.VideoParseRequestedV2;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.MessageOutboxMapper;
import lombok.RequiredArgsConstructor;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;

import java.time.LocalDateTime;

@Service
@RequiredArgsConstructor
public class OutboxService {
    public static final String PARSE_AGGREGATE = "PARSE_TASK";
    public static final String AGENT_AGGREGATE = "AGENT_RUN";

    private final MessageOutboxMapper mapper;
    private final ObjectMapper objectMapper;

    public String enqueueParse(Long taskId, Long fileId, int aggregateVersion,
                               String eventType, String trigger, String routingKey) {
        String eventKey = eventKey(PARSE_AGGREGATE, taskId, eventType, aggregateVersion);
        VideoParseRequestedV2 payload = VideoParseRequestedV2.of(taskId, fileId, trigger, eventKey);
        enqueue(eventKey, PARSE_AGGREGATE, taskId, aggregateVersion, eventType,
                VideoAnalysisQueueConfig.EXCHANGE, routingKey, payload);
        return eventKey;
    }

    public String enqueueAgent(Long runId, int aggregateVersion, String eventType,
                               String trigger, String routingKey) {
        String eventKey = eventKey(AGENT_AGGREGATE, runId, eventType, aggregateVersion);
        AgentRunMessage payload = AgentRunMessage.of(runId, trigger, eventKey);
        enqueue(eventKey, AGENT_AGGREGATE, runId, aggregateVersion, eventType,
                VideoAnalysisQueueConfig.EXCHANGE, routingKey, payload);
        return eventKey;
    }

    public String eventKey(String aggregateType, Long aggregateId,
                           String eventType, int aggregateVersion) {
        return HashUtils.sha256(aggregateType + "|" + aggregateId + "|" + eventType + "|" + aggregateVersion);
    }

    private void enqueue(String eventKey, String aggregateType, Long aggregateId,
                         int aggregateVersion, String eventType, String exchange,
                         String routingKey, Object payload) {
        MessageOutbox row = new MessageOutbox();
        row.setEventKey(eventKey);
        row.setAggregateType(aggregateType);
        row.setAggregateId(aggregateId);
        row.setAggregateVersion(aggregateVersion);
        row.setEventType(eventType);
        row.setExchangeName(exchange);
        row.setRoutingKey(routingKey);
        row.setPayloadJson(write(payload));
        row.setStatus("PENDING");
        row.setAttemptCount(0);
        row.setNextAttemptAt(LocalDateTime.now());
        row.setVersion(0);
        row.setGmtCreate(LocalDateTime.now());
        row.setGmtModified(LocalDateTime.now());
        try {
            mapper.insert(row);
        } catch (DuplicateKeyException duplicate) {
            if (mapper.selectByEventKey(eventKey) == null) throw duplicate;
        }
    }

    private String write(Object payload) {
        try {
            return objectMapper.writeValueAsString(payload);
        } catch (Exception e) {
            throw new IllegalStateException("Outbox payload serialization failed", e);
        }
    }
}
