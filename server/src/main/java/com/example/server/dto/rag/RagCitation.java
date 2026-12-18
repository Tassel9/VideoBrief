package com.example.server.dto.rag;

import lombok.Data;

@Data
public class RagCitation {
    private Integer chunkIndex;
    private Double score;
    private String content;
}
