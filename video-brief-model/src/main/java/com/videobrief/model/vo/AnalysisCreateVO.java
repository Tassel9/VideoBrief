package com.videobrief.model.vo;

import lombok.Builder;
import lombok.Data;

@Data
@Builder
public class AnalysisCreateVO {
    private Long runId;
    private String status;
    private Long parseTaskId;
    private Boolean reused;
}
