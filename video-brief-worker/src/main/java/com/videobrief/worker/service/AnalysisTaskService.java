package com.videobrief.worker.service;

import com.videobrief.model.entity.FileObject;
import com.videobrief.model.entity.VideoAnalysisTask;
import com.videobrief.model.message.VideoParseRequestedV2;
import com.videobrief.service.AgentAnalysisService;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.config.MinioService;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.FileObjectMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import com.videobrief.worker.domain.MediaModels;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.stereotype.Service;

import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.List;
import java.util.UUID;

@Service
@Slf4j
@RequiredArgsConstructor
public class AnalysisTaskService {
    private final VideoAnalysisTaskMapper taskMapper;
    private final FileObjectMapper fileObjectMapper;
    private final VideoContextPipelineService contextPipelineService;
    private final AgentAnalysisService agentAnalysisService;
    private final FfmpegService ffmpegService;
    private final AsrService asrService;
    private final LlmService llmService;
    private final MinioService minioService;
    private final RabbitTemplate rabbitTemplate;
    private final AnalysisProperties properties;

    public void executeAnalysis(Long taskId) {
        VideoAnalysisTask task = taskMapper.selectById(taskId);
        if (task == null) {
            log.warn("Ignoring missing parse task: taskId={}", taskId);
            return;
        }
        String owner = "worker-" + UUID.randomUUID();
        LocalDateTime now = LocalDateTime.now();
        if (taskMapper.claimLease(taskId, owner, now.plusSeconds(properties.getLeaseSeconds()), now) == 0) {
            log.info("Parse task is already owned or completed: taskId={}, status={}", taskId, task.getStatus());
            return;
        }
        FileObject fileObject = fileObjectMapper.selectById(task.getFileId());
        if (fileObject == null) {
            taskMapper.finish(taskId, "FAILED", "MEDIA_PROBE", 0, "FAIL", "文件对象不存在");
            return;
        }

        try {
            if ("legacy".equalsIgnoreCase(properties.getEngine())) {
                executeLegacy(taskId, fileObject);
                taskMapper.finish(taskId, "SUCCESS", "DONE", 100, "FULL", null);
            } else {
                updateStep(taskId, "MEDIA_PROBE", 5);
                MediaModels.VideoContextResult result = contextPipelineService.build(taskId, fileObject);
                taskMapper.finish(taskId, "SUCCESS", "CONTEXT_READY", 50,
                        result.qualityStatus(), result.issues().isEmpty() ? null : String.join("; ", result.issues()));
                agentAnalysisService.ensureDefaultRunForTask(taskId);
                agentAnalysisService.publishWaitingRuns(fileObject.getId());
            }
            log.info("Video context completed: taskId={}, fileId={}", taskId, fileObject.getId());
        } catch (Exception e) {
            log.error("Analysis failed: taskId={}", taskId, e);
            handleAnalysisFailure(task, rootMessage(e));
        }
    }

    private void executeLegacy(Long taskId, FileObject fileObject) throws Exception {
        Path tempDir = Files.createTempDirectory("videobrief-legacy-");
        try {
            Path videoPath = tempDir.resolve("video");
            try (InputStream videoStream = minioService.download(fileObject.getObjectKey())) {
                Files.copy(videoStream, videoPath);
            }
            updateStep(taskId, "EXTRACT_AUDIO", 10);
            String audioPath = tempDir.resolve("audio.wav").toString();
            double duration = ffmpegService.extractAudio(videoPath.toString(), audioPath);
            updateStep(taskId, "ASR", 30);
            List<AsrService.TranscriptSegment> segments = asrService.transcribe(audioPath, duration, 600);
            updateStep(taskId, "SUMMARY", 60);
            llmService.generateSummary(segments);
        } finally {
            deleteDir(tempDir.toFile());
        }
    }

    private void handleAnalysisFailure(VideoAnalysisTask original, String errorMsg) {
        int retry = (original.getRetryCount() == null ? 0 : original.getRetryCount()) + 1;
        if (retry > 3) {
            taskMapper.finish(original.getId(), "FAILED", original.getCurrentStep(),
                    original.getProgress(), "FAIL", errorMsg);
            return;
        }
        VideoAnalysisTask update = new VideoAnalysisTask();
        update.setId(original.getId());
        update.setRetryCount(retry);
        update.setErrorMsg(errorMsg);
        update.setStatus("RETRYING");
        update.setLeaseOwner(null);
        update.setLeaseExpiresAt(null);
        update.setGmtModified(LocalDateTime.now());
        taskMapper.updateById(update);
        String routingKey = switch (retry) {
            case 1 -> VideoAnalysisQueueConfig.RETRY_30S_RK;
            case 2 -> VideoAnalysisQueueConfig.RETRY_2M_RK;
            default -> VideoAnalysisQueueConfig.RETRY_10M_RK;
        };
        rabbitTemplate.convertAndSend(VideoAnalysisQueueConfig.EXCHANGE, routingKey,
                VideoParseRequestedV2.of(original.getId(), original.getFileId(), "RETRY_" + retry));
        log.info("Parse retry scheduled: taskId={}, retry={}", original.getId(), retry);
    }

    private void updateStep(Long taskId, String step, int progress) {
        VideoAnalysisTask update = new VideoAnalysisTask();
        update.setId(taskId);
        update.setCurrentStep(step);
        update.setProgress(progress);
        update.setGmtModified(LocalDateTime.now());
        taskMapper.updateById(update);
    }

    private String rootMessage(Throwable value) {
        Throwable current = value;
        while (current.getCause() != null) current = current.getCause();
        return current.getMessage() == null ? current.getClass().getSimpleName() : current.getMessage();
    }

    private void deleteDir(java.io.File dir) {
        if (dir == null || !dir.exists()) return;
        if (dir.isDirectory()) {
            java.io.File[] files = dir.listFiles();
            if (files != null) for (java.io.File file : files) deleteDir(file);
        }
        if (!dir.delete()) log.debug("Temporary path already removed: {}", dir);
    }
}
