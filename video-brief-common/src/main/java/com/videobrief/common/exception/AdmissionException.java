package com.videobrief.common.exception;

import lombok.Getter;

@Getter
public class AdmissionException extends RuntimeException {
    private final int httpStatus;
    private final String reason;
    private final long retryAfterSeconds;

    public AdmissionException(int httpStatus, String reason, String message, long retryAfterSeconds) {
        super(message);
        this.httpStatus = httpStatus;
        this.reason = reason;
        this.retryAfterSeconds = Math.max(1, retryAfterSeconds);
    }
}
