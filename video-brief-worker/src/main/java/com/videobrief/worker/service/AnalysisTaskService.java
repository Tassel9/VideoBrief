package com.videobrief.worker.service;

import com.videobrief.model.entity.FileObject;
import com.videobrief.model.entity.TranscriptSegment;
import com.videobrief.model.entity.VideoAnalysisTask;
import com.videobrief.model.entity.VideoSummary;
import com.videobrief.service.config.MinioService;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.FileObjectMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;

/**
 * 视频解析任务编排服务 — 串联 FFmpeg → ASR → LLM 完整链路
 */
@Service
@Slf4j
@RequiredArgsConstructor
public class AnalysisTaskService {

    private final VideoAnalysisTaskMapper taskMapper;
    private final FileObjectMapper fileObjectMapper;
    private final FfmpegService ffmpegService;
    private final AsrService asrService;
    private final LlmService llmService;
    private final MinioService minioService;
    private final RabbitTemplate rabbitTemplate;

    /**
     * 执行解析任务主流程
     */
    @Transactional
    public void executeAnalysis(Long taskId) {
        // 1. 状态机条件更新 — 幂等保证
        int updated = taskMapper.markProcessingIfWaiting(taskId);
        if (updated == 0) {
            log.info("Task already processed or not in WAITING state: taskId={}", taskId);
            return;
        }

        VideoAnalysisTask task = taskMapper.selectById(taskId);
        FileObject fileObject = fileObjectMapper.selectById(task.getFileId());
        if (fileObject == null) {
            failTask(taskId, "文件对象不存在");
            return;
        }

        Path tempDir = null;
        try {
            tempDir = Files.createTempDirectory("videobrief-analysis-");

            // 步骤1: 下载视频 + 提取音频
            updateStep(taskId, "EXTRACT_AUDIO", 10);
            String audioPath = tempDir.resolve("audio.wav").toString();
            try (InputStream videoStream = minioService.download(fileObject.getObjectKey())) {
                Files.copy(videoStream, tempDir.resolve("video.mp4"));
            }
            double audioDuration = ffmpegService.extractAudio(fileObject.getObjectKey(), audioPath);

            // 步骤2: ASR 语音识别
            updateStep(taskId, "ASR", 30);
            List<AsrService.TranscriptSegment> asrSegments = asrService.transcribe(
                    audioPath, audioDuration, 600); // 10分钟分段

            // 步骤3: 写入字幕（简化：暂存到本地流程，M4完善持久化）
            updateStep(taskId, "SUMMARY", 60);
            // 这里保存字幕到 DB 的逻辑在 M4 完善

            // 步骤4: LLM 摘要
            LlmService.LlmOutput output = llmService.generateSummary(asrSegments);

            // 步骤5: 标记成功
            updateStep(taskId, "DONE", 100);
            taskMapper.updateStatus(taskId, "SUCCESS", null);
            log.info("Analysis completed: taskId={}", taskId);

        } catch (Exception e) {
            log.error("Analysis failed: taskId={}", taskId, e);
            int currentRetry = task.getRetryCount() != null ? task.getRetryCount() : 0;
            handleAnalysisFailure(taskId, currentRetry, e.getMessage());
        } finally {
            if (tempDir != null) {
                try { deleteDir(tempDir.toFile()); } catch (Exception ignored) {}
            }
        }
    }

    /**
     * 处理失败重试
     */
    private void handleAnalysisFailure(Long taskId, int currentRetry, String errorMsg) {
        int maxRetry = 3;
        int newRetry = currentRetry + 1;

        if (newRetry > maxRetry) {
            failTask(taskId, errorMsg);
            return;
        }

        // 更新重试次数
        VideoAnalysisTask task = new VideoAnalysisTask();
        task.setId(taskId);
        task.setRetryCount(newRetry);
        task.setErrorMsg(errorMsg);
        task.setStatus("WAITING");
        task.setGmtModified(LocalDateTime.now());
        taskMapper.updateById(task);

        // 投递到 TTL 重试队列
        String routingKey = switch (newRetry) {
            case 1 -> VideoAnalysisQueueConfig.RETRY_30S_RK;
            case 2 -> VideoAnalysisQueueConfig.RETRY_2M_RK;
            default -> VideoAnalysisQueueConfig.RETRY_10M_RK;
        };
        rabbitTemplate.convertAndSend(VideoAnalysisQueueConfig.EXCHANGE, routingKey, taskId);
        log.info("Retry scheduled: taskId={}, retry={}, routingKey={}", taskId, newRetry, routingKey);
    }

    private void failTask(Long taskId, String errorMsg) {
        taskMapper.updateStatus(taskId, "FAILED", errorMsg);
        log.warn("Task permanently failed: taskId={}, error={}", taskId, errorMsg);
    }

    private void updateStep(Long taskId, String step, int progress) {
        VideoAnalysisTask task = new VideoAnalysisTask();
        task.setId(taskId);
        task.setCurrentStep(step);
        task.setProgress(progress);
        task.setGmtModified(LocalDateTime.now());
        taskMapper.updateById(task);
    }

    private void deleteDir(java.io.File dir) {
        if (dir.isDirectory()) {
            java.io.File[] files = dir.listFiles();
            if (files != null) {
                for (java.io.File f : files) deleteDir(f);
            }
        }
        dir.delete();
    }
}
