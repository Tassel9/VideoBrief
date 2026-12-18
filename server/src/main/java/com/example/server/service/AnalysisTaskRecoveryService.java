package com.example.server.service;

import com.example.server.entity.AnalysisTask;
import com.example.server.dto.TaskStatus;
import com.example.server.dto.TaskStage;
import com.example.server.dto.AnalysisMode;
import com.example.server.mapper.AnalysisTaskMapper;
import jakarta.annotation.PostConstruct;
import org.apache.rocketmq.client.producer.SendStatus;
import org.apache.rocketmq.spring.core.RocketMQTemplate;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.sql.init.dependency.DependsOnDatabaseInitialization;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

import java.time.LocalDateTime;
import java.time.temporal.ChronoUnit;

/** 仅补投 PENDING；运行中的超时任务只告警。部署约束：同一消费组只有一个 Java 进程。 */
@Service
@EnableScheduling
@DependsOnDatabaseInitialization
public class AnalysisTaskRecoveryService {
    private static final Logger log = LoggerFactory.getLogger(AnalysisTaskRecoveryService.class);
    private final AnalysisTaskMapper mapper;
    private final RocketMQTemplate mq;
    private final String topic;
    private final int maxDispatches;
    private final long retrySeconds;
    private final long warningSeconds;
    private final TaskEventService events;
    private final AnalysisTaskService tasks;
    private final ModelPriorityLimiter modelQuota;
    private final AnalysisReuseService reuse;
    private final int quotaDispatchBatchSize;
    private final long initialSendTimeoutMs;
    private LocalDateTime nextQuotaCheck = LocalDateTime.MIN;

    public AnalysisTaskRecoveryService(AnalysisTaskMapper mapper, RocketMQTemplate mq,
            @Value("${rocketmq.topic.video-analysis:video-analysis-topic}") String topic,
            @Value("${analysis.task.max-dispatches:5}") int maxDispatches,
            @Value("${analysis.task.dispatch-retry-seconds:30}") long retrySeconds,
            @Value("${analysis.task.warning-seconds:600}") long warningSeconds,
            TaskEventService events, AnalysisTaskService tasks, ModelPriorityLimiter modelQuota, AnalysisReuseService reuse,
            @Value("${analysis.task.workers:4}") int quotaDispatchBatchSize,
            @Value("${analysis.task.initial-send-timeout-ms:800}") long initialSendTimeoutMs) {
        if (maxDispatches < 1 || retrySeconds < 1 || warningSeconds < 1
                || quotaDispatchBatchSize < 1 || initialSendTimeoutMs < 1) {
            throw new IllegalArgumentException("任务补投与告警配置必须大于 0");
        }
        this.mapper = mapper;
        this.mq = mq;
        this.topic = topic;
        this.maxDispatches = maxDispatches;
        this.retrySeconds = retrySeconds;
        this.warningSeconds = warningSeconds;
        this.events = events;
        this.tasks = tasks;
        this.modelQuota = modelQuota;
        this.reuse = reuse;
        this.quotaDispatchBatchSize = quotaDispatchBatchSize;
        this.initialSendTimeoutMs = initialSendTimeoutMs;
    }

    @PostConstruct
    public void recoverBeforeConsumerStarts() {
        // Consumer @DependsOn 此 Bean，恢复在监听器注册/启动前完成，不能替换成 ApplicationRunner。
        int recovered = mapper.recoverInterrupted();
        log.info("analysis_startup_recovered count={} singleInstanceRequired=true", recovered);
    }

    public void dispatch(AnalysisTask task) {
        dispatch(task, false);
    }

    public void dispatchInitial(AnalysisTask task) {
        dispatch(task, true);
    }

    private void dispatch(AnalysisTask task, boolean initial) {
        LocalDateTime now = LocalDateTime.now();
        long delay = Math.min(300, retrySeconds * (1L << Math.min(task.getDispatchCount(), 4)));
        long version = task.getExecutionVersion();
        int count = task.getDispatchCount();
        if (mapper.reserveDispatch(task.getTaskId(), version, count, now, now.plusSeconds(delay), maxDispatches) != 1) {
            if (mapper.expirePending(task.getTaskId(), version, maxDispatches) == 1) {
                events.publishAnalysis(task.getMediaId(), task.getUserGoal(), AnalysisMode.fromNullable(task.getMode()),
                        TaskStatus.of(TaskStatus.State.FAILED, "消息投递超过次数上限，请稍后重试")
                                .withTaskId(task.getTaskId()), TaskStage.DISPATCH_FAILED);
            }
            return;
        }
        try {
            if (initial) {
                var result = mq.syncSend(topic, task.toMessage(), initialSendTimeoutMs);
                if (result.getSendStatus() != SendStatus.SEND_OK) {
                    throw new IllegalStateException("RocketMQ 投递结果待确认: " + result.getSendStatus());
                }
            } else {
                mq.convertAndSend(topic, task.toMessage());
            }
            // 消费者可能先处理成功，不能将 RUNNING/SUCCESS 覆盖为 QUEUED。
            mapper.queued(task.getTaskId(), version, count + 1);
        } catch (RuntimeException e) {
            mapper.dispatchError(task.getTaskId(), version, count + 1, AnalysisTaskService.errorMessage(e));
            log.warn("analysis_dispatch_pending taskId={} mediaId={}", task.getTaskId(), task.getMediaId(), e);
            // 数据库已接单，发送结果不确定也保留同一 taskId，下一轮补投。
        }
    }

