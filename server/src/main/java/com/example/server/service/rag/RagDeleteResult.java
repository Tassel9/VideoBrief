package com.example.server.service.rag;

import lombok.Data;

@Data
public class RagDeleteResult {
    private Long mediaId;
    private boolean vectorDeleted;
    private boolean chunkDeleted;
    private boolean success;
    private String errorMessage;
}
