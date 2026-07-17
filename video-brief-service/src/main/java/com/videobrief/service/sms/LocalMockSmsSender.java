package com.videobrief.service.sms;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;

@Component
@Profile("local")
@ConditionalOnProperty(prefix = "videobrief.sms", name = "mode", havingValue = "mock")
public class LocalMockSmsSender implements SmsSender {
    private final String mockCode;

    public LocalMockSmsSender(@Value("${videobrief.sms.mock-code:123456}") String mockCode) {
        this.mockCode = mockCode;
    }

    @Override
    public Delivery send(String phone) {
        return new Delivery(mockCode, true);
    }
}
