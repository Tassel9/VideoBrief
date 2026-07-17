package com.videobrief.worker.outbox;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.MessageOutbox;
import com.videobrief.model.message.VideoParseRequestedV2;
import com.videobrief.service.config.OutboxProperties;
import com.videobrief.service.mapper.MessageOutboxMapper;
import org.junit.jupiter.api.Test;
import org.springframework.amqp.rabbit.connection.CorrelationData;
import org.springframework.amqp.rabbit.core.RabbitTemplate;

import java.time.LocalDateTime;

import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class OutboxPublisherIntegrationTest {
    @Test
    void ackWithoutReturnMarksEventPublished() throws Exception {
        MessageOutboxMapper mapper = mock(MessageOutboxMapper.class);
        RabbitTemplate rabbit = mock(RabbitTemplate.class);
        ObjectMapper json = new ObjectMapper().findAndRegisterModules();
        OutboxProperties properties = new OutboxProperties();
        MessageOutbox candidate = row(json);
        MessageOutbox claimed = row(json);
        claimed.setVersion(1);
        when(mapper.claim(eq(1L), eq(0), anyString(), eq(60))).thenAnswer(invocation -> {
            claimed.setLeaseOwner(invocation.getArgument(2));
            return 1;
        });
        when(mapper.selectById(1L)).thenReturn(claimed);
        doAnswer(invocation -> {
            CorrelationData correlation = invocation.getArgument(3);
            correlation.getFuture().complete(new CorrelationData.Confirm(true, null));
            return null;
        }).when(rabbit).convertAndSend(anyString(), anyString(),
                isA(VideoParseRequestedV2.class), any(CorrelationData.class));
        when(mapper.markPublished(eq(1L), anyString(), eq(1))).thenReturn(1);
        OutboxPublisher publisher = new OutboxPublisher(mapper, rabbit, json, properties);

        publisher.publishOne(candidate);

        verify(mapper).markPublished(eq(1L), eq(claimed.getLeaseOwner()), eq(1));
        verify(mapper, never()).markFailed(anyLong(), anyString(), anyInt(), anyInt(), anyString());
    }

    private MessageOutbox row(ObjectMapper json) throws Exception {
        MessageOutbox row = new MessageOutbox();
        row.setId(1L);
        row.setEventKey("a".repeat(64));
        row.setAggregateType("PARSE_TASK");
        row.setAggregateId(7L);
        row.setAggregateVersion(0);
        row.setEventType("PARSE_CREATED");
        row.setExchangeName("video.analysis.exchange");
        row.setRoutingKey("video.analysis");
        row.setPayloadJson(json.writeValueAsString(VideoParseRequestedV2.of(7L, 8L,
                "CREATE", "a".repeat(64))));
        row.setStatus("PENDING");
        row.setAttemptCount(0);
        row.setNextAttemptAt(LocalDateTime.now());
        row.setVersion(0);
        return row;
    }
}
