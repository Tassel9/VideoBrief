package com.example.server.service.rag;

public record EmbeddingResult(float[] vector, String model, int dimension) {
}
