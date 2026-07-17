package com.videobrief.service;

import com.videobrief.common.exception.BizException;
import com.videobrief.model.entity.UserVideo;
import com.videobrief.model.entity.VideoAnalysisTask;
import com.videobrief.model.vo.VideoStatusVO;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.UserVideoMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;

@Service
@RequiredArgsConstructor
public class VideoStatusService {
    private final UserVideoMapper userVideoMapper;
    private final VideoAnalysisTaskMapper taskMapper;
    private final OutboxService outboxService;
    private final TransactionTemplate transactionTemplate;

    public VideoStatusVO getStatus(Long userId, Long userVideoId) {
        UserVideo video = requireOwnedVideo(userId, userVideoId);
        VideoAnalysisTask task = requireTask(video.getFileId());
        return VideoStatusVO.builder()
                .taskId(task.getId())
                .status(task.getStatus())
                .currentStep(task.getCurrentStep())
                .progress(task.getProgress())
                .retryCount(task.getRetryCount())
                .errorMsg(task.getErrorMsg())
                .build();
    }

    public void retry(Long userId, Long userVideoId) {
        UserVideo video = requireOwnedVideo(userId, userVideoId);
        VideoAnalysisTask task = requireTask(video.getFileId());
        if (!"FAILED".equals(task.getStatus())) {
            throw new BizException(409, "只有失败的任务可以重试");
        }
        transactionTemplate.executeWithoutResult(status -> {
            if (taskMapper.resetFailedForRetry(task.getId(), task.getVersion()) != 1) {
                throw new BizException(409, "解析任务状态已变化，请刷新后重试");
            }
            outboxService.enqueueParse(task.getId(), task.getFileId(), task.getVersion() + 1,
                    "PARSE_MANUAL_RETRY", "MANUAL_RETRY", VideoAnalysisQueueConfig.ROUTING_KEY);
        });
    }

    private UserVideo requireOwnedVideo(Long userId, Long userVideoId) {
        UserVideo video = userVideoMapper.selectOwnedById(userVideoId, userId);
        if (video != null) {
            return video;
        }
        if (userVideoMapper.selectOwnerId(userVideoId) == null) {
            throw new BizException(404, "视频不存在");
        }
        throw new BizException(403, "无权访问该视频");
    }

    private VideoAnalysisTask requireTask(Long fileId) {
        VideoAnalysisTask task = taskMapper.selectByFileId(fileId);
        if (task == null) {
            throw new BizException(404, "解析任务不存在");
        }
        return task;
    }
}
