package com.example.server.dto.rag;

import lombok.Data;

@Data
public class RagIndexResponse {
    private Long mediaId;
    private String status;
    private Integer chunkCount;
    private String embeddingModel;
    private Integer embeddingDimension;
    private String message;
    private String error;
}
