package com.example.server.service;

import com.example.server.dto.*;
import com.example.server.entity.AnalysisTask;
import com.example.server.mapper.AnalysisTaskMapper;
import com.example.server.utils.AnalysisTaskKeys;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;

import java.time.LocalDateTime;
import java.util.NoSuchElementException;
import java.util.UUID;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

@Service
public class AnalysisTaskService {
    public static final int MAX_EXECUTIONS = 3;
    private final AnalysisTaskMapper mapper;
    private final AgentCheckpointService checkpoints;
    private final ObjectMapper json;
    private final Set<String> executing = ConcurrentHashMap.newKeySet();
    private final ConcurrentHashMap<String, PendingCompletion> pendingCompletions = new ConcurrentHashMap<>();

    /** 按执行版本暂存待补写的终态或重新调度决定。 */
    public record PendingCompletion(String taskId, long version, AgentState result, Throwable failure,
                                    boolean reschedule, int attemptsBeforeExecution) { }

    public boolean tryEnter(String taskId) { return executing.add(taskId); }
    public void leave(String taskId) { executing.remove(taskId); }
    int activeExecutions() { return executing.size(); }
    public PendingCompletion pendingCompletion(String taskId) { return pendingCompletions.get(taskId); }
    public List<PendingCompletion> pendingCompletions() { return pendingCompletions.values().stream().limit(50).toList(); }
    public void clearCompletion(PendingCompletion entry) { pendingCompletions.remove(entry.taskId(), entry); }

    public void rememberSuccess(AnalysisTask task, AgentState result) {
        if (result == null || result.result() == null) throw new IllegalArgumentException("缺少已完成结果");
        remember(task, result, null, false);
    }

    public void rememberFailure(AnalysisTask task, Throwable failure) {
        remember(task, null, failure, false);
    }

    public void rememberReschedule(AnalysisTask task, Throwable failure) {
        remember(task, null, failure, true);
    }

    private void remember(AnalysisTask task, AgentState result, Throwable error, boolean reschedule) {
        var entry = new PendingCompletion(task.getTaskId(), task.getExecutionVersion(), result, error,
                reschedule, task.getExecuteCount());
        pendingCompletions.compute(entry.taskId(), (id, old) -> old != null &&
                (old.version() > entry.version() || old.version() == entry.version() && old.result() != null)
                ? old : entry);
    }

