package com.example.server.consumer;

import com.example.server.dto.AnalysisMode;
import com.example.server.entity.AnalysisTask;
import com.example.server.service.AnalysisTaskService;
import com.example.server.service.AnalysisReuseService;
import com.example.server.service.AgentExecutionBudget;
import com.example.server.service.ModelPriorityLimiter;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.apache.rocketmq.common.message.MessageExt;
import org.apache.rocketmq.common.message.MessageConst;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.spring.core.RocketMQPushConsumerLifecycleListener;
import org.springframework.context.annotation.DependsOn;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import com.example.server.dto.AnalysisTaskMsg;
import com.example.server.dto.AgentState;
import com.example.server.dto.TaskStatus;
import com.example.server.dto.TaskStage;
import com.example.server.service.AiService;
import com.example.server.service.AgentCheckpointService;
import com.example.server.service.AgentLoopService;
import com.example.server.service.FailedAnalysisTaskService;
import com.example.server.service.MediaService;
import com.example.server.service.TaskEventService;
import com.example.server.utils.AnalysisTaskKeys;
import org.apache.rocketmq.spring.annotation.RocketMQMessageListener;
import org.apache.rocketmq.spring.core.RocketMQListener;
import org.apache.rocketmq.spring.core.RocketMQTemplate;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

import java.time.Duration;
import java.util.NoSuchElementException;

@Component
@DependsOn({"analysisTaskRecoveryService", "ragSchemaInitializer"})
@RocketMQMessageListener(
        topic = "${rocketmq.topic.video-analysis:video-analysis-topic}",
        consumerGroup = "${rocketmq.consumer.group:video-analysis-group}",
        maxReconsumeTimes = 2)
public class VideoAnalysisConsumer implements RocketMQListener<MessageExt>, RocketMQPushConsumerLifecycleListener {

    private static final Logger log = LoggerFactory.getLogger(VideoAnalysisConsumer.class);
    /** 应用级投递上限，需与注解上的 maxReconsumeTimes 保持一致。 */
    private static final int MAX_DELIVERY_ATTEMPTS = 3;
    /** cause 链遍历深度上限，防御异常自引用导致的死循环。 */
    private static final int MAX_CAUSE_DEPTH = 16;

    private final AiService aiService;
    private final AnalysisReuseService reuse;
    private final StringRedisTemplate redisTemplate;
    private final AgentCheckpointService checkpointService;
    private final RocketMQTemplate rocketMQTemplate;
    private final FailedAnalysisTaskService failedTaskService;
    private final MediaService mediaService;
    private final TaskEventService taskEventService;
    private final String deadLetterTopic;
    private final AnalysisTaskService tasks;
    private final ObjectMapper json;
    private final long consumeTimeoutMinutes;
    private final long maxDurationMs;
    private final int workers;
    private static final DefaultRedisScript<Long> RELEASE_ACTIVE = new DefaultRedisScript<>(
            "if redis.call('get',KEYS[1]) == ARGV[1] then return redis.call('del',KEYS[1]) else return 0 end", Long.class);

    public VideoAnalysisConsumer(AiService aiService,
                                 AnalysisReuseService reuse,
                                 StringRedisTemplate redisTemplate,
                                 AgentCheckpointService checkpointService,
                                 RocketMQTemplate rocketMQTemplate,
                                 FailedAnalysisTaskService failedTaskService,
                                 MediaService mediaService,
                                 TaskEventService taskEventService,
                                 @Value("${rocketmq.topic.video-analysis-dead:video-analysis-dead-topic}")
                                 String deadLetterTopic,
                                 AnalysisTaskService tasks, ObjectMapper json,
                                 @Value("${analysis.task.consume-timeout-minutes:20}") long consumeTimeoutMinutes,
                                 @Value("${analysis.task.max-duration-ms:900000}") long maxDurationMs,
                                 @Value("${analysis.task.workers:4}") int workers) {
        this.aiService = aiService;
        this.reuse = reuse;
        this.redisTemplate = redisTemplate;
        this.checkpointService = checkpointService;
        this.rocketMQTemplate = rocketMQTemplate;
        this.failedTaskService = failedTaskService;
        this.mediaService = mediaService;
        this.taskEventService = taskEventService;
        this.deadLetterTopic = deadLetterTopic;
        if (maxDurationMs < 1 || consumeTimeoutMinutes * 60_000L <= maxDurationMs + 30_000L) {
            throw new IllegalArgumentException("MQ 消费超时必须大于任务总预算并留出至少 30 秒收尾时间");
        }
        this.tasks = tasks;
        this.json = json;
        if (workers < 1 || workers > 1000) throw new IllegalArgumentException("视频消费线程数须在 1 至 1000 之间");
        this.workers = workers;
        this.consumeTimeoutMinutes = consumeTimeoutMinutes;
        this.maxDurationMs = maxDurationMs;
    }

