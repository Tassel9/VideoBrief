package com.example.server.dto.rag;

import lombok.Data;

@Data
public class RagIndexRequest {
    private Long mediaId;
    private Long userId;
    private Boolean force;
}
