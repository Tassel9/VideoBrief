package com.example.server.entity;

import com.example.server.dto.AnalysisTaskMsg;
import lombok.Data;

import java.time.LocalDateTime;

/** 单实例同步消费的任务台账，不承担分布式执行权或租约管理。 */
@Data
public class AnalysisTask {
    public static final String PENDING = "PENDING";
    public static final String QUEUED = "QUEUED";
    public static final String RUNNING = "RUNNING";
    public static final String RETRYING = "RETRYING";
    public static final String WAITING_REUSE = "WAITING_REUSE";
    public static final String SUCCESS = "SUCCESS";
    public static final String FAILED = "FAILED";

    private Long id;
    private String taskId;
    private Long mediaId;
    private String action;
    private String contentHash;
    private String userGoal;
    private String goalDigest;
    private String mode;
    private String activeKey;
    private String status;
    private long executionVersion;
    private int executeCount;
    private int dispatchCount;
    private Long quotaTokenEstimate;
    private LocalDateTime nextDispatchAt;
    private String lastError;
    private String resultJson;
    private String revisionJson;
    private LocalDateTime startedAt;
    private LocalDateTime finishedAt;
    private LocalDateTime createdAt;
    private LocalDateTime updatedAt;

    public boolean isTerminal() {
        return SUCCESS.equals(status) || FAILED.equals(status);
    }

    public AnalysisTaskMsg toMessage() {
        AnalysisTaskMsg message = new AnalysisTaskMsg(mediaId, action, contentHash, userGoal, mode);
        message.setTaskId(taskId);
        return message;
    }
}
