package com.videobrief.worker.service;

import com.videobrief.model.entity.FileObject;
import com.videobrief.model.entity.VideoAnalysisTask;
import com.videobrief.model.message.VideoParseRequestedV2;
import com.videobrief.service.AgentAnalysisService;
import com.videobrief.service.OutboxService;
import com.videobrief.service.config.AnalysisProperties;
import com.videobrief.service.config.MinioService;
import com.videobrief.service.config.VideoAnalysisQueueConfig;
import com.videobrief.service.mapper.FileObjectMapper;
import com.videobrief.service.mapper.VideoAnalysisTaskMapper;
import com.videobrief.worker.domain.MediaModels;
import com.videobrief.worker.lease.LeaseHeartbeatService;
import com.videobrief.worker.lease.LeaseLostException;
import com.videobrief.worker.lease.LeaseToken;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;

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
    private final AnalysisProperties properties;
    private final LeaseHeartbeatService heartbeatService;
    private final OutboxService outboxService;
    private final TransactionTemplate transactionTemplate;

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
        VideoAnalysisTask claimed = taskMapper.selectById(taskId);
        if (claimed == null || !owner.equals(claimed.getLeaseOwner())) {
            log.warn("Parse lease disappeared after claim: taskId={}, owner={}", taskId, owner);
            return;
        }
        LeaseToken token = new LeaseToken(LeaseToken.Scope.PARSE, taskId, owner, claimed.getVersion());
        FileObject fileObject = fileObjectMapper.selectById(task.getFileId());
        if (fileObject == null) {
            finish(token, "FAILED", "MEDIA_PROBE", 0, "FAIL", "文件对象不存在");
            return;
        }

        try (LeaseHeartbeatService.LeaseHandle ignored = heartbeatService.start(token)) {
            if ("legacy".equalsIgnoreCase(properties.getEngine())) {
                executeLegacy(token, fileObject);
                finish(token, "SUCCESS", "DONE", 100, "FULL", null);
            } else {
                updateStep(token, "MEDIA_PROBE", 5);
                MediaModels.VideoContextResult result = contextPipelineService.build(token, fileObject);
                finish(token, "SUCCESS", "CONTEXT_READY", 50,
                        result.qualityStatus(), result.issues().isEmpty() ? null : String.join("; ", result.issues()));
                agentAnalysisService.ensureDefaultRunForTask(taskId);
                agentAnalysisService.publishWaitingRuns(fileObject.getId());
            }
            log.info("Video context completed: taskId={}, fileId={}", taskId, fileObject.getId());
        } catch (LeaseLostException e) {
            token.markLost();
            log.warn("Parse execution stopped after lease loss: taskId={}, owner={}, version={}",
                    taskId, owner, claimed.getVersion());
        } catch (Exception e) {
            log.error("Analysis failed: taskId={}", taskId, e);
            if (!token.isLost()) handleAnalysisFailure(claimed, token, rootMessage(e));
        }
    }

    private void executeLegacy(LeaseToken token, FileObject fileObject) throws Exception {
        Path tempDir = Files.createTempDirectory("videobrief-legacy-");
        try {
            Path videoPath = tempDir.resolve("video");
            try (InputStream videoStream = minioService.download(fileObject.getObjectKey())) {
                Files.copy(videoStream, videoPath);
            }
            updateStep(token, "EXTRACT_AUDIO", 10);
            String audioPath = tempDir.resolve("audio.wav").toString();
            double duration = ffmpegService.extractAudio(videoPath.toString(), audioPath);
            updateStep(token, "ASR", 30);
            List<AsrService.TranscriptSegment> segments = asrService.transcribe(audioPath, duration, 600);
            updateStep(token, "SUMMARY", 60);
            llmService.generateSummary(segments);
        } finally {
            deleteDir(tempDir.toFile());
        }
    }

    private void handleAnalysisFailure(VideoAnalysisTask original, LeaseToken token, String errorMsg) {
        int retry = (original.getRetryCount() == null ? 0 : original.getRetryCount()) + 1;
        if (retry > 3) {
            finish(token, "FAILED", original.getCurrentStep(), original.getProgress(), "FAIL", errorMsg);
            return;
        }
        String routingKey = switch (retry) {
            case 1 -> VideoAnalysisQueueConfig.RETRY_30S_RK;
            case 2 -> VideoAnalysisQueueConfig.RETRY_2M_RK;
            default -> VideoAnalysisQueueConfig.RETRY_10M_RK;
        };
        transactionTemplate.executeWithoutResult(status -> {
            if (taskMapper.scheduleRetryFenced(original.getId(), token.owner(), token.version(), retry,
                    errorMsg) != 1) {
                token.markLost();
                throw new LeaseLostException("Parse retry write lost lease: id=" + original.getId());
            }
            outboxService.enqueueParse(original.getId(), original.getFileId(), token.version() + 1,
                    "PARSE_AUTO_RETRY_" + retry, "RETRY_" + retry, routingKey);
        });
        log.info("Parse retry scheduled: taskId={}, retry={}", original.getId(), retry);
    }

    private void updateStep(LeaseToken token, String step, int progress) {
        token.ensureOwned();
        if (taskMapper.updateStepFenced(token.id(), token.owner(), token.version(), step, progress) != 1) {
            token.markLost();
            throw new LeaseLostException("Parse stage write lost lease: id=" + token.id());
        }
    }

    private void finish(LeaseToken token, String status, String step, Integer progress,
                        String qualityStatus, String errorMsg) {
        token.ensureOwned();
        if (taskMapper.finishFenced(token.id(), token.owner(), token.version(), status, step,
                progress, qualityStatus, errorMsg) != 1) {
            token.markLost();
            throw new LeaseLostException("Parse terminal write lost lease: id=" + token.id());
        }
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
