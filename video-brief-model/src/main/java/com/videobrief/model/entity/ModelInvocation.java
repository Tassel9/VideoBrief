package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@TableName("model_invocation")
public class ModelInvocation {
    @TableId(type = IdType.AUTO)
    private Long id;
    private Long runId;
    private Long parseTaskId;
    private String stageKey;
    private String idempotencyKey;
    private String provider;
    private String modelName;
    private String promptVersion;
    private String status;
    private Integer retryCount;
    private Long latencyMs;
    private Integer promptTokens;
    private Integer completionTokens;
    private Boolean checkpointReused;
    private String responseJson;
    private String errorCode;
    private String errorMsg;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