    @Override
    public void prepareStart(DefaultMQPushConsumer consumer) {
        consumer.setConsumeThreadMin(workers);
        consumer.setConsumeThreadMax(workers);
        consumer.setConsumeTimeout(consumeTimeoutMinutes);
    }

    @Override
    public void onMessage(MessageExt delivery) {
        AnalysisTaskMsg message;
        try {
            message = json.readValue(delivery.getBody(), AnalysisTaskMsg.class);
        } catch (Exception e) {
            log.error("analysis_invalid_json msgId={}", delivery.getMsgId());
            message = new AnalysisTaskMsg();
            message.setAction("INVALID_JSON");
        }
        String identity = delivery.getProperty(MessageConst.PROPERTY_UNIQ_CLIENT_MESSAGE_ID_KEYIDX);
        consume(message, delivery.getReconsumeTimes(), identity == null ? delivery.getMsgId() : identity);
    }

    // 兼容本地直接调用；线上重投次数来自 MessageExt。
    public void onMessage(AnalysisTaskMsg message) {
        consume(message, 0, UUID.randomUUID().toString());
    }

    private void consume(AnalysisTaskMsg incoming, int reconsumeTimes, String legacyIdentity) {
        String rejection = rejectionReason(incoming);
        if (rejection != null) {
            discardPoisonMessage(incoming, rejection);
            return;
        }
        if (incoming.getTaskId() == null) {
            // 旧队列消息首次消费时补台账，同一条消息重投沿用同一身份。
            incoming.setTaskId(UUID.nameUUIDFromBytes(("legacy:" + legacyIdentity)
                    .getBytes(StandardCharsets.UTF_8)).toString());
            try {
                tasks.require(incoming.getTaskId());
            } catch (NoSuchElementException missing) {
                try { tasks.create(incoming, null); } catch (DuplicateKeyException conflict) {
                    throw new IllegalStateException("旧消息与现有任务冲突，等待重试", conflict);
                }
            }
        }
        AnalysisTask task = tasks.require(incoming.getTaskId());
        if (task.isTerminal() || AnalysisTask.WAITING_REUSE.equals(task.getStatus())) return;
        // 参数以数据库快照为准，不能用消息中的其他参数执行一个不同的任务。
        AnalysisTaskMsg msg = task.toMessage();
        String taskId = task.getTaskId();
        if (!tasks.tryEnter(taskId)) {
            // 非终态不能因为本地仍有执行者而 ACK；原消费会负责落终态。
            throw new IllegalStateException("同一任务仍在本进程执行");
        }
        Long mediaId = task.getMediaId();
        AnalysisMode mode = AnalysisMode.fromNullable(task.getMode());
        String goalDigest = task.getGoalDigest();
        String completedKey = AnalysisTaskKeys.completed(reuse.contentScope(task.getContentHash()), goalDigest);
        boolean shareResult = !msg.isRevision() && !task.getContentHash().equals("media-" + mediaId);
        AnalysisReuseService.Reservation reservation = null;
        boolean claimed = false;
        boolean workCompleted = false;
        boolean attemptStarted = false;
        try {
            task = tasks.require(taskId);
            if (task.isTerminal()) return;
            AnalysisTaskService.PendingCompletion pending = tasks.pendingCompletion(taskId);
            if (pending != null && (!AnalysisTask.RUNNING.equals(task.getStatus())
                    || pending.version() != task.getExecutionVersion())) {
                tasks.clearCompletion(pending);
                pending = null;
            }
            if (pending != null) {
                if (pending.reschedule()) {
                    tasks.confirmReschedule(task, pending);
                    return;
                }
                if (pending.result() != null) {
                    workCompleted = true;
                    AgentState confirmed = tasks.succeed(task, pending.result());
                    taskEventService.publishAnalysis(mediaId, task.getUserGoal(), mode,
                            TaskStatus.completed(confirmed).withTaskId(taskId), TaskStage.COMPLETED);
                } else {
                    tasks.fail(task, pending.failure());
                    taskEventService.publishAnalysis(mediaId, task.getUserGoal(), mode,
                            TaskStatus.of(TaskStatus.State.FAILED, "分析失败，请查看任务记录或人工重试")
                                    .withTaskId(taskId), TaskStage.FAILED);
                }
                return;
            }
            if (!tasks.claim(task)) return;
            claimed = true;
            if (!mediaService.exists(mediaId)) throw new NoSuchElementException("视频已删除");

            try (var writes = tasks.bindWrites(task);
                 AgentExecutionBudget.Scope ignored = AgentExecutionBudget.open(maxDurationMs)) {
                if (msg.isRevision() && !checkpointService.beginStagedRevision(mediaId, task.getUserGoal(), mode)) {
                    throw new IllegalArgumentException("修订参数不存在，无法恢复本次修订");
                }
                // 必须先应用本次修订、清理旧结果，再判断 Checkpoint 是否已完成。
                AgentState completed = checkpointService.loadResult(mediaId, task.getUserGoal(), mode);
                if (completed == null && shareResult) {
                    completed = reuseCompletedResult(task, mode, completedKey);
                    if (completed == null) {
                        reservation = reuse.reserve(completedKey);
                        completed = reuseCompletedResult(task, mode, completedKey);
                    }
                }
                if (completed == null || completed.result() == null) {
                    if (!tasks.startAttempt(task)) throw new IllegalArgumentException("任务已达到三次执行上限");
                    attemptStarted = true;
                    taskEventService.publishAnalysis(mediaId, task.getUserGoal(), mode,
                            TaskStatus.of(TaskStatus.State.PROCESSING, "视频分析任务开始执行").withTaskId(taskId), TaskStage.CONSUMING);
                    saveStage(mediaId, task.getUserGoal(), mode, TaskStage.CONSUMING);
                }
                // 命中最终 Checkpoint 时，此入口只补媒体结果，不再调用模型。
                aiService.asyncAnalyze(mediaId, task.getUserGoal(), mode);
                AgentExecutionBudget.check("视频分析");
                if (!mediaService.exists(mediaId)) {
                    mediaService.purgeRuntimeArtifacts(mediaId);
                    throw new NoSuchElementException("视频已删除");
                }
                completed = checkpointService.loadResult(mediaId, task.getUserGoal(), mode);
                workCompleted = completed != null && completed.result() != null;
                if (workCompleted) tasks.rememberSuccess(task, completed);
                completed = tasks.succeed(task, completed);
                if (shareResult && attemptStarted) {
                    try {
                        redisTemplate.opsForValue().set(completedKey, taskId, Duration.ofDays(7));
                    } catch (RuntimeException cacheError) {
                        log.warn("analysis_completed_cache_failed taskId={}", taskId, cacheError);
                    }
                }
                taskEventService.publishAnalysis(mediaId, task.getUserGoal(), mode,
                        TaskStatus.completed(completed).withTaskId(taskId), TaskStage.COMPLETED);
            }
        } catch (Exception e) {
            if (!claimed) {
                if (e instanceof RuntimeException runtime) throw runtime;
                throw new IllegalStateException("任务领取失败", e);
            }
            if (e instanceof AnalysisReuseService.Busy busy) {
                try { tasks.deferForReuse(task, busy, task.getExecuteCount()); }
                catch (RuntimeException persistError) {
                    tasks.rememberReschedule(task, busy);
                    throw persistError;
                }
                taskEventService.publishAnalysis(mediaId, task.getUserGoal(), mode,
                        TaskStatus.of(TaskStatus.State.QUEUED, busy.getMessage()).withTaskId(taskId), TaskStage.QUEUED);
                return;
            }
            if (attemptStarted && e instanceof ModelPriorityLimiter.Limited limited) {
                try { tasks.deferForQuota(task, limited); }
                catch (RuntimeException persistError) {
                    tasks.rememberReschedule(task, limited);
                    throw persistError;
                }
                taskEventService.publishAnalysis(mediaId, task.getUserGoal(), mode,
                        TaskStatus.of(TaskStatus.State.QUEUED, "模型暂时繁忙，任务已排队续跑").withTaskId(taskId), TaskStage.QUEUED);
                return;
            }
            if (e instanceof InterruptedException) Thread.currentThread().interrupt();
            boolean knownTerminalFailure = !workCompleted && (isPermanentFailure(e)
                    || e instanceof AgentLoopService.BudgetExceededException
                    || e instanceof AgentExecutionBudget.DeadlineExceededException
                    || reconsumeTimes >= 2 || task.getExecuteCount() + (attemptStarted ? 1 : 0) >= MAX_DELIVERY_ATTEMPTS);
            if (knownTerminalFailure) tasks.rememberFailure(task, e);
            AnalysisTask current;
            try {
                current = tasks.require(taskId);
            } catch (RuntimeException readError) {
                if (!knownTerminalFailure && !workCompleted) tasks.rememberReschedule(task, e);
                throw readError;
            }
            if (!AnalysisTask.RUNNING.equals(current.getStatus()) || current.getExecutionVersion() != task.getExecutionVersion()) return;
            if (workCompleted) {
                // 业务已完成、终态写入失败时保留可恢复状态，不能把可用结果标成业务失败。
                throw new IllegalStateException("最终结果已生成，任务终态尚未提交，等待重投补齐", e);
            }
            boolean terminal = isPermanentFailure(e) || e instanceof AgentLoopService.BudgetExceededException
                    || e instanceof AgentExecutionBudget.DeadlineExceededException
                    || current.getExecuteCount() >= MAX_DELIVERY_ATTEMPTS || reconsumeTimes >= 2;
            if (terminal) {
                // 台账写入和任务终态都成功后才能确认，失败则继续抛给 MQ。
                tasks.rememberFailure(task, e);
                tasks.fail(task, e);
                try { rocketMQTemplate.convertAndSend(deadLetterTopic, msg); }
                catch (RuntimeException dispatchError) {
                    log.error("analysis_dead_letter_send_failed_record_retained taskId={}", taskId, dispatchError);
                }
                taskEventService.publishAnalysis(mediaId, task.getUserGoal(), mode,
                        TaskStatus.of(TaskStatus.State.FAILED, "分析失败，请查看任务记录或人工重试").withTaskId(taskId), TaskStage.DEAD_LETTERED);
                return;
            }
            try { tasks.retry(task, e); }
            catch (RuntimeException persistError) {
                tasks.rememberReschedule(task, e);
                throw persistError;
            }
            log.warn("analysis_retry taskId={} executionCount={} mqReconsumeTimes={}",
                    taskId, current.getExecuteCount(), reconsumeTimes, e);
            throw new IllegalStateException("分析未完成，交由 MQ 有限重试", e);
        } finally {
            try {
                if (reservation != null) reservation.close();
            } finally {
                tasks.leave(taskId);
                try {
                    if (tasks.require(taskId).isTerminal()) redisTemplate.execute(RELEASE_ACTIVE,
                            java.util.List.of(AnalysisTaskKeys.active(task.getContentHash(), goalDigest)), taskId);
                } catch (RuntimeException cleanupError) {
                    log.warn("analysis_active_cleanup_failed taskId={}", taskId, cleanupError);
                }
            }
        }
    }

