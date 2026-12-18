package com.example.server.service.rag;

import java.util.List;

public interface EmbeddingClient {
    EmbeddingResult embed(String text);

    List<EmbeddingResult> embedBatch(List<String> texts);

    String model();

    int dimension();
}
