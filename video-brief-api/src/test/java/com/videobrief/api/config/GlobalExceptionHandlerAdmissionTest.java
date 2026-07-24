package com.videobrief.api.config;

import com.videobrief.common.exception.AdmissionException;
import com.videobrief.common.exception.BizException;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;

class GlobalExceptionHandlerAdmissionTest {
    @Test
    void mapsAdmissionReasonAndRetryAfter() {
        var response = new GlobalExceptionHandler().handleAdmissionException(
                new AdmissionException(429, "USER_RATE_LIMIT", "too fast", 3));

        assertEquals(429, response.getStatusCode().value());
        assertEquals("3", response.getHeaders().getFirst("Retry-After"));
        assertEquals("USER_RATE_LIMIT", response.getBody().getData().getReason());
    }

    @Test
    void mapsInsufficientStorageWithoutCollapsingToBadRequest() {
        assertEquals(507, new GlobalExceptionHandler()
                .handleBizException(new BizException(507, "disk full")).getStatusCode().value());
    }
}
