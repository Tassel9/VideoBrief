package com.example.server.service.rag.impl;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class QdrantVectorStoreServiceTest {

    @Test
    void validateCollectionConfigAcceptsMatchingDefaultVector() {
        assertDoesNotThrow(() -> QdrantVectorStoreService.validateCollectionConfig(collectionJson(1024, "Cosine"), 1024));
    }

    @Test
    void validateCollectionConfigRejectsDimensionMismatch() {
        IllegalStateException error = assertThrows(IllegalStateException.class,
                () -> QdrantVectorStoreService.validateCollectionConfig(collectionJson(768, "Cosine"), 1024));

        assertTrue(error.getMessage().contains("Expected 1024 but found 768"));
    }

    @Test
    void validateCollectionConfigRejectsDistanceMismatch() {
        IllegalStateException error = assertThrows(IllegalStateException.class,
                () -> QdrantVectorStoreService.validateCollectionConfig(collectionJson(1024, "Dot"), 1024));

        assertTrue(error.getMessage().contains("distance mismatch"));
    }

    @Test
    void validateCollectionConfigAcceptsSingleNamedVector() {
        String json = """
                {
                  "result": {
                    "config": {
                      "params": {
                        "vectors": {
                          "text": {
                            "size": 1024,
                            "distance": "Cosine"
                          }
                        }
                      }
                    }
                  }
                }
                """;

        assertDoesNotThrow(() -> QdrantVectorStoreService.validateCollectionConfig(json, 1024));
    }

    private String collectionJson(int size, String distance) {
        return """
                {
                  "result": {
                    "config": {
                      "params": {
                        "vectors": {
                          "size": %d,
                          "distance": "%s"
                        }
                      }
                    }
                  }
                }
                """.formatted(size, distance);
    }
}
