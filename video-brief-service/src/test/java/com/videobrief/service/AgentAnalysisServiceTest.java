package com.videobrief.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.videobrief.common.exception.BizException;
import com.videobrief.model.entity.AgentRun;
import com.videobrief.model.entity.UserVideo;
import com.videobrief.model.entity.VideoContextSegment;
import com.videobrief.model.message.AgentRunMessage;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.AgentRunMapper;
import com.videobrief.service.mapper.StructuredArtifactMapper;
import com.videobrief.service.mapper.UserVideoMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import com.videobrief.service.mapper.VideoContextSegmentMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.transaction.TransactionStatus;

import java.util.function.Consumer;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class AgentAnalysisServiceTest {

    @Mock private UserVideoMapper userVideoMapper;
    @Mock private VideoAnalysisTaskMapper taskMapper;
    @Mock private AgentRunMapper runMapper;
    @Mock private StructuredArtifactMapper artifactMapper;
    @Mock private VideoContextSegmentMapper contextMapper;
    @Mock private AnalysisProperties properties;
    @Mock private TransactionTemplate transactionTemplate;
    @Mock private OutboxService outboxService;

    private AgentAnalysisService service;

    @BeforeEach
    void setUp() {
        service = new AgentAnalysisService(userVideoMapper, taskMapper, runMapper, artifactMapper,
                contextMapper, new ObjectMapper(), properties, transactionTemplate, outboxService);
        org.mockito.Mockito.lenient().doAnswer(invocation -> {
            Consumer<TransactionStatus> action = invocation.getArgument(0);
            action.accept(org.mockito.Mockito.mock(TransactionStatus.class));
            return null;
        }).when(transactionTemplate).executeWithoutResult(any());
    }

    @Test
    void retryUsesVersionedCasBeforePublishingAgentMessage() {
        prepareFailedRun();
        when(runMapper.resetForRetry(20L, 3)).thenReturn(1);
        when(contextMapper.selectByFileId(30L)).thenReturn(List.of(new VideoContextSegment()));

        service.retry(10L, 40L, 20L);

        verify(runMapper).resetForRetry(20L, 3);
        verify(outboxService).enqueueAgent(eq(20L), eq(4), eq("AGENT_MANUAL_RETRY"),
                eq("MANUAL_RETRY"), eq(VideoAnalysisQueueConfig.AGENT_ROUTING_KEY));
    }

    @Test
    void retryRejectsConcurrentStateChange() {
        prepareFailedRun();
        when(runMapper.resetForRetry(20L, 3)).thenReturn(0);

        assertThrows(BizException.class, () -> service.retry(10L, 40L, 20L));

        verifyNoInteractions(outboxService);
    }

    @Test
    void privateRunCannotBeReadByAnotherOwnerOfSameFile() {
        UserVideo video = ownedVideo(11L, 41L, 30L);
        when(userVideoMapper.selectOwnedById(41L, 11L)).thenReturn(video);
        AgentRun run = failedRun();
        run.setVisibility("PRIVATE");
        run.setRequestUserId(10L);
        when(runMapper.selectById(20L)).thenReturn(run);

        BizException error = assertThrows(BizException.class, () -> service.getRun(11L, 41L, 20L));

        assertEquals(403, error.getCode());
    }

    @Test
    void globalDefaultRunCanBeReadByAnotherOwnerOfSameFile() {
        UserVideo video = ownedVideo(11L, 41L, 30L);
        when(userVideoMapper.selectOwnedById(41L, 11L)).thenReturn(video);
        AgentRun run = failedRun();
        run.setVisibility("GLOBAL_DEFAULT");
        run.setRequestUserId(10L);
        when(runMapper.selectById(20L)).thenReturn(run);

        service.getRun(11L, 41L, 20L);

        verify(runMapper).selectById(20L);
    }

    private void prepareFailedRun() {
        when(userVideoMapper.selectOwnedById(40L, 10L)).thenReturn(ownedVideo(10L, 40L, 30L));
        AgentRun run = failedRun();
        when(runMapper.selectById(20L)).thenReturn(run);
    }

    private UserVideo ownedVideo(Long userId, Long id, Long fileId) {
        UserVideo video = new UserVideo();
        video.setId(id);
        video.setUserId(userId);
        video.setFileId(fileId);
        return video;
    }

    private AgentRun failedRun() {
        AgentRun run = new AgentRun();
        run.setId(20L);
        run.setFileId(30L);
        run.setStatus("FAILED");
        run.setVersion(3);
        run.setVisibility("PRIVATE");
        run.setRequestUserId(10L);
        return run;
    }
}
