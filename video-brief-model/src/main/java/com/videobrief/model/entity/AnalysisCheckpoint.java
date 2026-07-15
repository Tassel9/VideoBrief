package com.videobrief.model.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@TableName("analysis_checkpoint")
public class AnalysisCheckpoint {
    @TableId(type = IdType.AUTO)
    private Long id;
    private String scopeType;
    private Long scopeId;
    private String stageKey;
    private String itemKey;
    private String inputHash;
    private String status;
    private String outputJson;
    private String outputObjectKey;
    private String outputHash;
    private Integer version;
    private LocalDateTime gmtCreate;
    private LocalDateTime gmtModified;
}
