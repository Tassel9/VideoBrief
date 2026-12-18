package com.example.server.service.rag;

public class RagBusinessException extends RuntimeException {

    private final int httpStatus;
    private final String ragStatus;

    public RagBusinessException(int httpStatus, String message) {
        this(httpStatus, message, null);
    }

    public RagBusinessException(int httpStatus, String message, String ragStatus) {
        super(message);
        this.httpStatus = httpStatus;
        this.ragStatus = ragStatus;
    }

    public int getHttpStatus() {
        return httpStatus;
    }

    public String getRagStatus() {
        return ragStatus;
    }
}
