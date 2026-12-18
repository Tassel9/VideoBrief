package com.example.server.service.rag;

import com.baomidou.mybatisplus.core.conditions.query.QueryWrapper;
import com.example.server.dto.rag.RagIndexResponse;
import com.example.server.entity.MediaChunk;
import com.example.server.entity.MediaFile;
import com.example.server.mapper.MediaChunkMapper;
import com.example.server.mapper.MediaFileMapper;
import com.example.server.service.MediaListCacheService;
import org.springframework.scheduling.annotation.Async;
import org.springframework.stereotype.Service;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.UUID;

@Service
public class RagIndexService {

    private final MediaFileMapper mediaFileMapper;
    private final MediaChunkMapper mediaChunkMapper;
    private final TranscriptChunkService transcriptChunkService;
    private final EmbeddingClient embeddingClient;
    private final VectorStoreService vectorStoreService;
    private final MediaListCacheService mediaListCacheService;

    public RagIndexService(MediaFileMapper mediaFileMapper,
                           MediaChunkMapper mediaChunkMapper,
                           TranscriptChunkService transcriptChunkService,
                           EmbeddingClient embeddingClient,
                           VectorStoreService vectorStoreService,
                           MediaListCacheService mediaListCacheService) {
        this.mediaFileMapper = mediaFileMapper;
        this.mediaChunkMapper = mediaChunkMapper;
        this.transcriptChunkService = transcriptChunkService;
        this.embeddingClient = embeddingClient;
        this.vectorStoreService = vectorStoreService;
        this.mediaListCacheService = mediaListCacheService;
    }

    @Async("aiTaskExecutor")
    public void indexMediaAsync(Long mediaId, boolean force) {
        try {
            indexMedia(mediaId, force);
        } catch (Exception e) {
            System.err.println("[RAG] 异步索引失败 mediaId=" + mediaId + ": " + e.getMessage());
        }
    }

    public RagIndexResponse indexMedia(Long mediaId, boolean force) {
        MediaFile media = mediaFileMapper.selectById(mediaId);
        if (media == null) {
            throw new RagBusinessException(404, "视频不存在");
        }
        if (!hasValidTranscript(media.getTranscriptText())) {
            markFailed(media, "视频尚未生成有效转写文本");
            return response(media, "视频尚未生成有效转写文本");
        }

        String currentStatus = normalizeStatus(media.getRagIndexStatus());
        if (RagIndexStatus.INDEXING.equals(currentStatus)) {
            return response(media, "索引正在构建");
        }
        if (!force && RagIndexStatus.INDEXED.equals(currentStatus)
                && embeddingClient.model().equals(media.getEmbeddingModel())
                && media.getEmbeddingDimension() != null
                && media.getEmbeddingDimension() == embeddingClient.dimension()
                && media.getRagChunkCount() != null
                && media.getRagChunkCount() > 0) {
            return response(media, "索引已存在");
        }

        markIndexing(media);
        try {
            cleanupExisting(media.getId());

            List<TranscriptChunk> transcriptChunks = transcriptChunkService.split(media.getTranscriptText());
            if (transcriptChunks.isEmpty()) {
                throw new IllegalStateException("转写文本过短或不可索引");
            }

            List<String> texts = transcriptChunks.stream().map(TranscriptChunk::content).toList();
            List<EmbeddingResult> embeddings = embeddingClient.embedBatch(texts);
            if (embeddings.size() != transcriptChunks.size()) {
                throw new IllegalStateException("Embedding 返回数量不匹配");
            }

            vectorStoreService.ensureCollection(embeddingClient.dimension());

            List<MediaChunk> chunks = new ArrayList<>();
            for (TranscriptChunk transcriptChunk : transcriptChunks) {
                MediaChunk chunk = new MediaChunk();
                chunk.setMediaId(media.getId());
                chunk.setUserId(media.getUserId());
                chunk.setChunkIndex(transcriptChunk.chunkIndex());
                chunk.setContent(transcriptChunk.content());
                chunk.setContentHash(sha256(transcriptChunk.content()));
                chunk.setVectorId(UUID.randomUUID().toString());
                chunk.setEmbeddingModel(embeddingClient.model());
                chunk.setEmbeddingDimension(embeddingClient.dimension());
                chunks.add(chunk);
            }

            vectorStoreService.upsert(media, chunks, embeddings);
            for (MediaChunk chunk : chunks) {
                mediaChunkMapper.insert(chunk);
            }

            media.setRagIndexStatus(RagIndexStatus.INDEXED);
            media.setRagIndexError("");
            media.setRagIndexedAt(LocalDateTime.now());
            media.setRagChunkCount(chunks.size());
            media.setEmbeddingModel(embeddingClient.model());
            media.setEmbeddingDimension(embeddingClient.dimension());
            mediaFileMapper.updateById(media);
            evictMediaList(media);

            return response(media, "索引完成");
        } catch (Exception e) {
            cleanupExistingQuietly(media.getId());
            markFailed(media, shortError(e));
            return response(media, shortError(e));
        }
    }

