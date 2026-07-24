package com.videobrief.model.vo;

import lombok.Builder;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@Builder
public class AnalysisRunVO {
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
    private String parseStatus;
    private String parseCurrentStep;
    private Integer parseProgress;
    private Integer parseRetryCount;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
