package com.videobrief.service.config;

import com.videobrief.model.message.VideoParseRequestedV2;
import org.junit.jupiter.api.Test;
import org.springframework.amqp.core.MessageProperties;
import org.springframework.amqp.support.converter.MessageConverter;

import java.time.LocalDateTime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;

class VideoMessageConverterTest {

    private final MessageConverter converter = new VideoAnalysisQueueConfig().videoMessageConverter();

    @Test
    void acceptsVersionedMessageFromNarrowAllowedList() {
        VideoParseRequestedV2 request = new VideoParseRequestedV2(
                2, 11L, 22L, "UPLOAD", "idem", LocalDateTime.now());

        Object decoded = converter.fromMessage(converter.toMessage(request, new MessageProperties()));

        VideoParseRequestedV2 value = assertInstanceOf(VideoParseRequestedV2.class, decoded);
        assertEquals(11L, value.getTaskId());
    }

    @Test
    void remainsCompatibleWithLegacyLongTaskId() {
        Object decoded = converter.fromMessage(converter.toMessage(17L, new MessageProperties()));
        assertEquals(17L, decoded);
    }
}