    public RagIndexResponse indexMediaForUser(Long mediaId, Long userId, boolean force) {
        MediaFile media = mediaFileMapper.selectById(mediaId);
        if (media == null) {
            throw new RagBusinessException(404, "视频不存在");
        }
        verifyOwner(media, userId);
        return indexMedia(mediaId, force);
    }

    public RagDeleteResult deleteIndex(Long mediaId) {
        RagDeleteResult result = new RagDeleteResult();
        result.setMediaId(mediaId);
        MediaFile media = mediaFileMapper.selectById(mediaId);
        try {
            vectorStoreService.deleteByMediaId(mediaId);
            result.setVectorDeleted(true);
            mediaChunkMapper.delete(new QueryWrapper<MediaChunk>().eq("media_id", mediaId));
            result.setChunkDeleted(true);
            if (media != null) {
                media.setRagIndexStatus(RagIndexStatus.NOT_INDEXED);
                media.setRagIndexError("");
                media.setRagChunkCount(0);
                media.setRagIndexedAt(null);
                mediaFileMapper.updateById(media);
                evictMediaList(media);
            }
            result.setSuccess(true);
        } catch (Exception e) {
            result.setSuccess(false);
            result.setErrorMessage(shortError(e));
            if (media != null) {
                evictMediaList(media);
            }
            System.err.println("[RAG] 删除索引失败 mediaId=" + mediaId + ": " + e.getMessage());
        }
        return result;
    }

    public RagIndexResponse status(Long mediaId, Long userId) {
        MediaFile media = mediaFileMapper.selectById(mediaId);
        if (media == null) {
            throw new RagBusinessException(404, "视频不存在");
        }
        verifyOwner(media, userId);
        return response(media, "ok");
    }

    public void verifyOwner(MediaFile media, Long userId) {
        if (userId == null) {
            throw new RagBusinessException(400, "userId 不能为空");
        }
        if (media.getUserId() == null || !media.getUserId().equals(userId)) {
            throw new RagBusinessException(403, "无权访问该视频");
        }
    }

    private void cleanupExisting(Long mediaId) {
        vectorStoreService.deleteByMediaId(mediaId);
        mediaChunkMapper.delete(new QueryWrapper<MediaChunk>().eq("media_id", mediaId));
    }

    private void cleanupExistingQuietly(Long mediaId) {
        try {
            cleanupExisting(mediaId);
        } catch (Exception ignored) {
        }
    }

    private void markIndexing(MediaFile media) {
        media.setRagIndexStatus(RagIndexStatus.INDEXING);
        media.setRagIndexError("");
        media.setEmbeddingModel(embeddingClient.model());
        media.setEmbeddingDimension(embeddingClient.dimension());
        mediaFileMapper.updateById(media);
        evictMediaList(media);
    }

    private void markFailed(MediaFile media, String error) {
        media.setRagIndexStatus(RagIndexStatus.FAILED);
        media.setRagIndexError(error);
        media.setRagChunkCount(0);
        media.setEmbeddingModel(embeddingClient.model());
        media.setEmbeddingDimension(embeddingClient.dimension());
        mediaFileMapper.updateById(media);
        evictMediaList(media);
    }

    private RagIndexResponse response(MediaFile media, String message) {
        RagIndexResponse response = new RagIndexResponse();
        response.setMediaId(media.getId());
        response.setStatus(normalizeStatus(media.getRagIndexStatus()));
        response.setChunkCount(media.getRagChunkCount());
        response.setEmbeddingModel(media.getEmbeddingModel());
        response.setEmbeddingDimension(media.getEmbeddingDimension());
        response.setMessage(message);
        response.setError(media.getRagIndexError());
        return response;
    }

    private void evictMediaList(MediaFile media) {
        mediaListCacheService.evictUserList(media == null ? null : media.getUserId());
    }

    private String normalizeStatus(String status) {
        return status == null || status.isBlank() ? RagIndexStatus.NOT_INDEXED : status;
    }

    private boolean hasValidTranscript(String text) {
        return text != null && !text.isBlank() && !text.trim().startsWith("❌");
    }

    private String shortError(Exception e) {
        String message = e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
        return message.length() > 500 ? message.substring(0, 500) : message;
    }

    private String sha256(String content) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        byte[] hashed = digest.digest(content.getBytes(StandardCharsets.UTF_8));
        return HexFormat.of().formatHex(hashed);
    }
}
