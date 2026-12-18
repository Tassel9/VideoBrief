package com.example.server.service.rag;

public record VectorSearchHit(String vectorId, int chunkIndex, double score, String content) {
}
