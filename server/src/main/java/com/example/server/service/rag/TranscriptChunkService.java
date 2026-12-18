package com.example.server.service.rag;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.List;

@Service
public class TranscriptChunkService {

    @Value("${rag.chunk-size:700}")
    private int chunkSize;

    @Value("${rag.chunk-overlap:100}")
    private int chunkOverlap;

    public List<TranscriptChunk> split(String transcript) {
        String cleaned = clean(transcript);
        if (cleaned.isBlank() || cleaned.startsWith("❌")) {
            return List.of();
        }

        List<TranscriptChunk> chunks = new ArrayList<>();
        int start = 0;
        int index = 0;
        while (start < cleaned.length()) {
            int end = Math.min(start + chunkSize, cleaned.length());
            if (end < cleaned.length()) {
                end = adjustEnd(cleaned, start, end);
            }

            String content = cleaned.substring(start, end).trim();
            if (content.length() >= 80) {
                chunks.add(new TranscriptChunk(index++, content));
            }

            if (end >= cleaned.length()) {
                break;
            }
            int nextStart = Math.max(0, end - chunkOverlap);
            start = nextStart <= start ? end : nextStart;
        }
        return chunks;
    }

    private String clean(String transcript) {
        if (transcript == null) return "";
        return transcript
                .replace('\r', '\n')
                .replaceAll("[ \\t]+", " ")
                .replaceAll("\\n{3,}", "\n\n")
                .trim();
    }

    private int adjustEnd(String text, int start, int end) {
        int lowerBound = Math.max(start + chunkSize - 140, start);
        for (int i = end - 1; i >= lowerBound; i--) {
            char c = text.charAt(i);
            if (c == '。' || c == '！' || c == '？' || c == '\n' || c == ';' || c == '；') {
                return i + 1;
            }
        }
        return end;
    }
}
