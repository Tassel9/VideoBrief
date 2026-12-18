package com.example.server.service;

import com.example.server.dto.AgentFeedback;
import com.example.server.dto.AnalysisMode;
import com.example.server.dto.AnalysisTaskMsg;
import com.example.server.dto.TaskStatus;
import com.example.server.dto.TaskStage;
import com.example.server.entity.MediaFile;
import com.example.server.entity.AnalysisTask;
import com.example.server.utils.AnalysisTaskKeys;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;

import java.time.Duration;

@Service
public class AnalysisDispatchService {

    private static final Logger log = LoggerFactory.getLogger(AnalysisDispatchService.class);
    private static final Duration ACTIVE_TTL = Duration.ofHours(6);

    private final MediaService mediaService;
    private final StringRedisTemplate redisTemplate;
    private final TaskEventService taskEventService;
    private final AnalysisTaskService tasks;
    private final AnalysisTaskRecoveryService recovery;
    private final int maxOutstanding;
    private final Object admissionLock = new Object();

    public AnalysisDispatchService(MediaService mediaService,
                                   StringRedisTemplate redisTemplate,
                                   TaskEventService taskEventService,
                                   AnalysisTaskService tasks,
                                   AnalysisTaskRecoveryService recovery,
                                   @Value("${analysis.task.max-outstanding:48}") int maxOutstanding) {
        if (maxOutstanding < 1) throw new IllegalArgumentException("分析任务在途上限必须大于 0");
        this.mediaService = mediaService;
        this.redisTemplate = redisTemplate;
        this.taskEventService = taskEventService;
        this.tasks = tasks;
        this.recovery = recovery;
        this.maxOutstanding = maxOutstanding;
    }

    /** 兼容旧调用方:未指定模式时按 GENERAL 提交。 */
    public SubmissionResult submit(MediaFile mediaFile, String goal, AgentFeedback revision) {
        return submit(mediaFile, goal, revision, AnalysisMode.GENERAL);
    }

    public SubmissionResult submit(MediaFile mediaFile, String goal, AgentFeedback revision, AnalysisMode mode) {
        AnalysisMode resolvedMode = mode == null ? AnalysisMode.GENERAL : mode;
        Long mediaId = mediaFile.getId();
        String action = revision == null
                ? AnalysisTaskMsg.START_ANALYSIS
                : AnalysisTaskMsg.REVISE_ANALYSIS;
        String contentHash = revision == null ? contentHash(mediaId) : "media-" + mediaId;
        String goalDigest = AnalysisTaskKeys.goalDigest(goal, resolvedMode);
        String activeKey = AnalysisTaskKeys.active(contentHash, goalDigest);
        AnalysisTask task;
        try {
            // Single JVM. Hold the lock through the create transaction, then release it before sending.
            synchronized (admissionLock) {
                AnalysisTask latest = tasks.latest(mediaId, goal, resolvedMode);
                if (latest != null && !latest.isTerminal()) return SubmissionResult.DUPLICATE;
                if (tasks.countOutstanding() >= maxOutstanding) return SubmissionResult.AT_CAPACITY;
                task = tasks.create(new AnalysisTaskMsg(mediaId, action, contentHash, goal, resolvedMode.name()), revision);
            }
        } catch (DuplicateKeyException duplicate) {
            return SubmissionResult.DUPLICATE;
        } catch (RuntimeException e) {
            log.error("analysis_task_create_failed mediaId={} userId={}", mediaId, mediaFile.getUserId(), e);
            return SubmissionResult.FAILED;
        }

        try {
            redisTemplate.opsForValue().set(activeKey, task.getTaskId(), ACTIVE_TTL);
        } catch (RuntimeException e) {
            log.warn("analysis_active_cache_write_failed taskId={}", task.getTaskId(), e);
        }
        try {
            recovery.dispatchInitial(task);
        } catch (RuntimeException e) {
            log.warn("analysis_initial_dispatch_deferred taskId={}", task.getTaskId(), e);
        }

        try {
            taskEventService.publishAnalysis(mediaId, goal, resolvedMode,
                    TaskStatus.of(TaskStatus.State.QUEUED, "任务已进入异步分析队列").withTaskId(task.getTaskId()), TaskStage.QUEUED);
        } catch (RuntimeException eventError) {
            // MQ 已经接单，通知失败不能把任务伪装成投递失败。
            log.warn("analysis_queued_event_failed mediaId={} userId={}",
                    mediaId, mediaFile.getUserId(), eventError);
        }
        return SubmissionResult.ACCEPTED;
    }

    public boolean isActive(Long mediaId, String goal) {
        return isActive(mediaId, goal, AnalysisMode.GENERAL);
    }

    public boolean isActive(Long mediaId, String goal, AnalysisMode mode) {
        AnalysisTask task = tasks.latest(mediaId, goal, mode);
        return task != null && !task.isTerminal();
    }

    private String contentHash(Long mediaId) {
        return AnalysisTaskKeys.normalizeContentHash(
                mediaId, mediaService.contentHash(mediaId));
    }

    public enum SubmissionResult {
        ACCEPTED,
        DUPLICATE,
        AT_CAPACITY,
        FAILED
    }
}
