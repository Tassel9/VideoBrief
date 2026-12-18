package com.example.server.service.rag;

public final class RagIndexStatus {
    public static final String NOT_INDEXED = "NOT_INDEXED";
    public static final String INDEXING = "INDEXING";
    public static final String INDEXED = "INDEXED";
    public static final String FAILED = "FAILED";

    private RagIndexStatus() {
    }
}
