package com.example.server.service.rag;

import com.example.server.entity.MediaChunk;
import com.example.server.entity.MediaFile;

import java.util.List;

public interface VectorStoreService {
    void ensureCollection(int dimension);

    void upsert(MediaFile mediaFile, List<MediaChunk> chunks, List<EmbeddingResult> embeddings);

    List<VectorSearchHit> search(float[] queryVector, Long mediaId, Long userId, int topK);

    void deleteByMediaId(Long mediaId);
}
