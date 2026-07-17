package com.videobrief.service.sms;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;

import static org.assertj.core.api.Assertions.assertThat;

class SmsProfileIsolationTest {
    @Test
    void localMockExistsOnlyInLocalProfile() {
        new ApplicationContextRunner()
                .withPropertyValues("spring.profiles.active=local", "videobrief.sms.mode=mock",
                        "videobrief.sms.mock-code=654321")
                .withUserConfiguration(LocalMockSmsSender.class)
                .run(context -> {
                    assertThat(context).hasSingleBean(SmsSender.class);
                    assertThat(context.getBean(SmsSender.class).send("13900000000").code())
                            .isEqualTo("654321");
                });
    }

    @Test
    void productionProfileCannotCreateMockSender() {
        new ApplicationContextRunner()
                .withPropertyValues("spring.profiles.active=production", "videobrief.sms.mode=mock")
                .withUserConfiguration(LocalMockSmsSender.class)
                .run(context -> assertThat(context).doesNotHaveBean(SmsSender.class));
    }
}