    private AgentState reuseCompletedResult(AnalysisTask task, AnalysisMode mode, String completedKey) {
        String sourceTaskId = redisTemplate.opsForValue().get(completedKey);
        AnalysisTask source = sourceTaskId == null ? null : tasks.find(sourceTaskId);
        AgentState result = source == null ? null : tasks.result(source);
        if (result != null && result.result() != null
                && aiService.reuseResult(task.getMediaId(), source.getMediaId(), result, mode)) {
            return checkpointService.loadResult(task.getMediaId(), task.getUserGoal(), mode);
        }
        return null;
    }

    /** 结构性校验：返回拒绝原因，合法则返回 null。 */
    private String rejectionReason(AnalysisTaskMsg msg) {
        if (msg == null) return "消息体为空";
        if (msg.getMediaId() == null) return "缺少 mediaId";
        if (msg.getUserGoal() == null || msg.getUserGoal().isBlank()) return "缺少分析目标";
        if (!msg.hasSupportedAction()) return "不支持的 action=" + msg.getAction();
        return null;
    }

    /**
     * 毒消息收敛。结构性非法的消息重投多少次都不会变好，因此落台账 + 转投失败主题后正常返回
     * （相当于 ACK）。这一步是必需的：原先校验失败直接抛出，既不进 catch 也不进 finally，
     * 会被 Broker 按默认次数反复重投，且台账、任务事件、日志三处都看不到它。
     *
     * <p>确认的前提是「至少留下了一条可追溯记录」：台账与失败主题只要有一个写成功就可以确认，
     * 两个都失败则必须拒绝确认，否则消息会被静默丢弃且无处可查。
     */
    private void discardPoisonMessage(AnalysisTaskMsg msg, String reason) {
        log.error("video_analysis_poison_message reason={} payload={}", reason, describe(msg));
        if (msg == null) return;

        IllegalArgumentException error =
                new IllegalArgumentException("invalid video analysis message: " + reason);
        boolean recorded = false;
        boolean deadLettered = false;
        try {
            failedTaskService.record(msg, 0, error);
            recorded = true;
        } catch (RuntimeException recordError) {
            log.error("poison_message_record_failed payload={}", describe(msg), recordError);
        }
        try {
            rocketMQTemplate.convertAndSend(deadLetterTopic, msg);
            deadLettered = true;
        } catch (RuntimeException dispatchError) {
            log.error("poison_message_dead_letter_failed payload={}", describe(msg), dispatchError);
        }

        if (!recorded && !deadLettered) {
            // 台账与失败主题双双不可用（例如 DB 与 Broker 同时故障）时，确认消息等于把它彻底丢掉：
            // 既没有台账可查、也没有失败主题可捞。此处必须拒绝确认，让 RocketMQ 重投，
            // 等依赖恢复后再收敛。同时不清理幂等键，任务对用户仍保持“处理中”而不是凭空消失。
            throw new IllegalStateException(
                    "毒消息无法收敛：失败台账与失败主题均不可用，拒绝确认以避免消息丢失", error);
        }
        // An invalid message carries no verified execution version or ownership of a checkpoint.
    }

