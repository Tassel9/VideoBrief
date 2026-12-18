package com.example.server.service.rag;

import com.example.server.dto.rag.RagChatRequest;
import com.example.server.dto.rag.RagChatResponse;
import com.example.server.dto.rag.RagCitation;
import com.example.server.entity.MediaFile;
import com.example.server.mapper.MediaFileMapper;
import com.example.server.utils.DeepSeekUtils;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.List;

@Service
public class RagService {

    private final MediaFileMapper mediaFileMapper;
    private final RagIndexService ragIndexService;
    private final EmbeddingClient embeddingClient;
    private final VectorStoreService vectorStoreService;
    private final DeepSeekUtils deepSeekUtils;

    @Value("${rag.top-k:5}")
    private int defaultTopK;

    @Value("${rag.min-score:0.3}")
    private double minScore;

    public RagService(MediaFileMapper mediaFileMapper,
                      RagIndexService ragIndexService,
                      EmbeddingClient embeddingClient,
                      VectorStoreService vectorStoreService,
                      DeepSeekUtils deepSeekUtils) {
        this.mediaFileMapper = mediaFileMapper;
        this.ragIndexService = ragIndexService;
        this.embeddingClient = embeddingClient;
        this.vectorStoreService = vectorStoreService;
        this.deepSeekUtils = deepSeekUtils;
    }

    public RagChatResponse chat(RagChatRequest request) {
        validateRequest(request);

        MediaFile media = mediaFileMapper.selectById(request.getMediaId());
        if (media == null) {
            throw new RagBusinessException(404, "视频不存在");
        }
        ragIndexService.verifyOwner(media, request.getUserId());

        String status = media.getRagIndexStatus();
        if (!RagIndexStatus.INDEXED.equals(status)) {
            throw new RagBusinessException(409, "RAG 索引尚未完成", status == null ? RagIndexStatus.NOT_INDEXED : status);
        }

        EmbeddingResult queryEmbedding = embeddingClient.embed(request.getQuestion().trim());
        int topK = request.getTopK() == null ? defaultTopK : Math.min(Math.max(request.getTopK(), 1), 10);
        List<VectorSearchHit> hits = vectorStoreService.search(queryEmbedding.vector(), media.getId(), media.getUserId(), topK);
        List<RagCitation> citations = toCitations(hits);

        String answer;
        if (citations.isEmpty()) {
            answer = "当前视频内容中没有找到足够依据回答这个问题。";
        } else {
            answer = deepSeekUtils.chat(buildSystemPrompt(), buildUserPrompt(request.getQuestion(), citations));
        }

        RagChatResponse response = new RagChatResponse();
        response.setMediaId(media.getId());
        response.setAnswer(answer);
        response.setCitations(citations);
        return response;
    }

    private void validateRequest(RagChatRequest request) {
        if (request == null) {
            throw new RagBusinessException(400, "请求体不能为空");
        }
        if (request.getMediaId() == null) {
            throw new RagBusinessException(400, "mediaId 不能为空");
        }
        if (request.getUserId() == null) {
            throw new RagBusinessException(400, "userId 不能为空");
        }
        if (request.getQuestion() == null || request.getQuestion().isBlank()) {
            throw new RagBusinessException(400, "问题不能为空");
        }
    }

    private List<RagCitation> toCitations(List<VectorSearchHit> hits) {
        List<RagCitation> citations = new ArrayList<>();
        for (VectorSearchHit hit : hits) {
            if (hit.score() < minScore) continue;
            RagCitation citation = new RagCitation();
            citation.setChunkIndex(hit.chunkIndex());
            citation.setScore(hit.score());
            citation.setContent(hit.content());
            citations.add(citation);
        }
        return citations;
    }

    private String buildSystemPrompt() {
        return """
                你是视频内容问答助手。
                你只能基于给定的引用片段回答。
                如果引用片段不足以回答问题，明确说明“当前视频内容中没有找到足够依据”。
                回答后列出使用到的片段编号。
                不要编造视频中没有出现的信息。
                直接输出 Markdown。
                """;
    }

    private String buildUserPrompt(String question, List<RagCitation> citations) {
        StringBuilder prompt = new StringBuilder();
        prompt.append("用户问题：\n").append(question).append("\n\n");
        prompt.append("视频片段：\n");
        for (RagCitation citation : citations) {
            prompt.append("[片段 ")
                    .append(citation.getChunkIndex())
                    .append(" | score=")
                    .append(String.format("%.4f", citation.getScore()))
                    .append("]\n")
                    .append(citation.getContent())
                    .append("\n\n");
        }
        return prompt.toString();
    }
}
