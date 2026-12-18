package com.example.server.service;

import com.example.server.dto.AgentState;
import com.example.server.dto.AnalysisMode;
import com.example.server.dto.TaskStage;
import com.example.server.dto.TaskStatus;
import com.example.server.entity.AnalysisTask;
import org.springframework.stereotype.Service;

@Service
public class AnalysisStatusService {

    private final AgentCheckpointService checkpointService;
    private final AnalysisDispatchService dispatchService;
    private final AnalysisTaskService tasks;

    public AnalysisStatusService(AgentCheckpointService checkpointService,
                                 AnalysisDispatchService dispatchService,
                                 AnalysisTaskService tasks) {
        this.checkpointService = checkpointService;
        this.dispatchService = dispatchService;
        this.tasks = tasks;
    }

    public TaskStatus current(Long mediaId, String goal) {
        return current(mediaId, goal, AnalysisMode.GENERAL);
    }

    public TaskStatus current(Long mediaId, String goal, AnalysisMode mode) {
        AnalysisTask task = tasks.latest(mediaId, goal, mode);
        if (task != null) {
            TaskStatus status = switch (task.getStatus()) {
                case AnalysisTask.SUCCESS -> TaskStatus.completed(tasks.result(task));
                case AnalysisTask.FAILED -> TaskStatus.of(TaskStatus.State.FAILED,
                        "分析失败：" + task.getLastError());
                case AnalysisTask.PENDING -> TaskStatus.of(TaskStatus.State.QUEUED, "任务已保存，等待投递");
                case AnalysisTask.QUEUED -> TaskStatus.of(TaskStatus.State.QUEUED, "任务已进入消息队列");
                case AnalysisTask.WAITING_REUSE -> TaskStatus.of(TaskStatus.State.QUEUED, "相同内容正在处理，等待复用");
                case AnalysisTask.RETRYING -> TaskStatus.of(TaskStatus.State.PROCESSING, "执行异常，等待 MQ 有限重试");
                default -> TaskStatus.of(TaskStatus.State.PROCESSING,
                        statusMessage(checkpointService.loadStage(mediaId, goal, mode)));
            };
            return status.withTaskId(task.getTaskId());
        }
        // 历史任务没有 taskId 时，继续读取原有结果。
        AgentState result = checkpointService.loadResult(mediaId, goal, mode);
        if (result != null && result.result() != null) {
            return TaskStatus.completed(result);
        }

        TaskStage stage = checkpointService.loadStage(mediaId, goal, mode);
        if (dispatchService.isActive(mediaId, goal, mode)) {
            TaskStatus.State state = stage == null ? TaskStatus.State.QUEUED : TaskStatus.State.PROCESSING;
            return TaskStatus.of(state, statusMessage(stage));
        }
        if (stage == TaskStage.BUDGET_EXHAUSTED) {
            return TaskStatus.of(TaskStatus.State.FAILED, "Agent 已达到本次任务预算，请调整目标后重试");
        }
        if (stage == TaskStage.FAILED || stage == TaskStage.DEAD_LETTERED) {
            return TaskStatus.of(TaskStatus.State.FAILED, "分析失败，请稍后重试");
        }
        return TaskStatus.of(TaskStatus.State.NOT_STARTED, "尚未提交分析任务");
    }

    public TaskStage stage(Long mediaId, String goal) {
        return stage(mediaId, goal, AnalysisMode.GENERAL);
    }

    public TaskStage stage(Long mediaId, String goal, AnalysisMode mode) {
        AnalysisTask task = tasks.latest(mediaId, goal, mode);
        if (task != null) {
            switch (task.getStatus()) {
                case AnalysisTask.PENDING, AnalysisTask.QUEUED, AnalysisTask.WAITING_REUSE: return TaskStage.QUEUED;
                case AnalysisTask.SUCCESS: return TaskStage.COMPLETED;
                case AnalysisTask.FAILED: return TaskStage.FAILED;
                case AnalysisTask.RETRYING: return TaskStage.RETRYING;
                default: break;
            }
        }
        return checkpointService.loadStage(mediaId, goal, mode);
    }

    private String statusMessage(TaskStage stage) {
        if (stage == null || stage == TaskStage.QUEUED) return "任务已排队";
        return switch (stage) {
            case VIDEO_CONTEXT, CONTEXT_COMPLETED -> "正在解析视频语音和关键画面";
            case CHUNKS_COMPLETED -> "正在检索与目标相关的视频证据";
            case PLAN_COMPLETED -> "Planner 已完成任务拆解";
            case EXECUTOR_STARTED, EXECUTOR_COMPLETED -> "Executor 正在生成结构化产物";
            case CRITIC_STARTED -> "Critic 正在核验结论和证据";
            case CRITIC_RETRY_REQUIRED, EVIDENCE_REFRESHED -> "正在根据 Critic 反馈补充证据";
            case RETRYING -> "任务执行异常，正在自动重试";
            default -> "正在分析视频";
        };
    }
}
