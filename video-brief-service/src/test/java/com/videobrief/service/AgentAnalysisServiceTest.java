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

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertThrows;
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
    @Mock private ObjectProvider<RabbitTemplate> rabbitTemplateProvider;
    @Mock private RabbitTemplate rabbitTemplate;

    private AgentAnalysisService service;

    @BeforeEach
    void setUp() {
        service = new AgentAnalysisService(userVideoMapper, taskMapper, runMapper, artifactMapper,
                contextMapper, new ObjectMapper(), properties, transactionTemplate, rabbitTemplateProvider);
    }

    @Test
    void retryUsesVersionedCasBeforePublishingAgentMessage() {
        prepareFailedRun();
        when(runMapper.resetForRetry(20L, 3)).thenReturn(1);
        when(contextMapper.selectByFileId(30L)).thenReturn(List.of(new VideoContextSegment()));
        when(rabbitTemplateProvider.getIfAvailable()).thenReturn(rabbitTemplate);

        service.retry(10L, 40L, 20L);

        verify(runMapper).resetForRetry(20L, 3);
        verify(rabbitTemplate).convertAndSend(
                eq(VideoAnalysisQueueConfig.EXCHANGE),
                eq(VideoAnalysisQueueConfig.AGENT_ROUTING_KEY),
                any(AgentRunMessage.class));
    }

    @Test
    void retryRejectsConcurrentStateChange() {
        prepareFailedRun();
        when(runMapper.resetForRetry(20L, 3)).thenReturn(0);

        assertThrows(BizException.class, () -> service.retry(10L, 40L, 20L));

        verifyNoInteractions(rabbitTemplateProvider);
    }

    private void prepareFailedRun() {
        UserVideo video = new UserVideo();
        video.setId(40L);
        video.setUserId(10L);
        video.setFileId(30L);
        when(userVideoMapper.selectById(40L)).thenReturn(video);

        AgentRun run = new AgentRun();
        run.setId(20L);
        run.setFileId(30L);
        run.setStatus("FAILED");
        run.setVersion(3);
        when(runMapper.selectById(20L)).thenReturn(run);
    }
}
