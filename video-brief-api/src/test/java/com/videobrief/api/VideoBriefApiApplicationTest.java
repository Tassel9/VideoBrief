package com.videobrief.api;

import org.junit.jupiter.api.Test;
import org.springframework.core.annotation.AnnotatedElementUtils;
import org.springframework.scheduling.annotation.EnableScheduling;

import static org.junit.jupiter.api.Assertions.assertTrue;

class VideoBriefApiApplicationTest {
    @Test
    void enablesScheduledPressureSnapshots() {
        assertTrue(AnnotatedElementUtils.hasAnnotation(
                VideoBriefApiApplication.class, EnableScheduling.class));
    }
}
