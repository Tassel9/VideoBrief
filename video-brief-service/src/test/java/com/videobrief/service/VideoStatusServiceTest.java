package com.videobrief.service;

import com.videobrief.common.exception.BizException;
import com.videobrief.model.entity.UserVideo;
import com.videobrief.model.entity.VideoAnalysisTask;
import com.videobrief.service.mapper.UserVideoMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.transaction.TransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.function.Consumer;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class VideoStatusServiceTest {
    @Mock UserVideoMapper userVideoMapper;
    @Mock VideoAnalysisTaskMapper taskMapper;
    @Mock OutboxService outboxService;
    @Mock TransactionTemplate transactionTemplate;

    private VideoStatusService service;

    @BeforeEach
    void setUp() {
        service = new VideoStatusService(userVideoMapper, taskMapper, outboxService, transactionTemplate);
        org.mockito.Mockito.lenient().doAnswer(invocation -> {
            Consumer<TransactionStatus> action = invocation.getArgument(0);
            action.accept(org.mockito.Mockito.mock(TransactionStatus.class));
            return null;
        }).when(transactionTemplate).executeWithoutResult(org.mockito.ArgumentMatchers.any());
    }

    @Test
    void missingVideoReturns404() {
        when(userVideoMapper.selectOwnerId(99L)).thenReturn(null);
        BizException error = assertThrows(BizException.class, () -> service.getStatus(1L, 99L));
        assertEquals(404, error.getCode());
        verify(taskMapper, never()).selectByFileId(99L);
    }

    @Test
    void otherUsersVideoReturns403WithoutLoadingTask() {
        when(userVideoMapper.selectOwnerId(99L)).thenReturn(2L);
        BizException error = assertThrows(BizException.class, () -> service.getStatus(1L, 99L));
        assertEquals(403, error.getCode());
        verify(taskMapper, never()).selectByFileId(99L);
    }

    @Test
    void ownersOfSameFileUseTheirOwnUserVideoIds() {
        UserVideo first = video(10L, 1L, 7L);
        UserVideo second = video(11L, 2L, 7L);
        when(userVideoMapper.selectOwnedById(1L, 10L)).thenReturn(first);
        when(userVideoMapper.selectOwnedById(2L, 11L)).thenReturn(second);
        when(taskMapper.selectByFileId(7L)).thenReturn(task(50L, "SUCCESS", 4));

        assertEquals(50L, service.getStatus(10L, 1L).getTaskId());
        assertEquals(50L, service.getStatus(11L, 2L).getTaskId());
    }

    @Test
    void retryUsesTaskStatusAndVersionCas() {
        when(userVideoMapper.selectOwnedById(1L, 10L)).thenReturn(video(10L, 1L, 7L));
        when(taskMapper.selectByFileId(7L)).thenReturn(task(50L, "FAILED", 4));
        when(taskMapper.resetFailedForRetry(50L, 4)).thenReturn(1);

        service.retry(10L, 1L);

        verify(taskMapper).resetFailedForRetry(50L, 4);
        verify(outboxService).enqueueParse(50L, 7L, 5, "PARSE_MANUAL_RETRY", "MANUAL_RETRY",
                VideoAnalysisQueueConfig.ROUTING_KEY);
    }

    @Test
    void retryCasConflictReturns409() {
        when(userVideoMapper.selectOwnedById(1L, 10L)).thenReturn(video(10L, 1L, 7L));
        when(taskMapper.selectByFileId(7L)).thenReturn(task(50L, "FAILED", 4));
        when(taskMapper.resetFailedForRetry(50L, 4)).thenReturn(0);

        BizException error = assertThrows(BizException.class, () -> service.retry(10L, 1L));
        assertEquals(409, error.getCode());
        verifyNoInteractions(outboxService);
    }

    private UserVideo video(Long userId, Long id, Long fileId) {
        UserVideo video = new UserVideo();
        video.setId(id);
        video.setUserId(userId);
        video.setFileId(fileId);
        return video;
    }

    private VideoAnalysisTask task(Long id, String status, int version) {
        VideoAnalysisTask task = new VideoAnalysisTask();
        task.setId(id);
        task.setFileId(7L);
        task.setStatus(status);
        task.setVersion(version);
        return task;
    }
}
