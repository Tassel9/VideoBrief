package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@TableName("agent_step")
public class AgentStep {
    @TableId(type = IdType.AUTO)
    private Long id;
    private Long runId;
    private String stepKey;
    private String stepType;
    private String dependenciesJson;
    private String status;
    private Integer attemptNo;
    private String inputHash;
    private String outputJson;
    private String evidenceIds;
    private String errorMsg;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
