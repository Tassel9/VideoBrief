package com.videobrief.model.vo;

import lombok.Data;

import java.time.LocalDateTime;

@Data
public class AnalysisRunStatusRow {
    private Long runId;
    private Long fileId;
    private String status;
    private String currentPhase;
    private Integer progress;
    private Integer replanCount;
    private Integer maxReplans;
    private Integer modelCallCount;
    private Integer reusedCallCount;
    private String qualityStatus;
    private String errorMsg;
    private String contextVersion;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
    private String parseStatus;
    private String parseCurrentStep;
    private Integer parseProgress;
    private Integer parseRetryCount;
}