    /** 只记录消息摘要，不打印完整目标文本，避免日志里混入长文本或用户敏感内容。 */
    private String describe(AnalysisTaskMsg msg) {
        if (msg == null) return "null";
        return "mediaId=" + msg.getMediaId()
                + " action=" + msg.getAction()
                + " contentHash=" + msg.getContentHash()
                + " goalLength=" + (msg.getUserGoal() == null ? 0 : msg.getUserGoal().length());
    }

    /**
     * 判断是否为「重投也不会成功」的失败。必须沿 cause 链向下找：
     * AiService / VideoContextService / SegmentedTranscriptionService 会把根因层层包进
     * IllegalStateException，只看最外层异常类型什么都判断不出来。
     */
    private boolean isPermanentFailure(Throwable error) {
        Throwable current = error;
        for (int depth = 0; current != null && depth < MAX_CAUSE_DEPTH; depth++) {
            // 含 NumberFormatException：解析脏数据是确定性失败，重投拿到的还是同一份数据，
            // 不会自愈，因此同样按永久失败收敛。
            if (current instanceof IllegalArgumentException
                    || current instanceof SecurityException
                    || current instanceof NoSuchElementException) {
                return true;
            }
            if (current.getCause() == current) break;
            current = current.getCause();
        }
        return false;
    }

    private void saveStage(Long mediaId, String goal, AnalysisMode mode, TaskStage stage) {
        try {
            checkpointService.saveStage(mediaId, goal, mode, stage);
        } catch (RuntimeException e) {
            log.warn("analysis_stage_checkpoint_failed mediaId={} stage={}", mediaId, stage, e);
        }
    }
}
