package com.example.server.dto.rag;

import lombok.Data;

import java.time.LocalDateTime;

@Data
public class RagStatusResponse {
    private Long mediaId;
    private String status;
    private String error;
    private Integer chunkCount;
    private String embeddingModel;
    private Integer embeddingDimension;
    private LocalDateTime indexedAt;
}