    @Scheduled(fixedDelayString = "${analysis.task.scan-interval-ms:10000}")
    public void dispatchPending() {
        LocalDateTime now = LocalDateTime.now().truncatedTo(ChronoUnit.MILLIS);
        for (String token : mapper.reuseWaitTokens()) {
            if (!reuse.isActive(token)) mapper.releaseReuseWaiters(token, now);
        }
        for (AnalysisTask task : mapper.due(now)) {
            compensate(task);
        }
    }

    @Scheduled(fixedDelayString = "${analysis.task.quota-scan-interval-ms:2000}")
    public void dispatchQuotaPending() {
        dispatchQuotaPending(LocalDateTime.now());
    }

    synchronized void dispatchQuotaPending(LocalDateTime now) {
        if (now.isBefore(nextQuotaCheck)) return;
        var waiting = mapper.dueForQuota(now, quotaDispatchBatchSize);
        if (waiting.isEmpty()) return;
        int slots = quotaDispatchBatchSize - tasks.activeExecutions() - mapper.quotaDispatchesInFlight();
        if (slots <= 0) return;
        waiting = waiting.subList(0, Math.min(waiting.size(), slots));
        var window = modelQuota.backgroundWindow(waiting.stream().map(AnalysisTask::getQuotaTokenEstimate).toList());
        // A settled token estimate may release capacity before the predicted expiration.
        nextQuotaCheck = now.plusNanos(Math.min(10_000, window.waitMillis()) * 1_000_000L);
        for (AnalysisTask task : waiting.subList(0, window.ready())) {
            compensate(task);
        }
    }

    private void compensate(AnalysisTask task) {
        try {
            dispatch(task);
        } catch (RuntimeException e) {
            log.error("analysis_compensation_failed taskId={}", task.getTaskId(), e);
        }
    }

    @Scheduled(fixedDelayString = "${analysis.task.warning-interval-ms:60000}")
    public void warnOverdue() {
        for (AnalysisTask task : mapper.overdue(LocalDateTime.now().minusSeconds(warningSeconds))) {
            log.warn("analysis_task_overdue taskId={} mediaId={} startedAt={} action=warn_only",
                    task.getTaskId(), task.getMediaId(), task.getStartedAt());
        }
    }

    @Scheduled(fixedDelayString = "${analysis.task.scan-interval-ms:10000}")
    public void confirmTerminalStates() {
        for (AnalysisTaskService.PendingCompletion completion : tasks.pendingCompletions()) {
            if (!tasks.tryEnter(completion.taskId())) continue;
            try {
                AnalysisTask task = tasks.require(completion.taskId());
                if (!AnalysisTask.RUNNING.equals(task.getStatus()) || task.getExecutionVersion() != completion.version()) {
                    tasks.clearCompletion(completion);
                    continue;
                }
                if (completion.reschedule()) {
                    tasks.confirmReschedule(task, completion);
                    continue;
                }
                if (completion.result() != null) {
                    com.example.server.dto.AgentState confirmed = tasks.succeed(task, completion.result());
                    events.publishAnalysis(task.getMediaId(), task.getUserGoal(), AnalysisMode.fromNullable(task.getMode()),
                            TaskStatus.completed(confirmed).withTaskId(task.getTaskId()), TaskStage.COMPLETED);
                } else {
                    tasks.fail(task, completion.failure());
                    events.publishAnalysis(task.getMediaId(), task.getUserGoal(), AnalysisMode.fromNullable(task.getMode()),
                            TaskStatus.of(TaskStatus.State.FAILED, "分析失败，请查看任务记录或人工重试")
                                    .withTaskId(task.getTaskId()), TaskStage.FAILED);
                }
            } catch (RuntimeException e) {
                log.warn("analysis_terminal_confirmation_deferred taskId={}", completion.taskId(), e);
            } finally { tasks.leave(completion.taskId()); }
        }
    }
}
