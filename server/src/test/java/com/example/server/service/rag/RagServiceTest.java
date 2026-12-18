package com.example.server.service.rag;

import com.example.server.dto.rag.RagChatRequest;
import com.example.server.dto.rag.RagChatResponse;
import com.example.server.entity.MediaFile;
import com.example.server.mapper.MediaFileMapper;
import com.example.server.utils.DeepSeekUtils;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class RagServiceTest {

    @Mock
    private MediaFileMapper mediaFileMapper;

    @Mock
    private RagIndexService ragIndexService;

    @Mock
    private EmbeddingClient embeddingClient;

    @Mock
    private VectorStoreService vectorStoreService;

    @Mock
    private DeepSeekUtils deepSeekUtils;

    private RagService service;

    @BeforeEach
    void setUp() {
        service = new RagService(mediaFileMapper, ragIndexService, embeddingClient, vectorStoreService, deepSeekUtils);
        ReflectionTestUtils.setField(service, "defaultTopK", 5);
        ReflectionTestUtils.setField(service, "minScore", 0.3d);
    }

    @Test
    void chatRejectsMediaBeforeIndexReady() {
        MediaFile media = media(1L, 7L, RagIndexStatus.INDEXING);
        when(mediaFileMapper.selectById(1L)).thenReturn(media);

        RagBusinessException error = assertThrows(RagBusinessException.class, () -> service.chat(request()));

        assertEquals(409, error.getHttpStatus());
        assertEquals(RagIndexStatus.INDEXING, error.getRagStatus());
        verifyNoInteractions(embeddingClient, vectorStoreService, deepSeekUtils);
    }

    @Test
    void chatRetrievesCitationsAndUsesGroundedPrompt() {
        MediaFile media = media(1L, 7L, RagIndexStatus.INDEXED);
        float[] queryVector = new float[] {0.1f, 0.2f, 0.3f};
        when(mediaFileMapper.selectById(1L)).thenReturn(media);
        when(embeddingClient.embed("What does this video say about queues?"))
                .thenReturn(new EmbeddingResult(queryVector, "test-embedding", 3));
        when(vectorStoreService.search(queryVector, 1L, 7L, 5))
                .thenReturn(List.of(
                        new VectorSearchHit("v1", 2, 0.84, "Queues decouple long running video analysis."),
                        new VectorSearchHit("v2", 3, 0.12, "This low score hit should be filtered.")
                ));
        when(deepSeekUtils.chat(org.mockito.ArgumentMatchers.anyString(), org.mockito.ArgumentMatchers.contains("[片段 2")))
                .thenReturn("Answer based on chunk 2.");

        RagChatResponse response = service.chat(request());

        assertEquals(1L, response.getMediaId());
        assertEquals("Answer based on chunk 2.", response.getAnswer());
        assertEquals(1, response.getCitations().size());
        assertEquals(2, response.getCitations().get(0).getChunkIndex());
        assertTrue(response.getCitations().get(0).getContent().contains("Queues decouple"));
        verify(ragIndexService).verifyOwner(media, 7L);
        verify(vectorStoreService).search(queryVector, 1L, 7L, 5);
    }

    private RagChatRequest request() {
        RagChatRequest request = new RagChatRequest();
        request.setMediaId(1L);
        request.setUserId(7L);
        request.setQuestion("What does this video say about queues?");
        return request;
    }

    private MediaFile media(Long mediaId, Long userId, String ragStatus) {
        MediaFile media = new MediaFile();
        media.setId(mediaId);
        media.setUserId(userId);
        media.setRagIndexStatus(ragStatus);
        return media;
    }
}
