package com.example.server.dto;

import com.example.server.entity.AnalysisTask;
import java.time.LocalDateTime;

/** 不暴露内部 active_key、序列化结果和完整分析参数。 */
public record AnalysisTaskView(String taskId, Long mediaId, String status, int executeCount,
        int dispatchCount, String lastError, LocalDateTime createdAt,
        LocalDateTime startedAt, LocalDateTime finishedAt) {
    public static AnalysisTaskView from(AnalysisTask task) {
        return new AnalysisTaskView(task.getTaskId(), task.getMediaId(), task.getStatus(), task.getExecuteCount(),
                task.getDispatchCount(), task.getLastError(), task.getCreatedAt(), task.getStartedAt(), task.getFinishedAt());
    }
}
