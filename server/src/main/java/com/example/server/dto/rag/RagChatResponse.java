package com.example.server.dto.rag;

import lombok.Data;

import java.util.List;

@Data
public class RagChatResponse {
    private Long mediaId;
    private String answer;
    private List<RagCitation> citations;
}
