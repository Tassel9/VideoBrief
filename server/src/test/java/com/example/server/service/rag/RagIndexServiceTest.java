package com.example.server.service.rag;

import com.baomidou.mybatisplus.core.conditions.query.QueryWrapper;
import com.example.server.dto.rag.RagIndexResponse;
import com.example.server.entity.MediaChunk;
import com.example.server.entity.MediaFile;
import com.example.server.mapper.MediaChunkMapper;
import com.example.server.mapper.MediaFileMapper;
import com.example.server.service.MediaListCacheService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class RagIndexServiceTest {

    @Mock
    private MediaFileMapper mediaFileMapper;

    @Mock
    private MediaChunkMapper mediaChunkMapper;

    @Mock
    private TranscriptChunkService transcriptChunkService;

    @Mock
    private EmbeddingClient embeddingClient;

    @Mock
    private VectorStoreService vectorStoreService;

    @Mock
    private MediaListCacheService mediaListCacheService;

    private RagIndexService service;

    @BeforeEach
    void setUp() {
        service = new RagIndexService(
                mediaFileMapper,
                mediaChunkMapper,
                transcriptChunkService,
                embeddingClient,
                vectorStoreService,
                mediaListCacheService
        );
    }

    @Test
    void indexMediaStoresChunksAndEvictsCacheOnSuccess() {
        MediaFile media = media(1L, 7L, null, "valid transcript");
        when(mediaFileMapper.selectById(1L)).thenReturn(media);
        when(embeddingClient.model()).thenReturn("bge-m3");
        when(embeddingClient.dimension()).thenReturn(3);
        when(transcriptChunkService.split("valid transcript"))
                .thenReturn(List.of(
                        new TranscriptChunk(0, "first searchable transcript chunk"),
                        new TranscriptChunk(1, "second searchable transcript chunk")
                ));
        when(embeddingClient.embedBatch(List.of(
                "first searchable transcript chunk",
                "second searchable transcript chunk"
        ))).thenReturn(List.of(
                new EmbeddingResult(new float[] {0.1f, 0.2f, 0.3f}, "bge-m3", 3),
                new EmbeddingResult(new float[] {0.4f, 0.5f, 0.6f}, "bge-m3", 3)
        ));

        RagIndexResponse response = service.indexMedia(1L, false);

        assertEquals(RagIndexStatus.INDEXED, response.getStatus());
        assertEquals(2, response.getChunkCount());
        assertEquals("", response.getError());
        verify(vectorStoreService).deleteByMediaId(1L);
        verify(vectorStoreService).ensureCollection(3);
        verify(vectorStoreService).upsert(eq(media), anyList(), anyList());
        verify(mediaChunkMapper, times(2)).insert(any(MediaChunk.class));
        verify(mediaListCacheService, times(2)).evictUserList(7L);
    }

    @Test
    void indexMediaMarksFailedAndEvictsCacheWhenEmbeddingFails() {
        MediaFile media = media(1L, 7L, null, "valid transcript");
        when(mediaFileMapper.selectById(1L)).thenReturn(media);
        when(embeddingClient.model()).thenReturn("bge-m3");
        when(embeddingClient.dimension()).thenReturn(3);
        when(transcriptChunkService.split("valid transcript"))
                .thenReturn(List.of(new TranscriptChunk(0, "first searchable transcript chunk")));
        when(embeddingClient.embedBatch(List.of("first searchable transcript chunk")))
                .thenThrow(new IllegalStateException("embedding unavailable"));

        RagIndexResponse response = service.indexMedia(1L, false);

        assertEquals(RagIndexStatus.FAILED, response.getStatus());
        assertTrue(response.getError().contains("embedding unavailable"));
        verify(vectorStoreService, times(2)).deleteByMediaId(1L);
        verify(vectorStoreService, never()).ensureCollection(3);
        verify(mediaListCacheService, times(2)).evictUserList(7L);
    }

    @Test
    void indexMediaMarksFailedWhenTranscriptIsInvalid() {
        MediaFile media = media(1L, 7L, null, "   ");
        when(mediaFileMapper.selectById(1L)).thenReturn(media);

        RagIndexResponse response = service.indexMedia(1L, false);

        assertEquals(RagIndexStatus.FAILED, response.getStatus());
        assertEquals("视频尚未生成有效转写文本", response.getError());
        verify(mediaListCacheService).evictUserList(7L);
        verifyNoInteractions(transcriptChunkService, vectorStoreService);
    }

    @Test
    void indexMediaDoesNotRepeatWhenAlreadyIndexing() {
        MediaFile media = media(1L, 7L, RagIndexStatus.INDEXING, "valid transcript");
        when(mediaFileMapper.selectById(1L)).thenReturn(media);

        RagIndexResponse response = service.indexMedia(1L, false);

        assertEquals(RagIndexStatus.INDEXING, response.getStatus());
        assertEquals("索引正在构建", response.getMessage());
        verifyNoInteractions(transcriptChunkService, embeddingClient, vectorStoreService, mediaListCacheService);
        verify(mediaFileMapper, never()).updateById(any(MediaFile.class));
    }

    @Test
    void deleteIndexReturnsVisibleFailureWhenVectorDeleteFails() {
        MediaFile media = media(1L, 7L, RagIndexStatus.INDEXED, "valid transcript");
        when(mediaFileMapper.selectById(1L)).thenReturn(media);
        doThrow(new IllegalStateException("qdrant timeout"))
                .when(vectorStoreService).deleteByMediaId(1L);

        RagDeleteResult result = service.deleteIndex(1L);

        assertFalse(result.isSuccess());
        assertFalse(result.isVectorDeleted());
        assertFalse(result.isChunkDeleted());
        assertTrue(result.getErrorMessage().contains("qdrant timeout"));
        verify(mediaChunkMapper, never()).delete(any(QueryWrapper.class));
        verify(mediaListCacheService).evictUserList(7L);
    }

    private MediaFile media(Long mediaId, Long userId, String ragStatus, String transcriptText) {
        MediaFile media = new MediaFile();
        media.setId(mediaId);
        media.setUserId(userId);
        media.setRagIndexStatus(ragStatus);
        media.setTranscriptText(transcriptText);
        return media;
    }
}