    private void clearCompletionAfterCommit(String taskId, long version) {
        PendingCompletion completion = pendingCompletions.get(taskId);
        if (completion == null || completion.version() != version) return;
        Runnable clear = () -> clearCompletion(completion);
        if (!TransactionSynchronizationManager.isSynchronizationActive()) { clear.run(); return; }
        TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
            @Override public void afterCommit() { clear.run(); }
        });
    }

    public AnalysisTaskService(AnalysisTaskMapper mapper, AgentCheckpointService checkpoints, ObjectMapper json) {
        this.mapper = mapper;
        this.checkpoints = checkpoints;
        this.json = json;
    }

    /** 此事务返回后才能发送 MQ。修订参数与任务记录一起提交。 */
    @Transactional
    public AnalysisTask create(AnalysisTaskMsg message, AgentFeedback feedback) {
        AnalysisMode mode = AnalysisMode.fromNullable(message.getMode());
        AnalysisTask task = new AnalysisTask();
        task.setTaskId(message.getTaskId() == null ? UUID.randomUUID().toString() : message.getTaskId());
        task.setMediaId(message.getMediaId());
        task.setAction(message.getAction());
        task.setContentHash(AnalysisTaskKeys.normalizeContentHash(message.getMediaId(), message.getContentHash()));
        task.setUserGoal(message.getUserGoal().trim());
        task.setGoalDigest(AnalysisTaskKeys.goalDigest(task.getUserGoal(), mode));
        task.setMode(mode.name());
        task.setActiveKey(task.getMediaId() + ":" + task.getGoalDigest());
        task.setStatus(AnalysisTask.PENDING);
        if (feedback != null) {
            try {
                task.setRevisionJson(json.writeValueAsString(feedback.normalized(mode)));
            } catch (JsonProcessingException e) {
                throw new IllegalArgumentException("修订参数序列化失败", e);
            }
        }
        mapper.insert(task);
        if (feedback != null) {
            AgentFeedback normalized = feedback.normalized(mode);
            checkpoints.saveFeedback(normalized);
            AgentState.AgentPlan plan = normalized.correctedTasks().isEmpty() ? null
                    : new AgentState.AgentPlan(task.getUserGoal(), normalized.correctedTasks());
            checkpoints.stageRevision(task.getMediaId(), task.getUserGoal(), mode, plan);
        }
        return task;
    }

    public AnalysisTask require(String id) {
        AnalysisTask task = mapper.find(id);
        if (task == null) throw new NoSuchElementException("分析任务不存在: " + id);
        return task;
    }

    public AnalysisTask find(String id) {
        return mapper.find(id);
    }

    public AnalysisTask latest(Long mediaId, String goal, AnalysisMode mode) {
        return mapper.latest(mediaId, AnalysisTaskKeys.goalDigest(goal, mode));
    }

    public long countOutstanding() {
        return mapper.countOutstanding();
    }

    public boolean claim(AnalysisTask task) {
        if (mapper.claim(task) != 1) return false;
        task.setExecutionVersion(task.getExecutionVersion() + 1);
        task.setStatus(AnalysisTask.RUNNING);
        return true;
    }

    public TaskExecutionScope bindWrites(AnalysisTask task) {
        return new TaskExecutionScope(mapper, task.getTaskId(), task.getExecutionVersion());
    }

    public boolean startAttempt(AnalysisTask task) {
        return mapper.startAttempt(task.getTaskId(), task.getExecutionVersion(), MAX_EXECUTIONS) == 1;
    }

    public void deferForQuota(AnalysisTask task, ModelPriorityLimiter.Limited reason) {
        Long estimate = reason.tokenEstimate();
        LocalDateTime now = LocalDateTime.now();
        LocalDateTime next = estimate == null ? now.plusMinutes(1) : now;
        if (mapper.deferForQuota(task.getTaskId(), task.getExecutionVersion(), next, reason.getMessage(), estimate) != 1) {
            throw new IllegalStateException("无法保存任务的限流等待状态");
        }
    }

    public void confirmReschedule(AnalysisTask task, PendingCompletion entry) {
        if (entry.version() != task.getExecutionVersion()) throw new IllegalStateException("待补写的执行版本已失效");
        if (entry.failure() instanceof ModelPriorityLimiter.Limited limited) deferForQuota(task, limited);
        else if (entry.failure() instanceof AnalysisReuseService.Busy busy)
            deferForReuse(task, busy, entry.attemptsBeforeExecution());
        else if (mapper.reschedule(task.getTaskId(), entry.version(), errorMessage(entry.failure())) != 1)
            throw new IllegalStateException("无法补写任务重新调度状态");
        clearCompletion(entry);
    }

    public void deferForReuse(AnalysisTask task, AnalysisReuseService.Busy reason, int attemptsBeforeExecution) {
        if (mapper.deferForReuse(task.getTaskId(), task.getExecutionVersion(),
                reason.token(), attemptsBeforeExecution) != 1) {
            throw new IllegalStateException("无法保存任务的复用等待状态");
        }
    }

    public void retry(AnalysisTask task, Throwable error) {
        if (mapper.retrying(task.getTaskId(), task.getExecutionVersion(), errorMessage(error)) != 1) {
            throw new IllegalStateException("无法持久化任务重试状态");
        }
    }

    /** 结果按 taskId 保存；修订标记清理与成功状态在同一数据库事务中完成。 */
    @Transactional
    public AgentState succeed(AnalysisTask task, AgentState state) {
        if (state == null || state.result() == null) throw new IllegalStateException("任务缺少最终结果");
        TaskExecutionScope.lock(mapper, task.getTaskId(), task.getExecutionVersion());
        VideoContext context = checkpoints.loadContext(task.getMediaId());
        if (context != null) state = state.withWarnings(context.warnings());
        try {
            if (AnalysisTaskMsg.REVISE_ANALYSIS.equals(task.getAction())) {
                checkpoints.completeStagedRevision(task.getMediaId(), task.getUserGoal(), AnalysisMode.fromNullable(task.getMode()));
            }
            if (mapper.finish(task.getTaskId(), AnalysisTask.SUCCESS, json.writeValueAsString(state), null) != 1) {
                throw new IllegalStateException("任务成功状态更新失败");
            }
            clearCompletionAfterCommit(task.getTaskId(), task.getExecutionVersion());
            return state;
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("任务结果序列化失败", e);
        }
    }

    @Transactional
    public void fail(AnalysisTask task, Throwable error) {
        String id = task.getTaskId();
        TaskExecutionScope.lock(mapper, id, task.getExecutionVersion());
        mapper.insertFailure(id, error.getClass().getSimpleName(), errorMessage(error));
        if (mapper.finish(id, AnalysisTask.FAILED, null, errorMessage(error)) != 1) {
            throw new IllegalStateException("任务失败状态更新失败");
        }
        clearCompletionAfterCommit(id, task.getExecutionVersion());
    }

    public AgentState result(AnalysisTask task) {
        if (task.getResultJson() == null) return null;
        try {
            return json.readValue(task.getResultJson(), AgentState.class);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("读取任务结果失败", e);
        }
    }

    public AgentFeedback revisionFeedback(String taskId) {
        AnalysisTask source = require(taskId);
        if (source.getRevisionJson() == null) throw new IllegalArgumentException("旧修订任务缺少参数快照，无法安全重放");
        try {
            return json.readValue(source.getRevisionJson(), AgentFeedback.class);
        } catch (JsonProcessingException e) {
            throw new IllegalArgumentException("修订参数快照无法读取", e);
        }
    }

    public static String errorMessage(Throwable error) {
        String type = error.getClass().getSimpleName();
        Throwable current = error;
        String incompleteDetail = null;
        for (int i = 0; i < 16 && current.getCause() != null && current.getCause() != current; i++) {
            if (current instanceof SegmentedTranscriptionService.IncompleteTranscriptionException) incompleteDetail = current.getMessage();
            current = current.getCause();
            type = current.getClass().getSimpleName();
        }
        String message = current.getMessage() == null ? "" : current.getMessage();
        if (current instanceof SegmentedTranscriptionService.IncompleteTranscriptionException) incompleteDetail = current.getMessage();
        if (incompleteDetail != null) message = incompleteDetail + "；原因：" + message;
        message = message.replaceAll("(?i)(bearer\\s+)[A-Za-z0-9._~+/=-]{8,}", "$1****")
                .replaceAll("(?i)((?:api[-_ ]?key|token|secret)\\s*[=:]\\s*)[^\\s,;]{8,}", "$1****")
                .replaceAll("sk-[A-Za-z0-9_-]{16,}", "****")
                .replaceAll("[\\r\\n]+", " ");
        String description = type + (message.isBlank() ? "" : ": " + message);
        return description.substring(0, Math.min(1000, description.length()));
    }
}
