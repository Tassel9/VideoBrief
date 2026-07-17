package com.videobrief.worker.outbox;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.MessageOutbox;
import com.videobrief.model.message.VideoParseRequestedV2;
import com.videobrief.service.config.OutboxProperties;
import com.videobrief.service.mapper.MessageOutboxMapper;
import org.junit.jupiter.api.Test;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.ReturnedMessage;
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
        when(mapper.selectClaimedById(1L)).thenReturn(claimed);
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

    @Test
    void brokerNackReturnsClaimedEventToPending() throws Exception {
        Fixture fixture = fixture();
        doAnswer(invocation -> {
            CorrelationData correlation = invocation.getArgument(3);
            correlation.getFuture().complete(new CorrelationData.Confirm(false, "broker unavailable"));
            return null;
        }).when(fixture.rabbit()).convertAndSend(anyString(), anyString(),
                isA(VideoParseRequestedV2.class), any(CorrelationData.class));

        fixture.publisher().publishOne(fixture.candidate());

        verify(fixture.mapper()).markFailed(eq(1L), anyString(), eq(1), anyInt(),
                contains("broker nack"));
        verify(fixture.mapper(), never()).markPublished(anyLong(), anyString(), anyInt());
    }

    @Test
    void mandatoryReturnIsNeverMarkedPublished() throws Exception {
        Fixture fixture = fixture();
        doAnswer(invocation -> {
            CorrelationData correlation = invocation.getArgument(3);
            correlation.setReturned(new ReturnedMessage(new Message(new byte[0]),
                    312, "NO_ROUTE", "video.analysis.exchange", "missing.route"));
            correlation.getFuture().complete(new CorrelationData.Confirm(true, null));
            return null;
        }).when(fixture.rabbit()).convertAndSend(anyString(), anyString(),
                isA(VideoParseRequestedV2.class), any(CorrelationData.class));

        fixture.publisher().publishOne(fixture.candidate());

        verify(fixture.mapper()).markFailed(eq(1L), anyString(), eq(1), anyInt(),
                contains("message returned"));
        verify(fixture.mapper(), never()).markPublished(anyLong(), anyString(), anyInt());
    }

    @Test
    void confirmTimeoutReturnsClaimedEventToPending() throws Exception {
        Fixture fixture = fixture();
        fixture.properties().setConfirmTimeoutSeconds(0);

        fixture.publisher().publishOne(fixture.candidate());

        verify(fixture.mapper()).markFailed(eq(1L), anyString(), eq(1), anyInt(), anyString());
        verify(fixture.mapper(), never()).markPublished(anyLong(), anyString(), anyInt());
    }

    private Fixture fixture() throws Exception {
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
        when(mapper.selectClaimedById(1L)).thenReturn(claimed);
        when(mapper.markFailed(eq(1L), anyString(), eq(1), anyInt(), anyString())).thenReturn(1);
        return new Fixture(mapper, rabbit, properties, candidate,
                new OutboxPublisher(mapper, rabbit, json, properties));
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

    private record Fixture(MessageOutboxMapper mapper, RabbitTemplate rabbit,
                           OutboxProperties properties, MessageOutbox candidate,
                           OutboxPublisher publisher) {
    }
}
