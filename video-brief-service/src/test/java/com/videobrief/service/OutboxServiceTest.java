package com.videobrief.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.model.entity.MessageOutbox;
import com.videobrief.service.mapper.MessageOutboxMapper;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentCaptor.forClass;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;

class OutboxServiceTest {
    @Test
    void eventKeyIsDeterministicAndIsCarriedByPayload() {
        MessageOutboxMapper mapper = mock(MessageOutboxMapper.class);
        OutboxService service = new OutboxService(mapper, new ObjectMapper().findAndRegisterModules());

        String first = service.enqueueParse(7L, 8L, 3, "PARSE_RETRY", "MANUAL", "video.analysis");
        String second = service.eventKey(OutboxService.PARSE_AGGREGATE, 7L, "PARSE_RETRY", 3);

        assertEquals(first, second);
        var captor = forClass(MessageOutbox.class);
        verify(mapper).insert(captor.capture());
        assertEquals("PENDING", captor.getValue().getStatus());
        assertTrue(captor.getValue().getPayloadJson().contains(first));
    }
}
