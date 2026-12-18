package com.example.server.dto.rag;

import lombok.Data;

@Data
public class RagChatRequest {
    private Long mediaId;
    private Long userId;
    private String question;
    private Integer topK;
}
